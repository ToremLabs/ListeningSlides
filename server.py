"""Listening Slides: a slide deck that follows your voice.

    pip install -r requirements.txt
    python server.py                   then open http://127.0.0.1:8090, press F for full screen and V to listen
    python server.py --no-mic          use only the arrow keys and the remote
    python server.py --wav talk.wav    a test: the server plays a 16 kHz mono WAV file in place of the microphone
    python server.py --deck decks/my-talk    show a deck that import_deck.py made from your PDF or PowerPoint file
    python server.py --deck decks/my-talk --powerpoint    present in PowerPoint itself (Windows); the deck follows it

You can open the remote (/remote.html) on the laptop or on a phone. The phone link contains a key that the server
makes at the first start, so other people on the network cannot control your slides.

The sound stays on the laptop: a speech-to-text model on the laptop changes it into text. The server sends only
text to the language model that you set in config.json. The arrow keys always work, so you can give your talk
without the voice control.

Made by Adel Alouani. MIT license. This is a working prototype, and we share it as it is.
"""
import collections
import glob
import http.client
import json
import math
import os
import queue
import re
import secrets
import shutil
import socket
import site
import ssl
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

# IPv4 first. On one test network, the IPv6 addresses of the model host never connected. Each request then waited
# on each IPv6 address before it used IPv4, and a decision took 16.5 s, not 0.4 s. A cafe or event network can do the
# same. If no IPv4 address answers, the server still tries IPv6 after it.
_getaddrinfo = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **kw: sorted(_getaddrinfo(*a, **kw), key=lambda info: info[0] != socket.AF_INET)

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv[:-1] else int(CONFIG.get("port", 8090))
RATE = 16000
# This start of the server. A slides page from an earlier start reloads itself, so no old page runs next to the new.
BOOT = secrets.token_hex(4)
# Test mode: python server.py --wav FILE plays a 16 kHz mono WAV file into the listener in real time, in place of the
# microphone, then silence. The whole chain runs (phrases, decisions, moves) with nobody talking.
WAV_FEED = sys.argv[sys.argv.index("--wav") + 1] if "--wav" in sys.argv[:-1] else None
# The deck: the example deck in this folder, or a folder that import_deck.py made. A deck folder holds slides.html,
# points.json, script.json and media/. The remote, the keys, the voice and the logs stay in this folder.
DECK = Path(sys.argv[sys.argv.index("--deck") + 1]).resolve() if "--deck" in sys.argv[:-1] else HERE
# --powerpoint: present in PowerPoint and let the deck follow. A path after it names the .pptx; without one, the deck
# folder's deck.json names it.
POWERPOINT = None
if "--powerpoint" in sys.argv:
    _next = sys.argv[sys.argv.index("--powerpoint") + 1] if sys.argv.index("--powerpoint") + 1 < len(sys.argv) else ""
    POWERPOINT = _next if _next and not _next.startswith("--") else "yes"


def load_env():
    """Keys come from the environment, or from a file named .env next to this one (NAME=value, one per line)."""
    f = HERE / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            name = name.strip()
            if sep and name and not name.startswith("#"):
                os.environ.setdefault(name, value.strip().strip('"').strip("'"))


load_env()

# The decision model, set in config.json.
#   "chat":      any chat endpoint that speaks the OpenAI format (OpenAI, OpenRouter, a local server).
#   "decisions": a typed decision endpoint that answers yes/no and multiple-choice questions with probabilities.
#   "auto":      the typed endpoint when its key is set, and the chat endpoint when it fails or has no key.
# Keys are read from the environment and are never printed or logged.
DECIDER = CONFIG["decider"]
# Time limits for one decision. In a replay of a 132-sentence script, the typed endpoint answered in 0.41 s (median)
# and 1.4 s at worst, a chat model in 0.97 s and 4.3 s at worst. With one long limit for each model, a dead network
# held every sentence for 16 s, and no slide moved by voice.
TIMEOUT_S = {"decisions": float(DECIDER.get("decisions", {}).get("timeout_s", 2.5)),
             "chat": float(DECIDER.get("chat", {}).get("timeout_s", 4.0))}
HEDGE_S = float(DECIDER.get("hedge_s", 1.2))     # the typed endpoint is silent this long: ask the chat model too
BUDGET_S = float(DECIDER.get("budget_s", 3.0))   # no answer by then: no decision for this sentence, the keys still work
REST_S = float(DECIDER.get("rest_s", 600))       # a model that failed rests until a test call finds it back
spent_usd = 0.0
spent_lock = threading.Lock()
MODEL = {"ok": None, "choice": "", "p": None, "ms": None, "error": None, "at": 0.0, "via": None,
         "rest_until": 0.0, "chat_rest_until": 0.0}
NET = ThreadPoolExecutor(max_workers=16)         # the calls to the models; a late answer ends here and is not used
PROBE = {m: {"busy": False, "at": 0.0} for m in ("decisions", "chat")}   # the test calls that find a model back


def key_for(section):
    return os.environ.get(section.get("key_env") or "", "").strip()


# The remote: what the deck shows, the settings, the points, and how each part is doing.
# The key is kept in a file so the phone link stays the same from one start to the next.
KEY_FILE = HERE / "remote-key.txt"
if not KEY_FILE.exists():
    KEY_FILE.write_text(secrets.token_urlsafe(9), encoding="utf-8")
REMOTE_KEY = KEY_FILE.read_text(encoding="utf-8").strip()
POINTS_FILE = DECK / "points.json"
SCRIPT_FILE = DECK / "script.json"
TEXT_FILES = {"cues": POINTS_FILE, "script": SCRIPT_FILE}
notes_lock = threading.Lock()
deck_lock = threading.Lock()
PRESENTER ={"cur": 0, "total": 0, "label": "", "titles": [], "voice": False, "deck_seen": 0.0, "hidden": False}
# The earphone cue plays where the speaker's headphones are: on this computer, or on the phone.
SETTINGS = {"sure": float(CONFIG.get("sure", 0.85)), "fair": float(CONFIG.get("fair", 0.5)), "cue": False, "cue_on": "laptop"}
MIC = {"error": None, "ready": False, "device": None, "engine": None, "level_db": None, "heard": "", "heard_at": 0.0, "asr_ms": None,
       "fallback": None}
# What a phone may open; everything else answers only to this computer.
REMOTE_PATHS = ("/remote.html", "/remote-icon.png", "/remote-icon-512.png", "/manifest.webmanifest", "/sw.js",
                "/api/state", "/api/cmd", "/api/notes", "/api/mics")
# The files this server shows. Nothing else in the folder is served: not the keys, the logs or the voiceprint.
STATIC = ("/slides.html", "/deck.js", "/remote.html", "/remote-icon.png", "/remote-icon-512.png", "/manifest.webmanifest",
          "/sw.js")
MEDIA = (DECK / "media").resolve()
# Which microphone to listen to: None is the default one; the remote can pick another, like a Bluetooth headset.
# The pick is kept by its name, because the numbers of the microphones change when the list is read again. The list
# is read again when a microphone comes or goes, or when the remote asks.
MIC_PICK = {"device": None, "name": None, "changed": threading.Event(), "rescan": threading.Event(),
            "scanned": threading.Event(), "listening": False, "fell_back": False}
SD_LOCK = threading.Lock()      # the audio library starts again only while nothing else uses it
NO_SOUND_S = 15                 # the picked microphone gives no usable sound this long: change to the default one
SILENT = 1e-6                   # a level under this is digital silence, not a quiet room
# Which points have been said, in any words, per slide. A slide keeps its ticks when the talk jumps away and comes
# back; every list starts over when the talk starts again at slide 1.
COVER_ALL = {}
COVER = {"slide": None, "covered": [], "done": False, "done_on_arrival": False}
ARRIVED_DONE = {}    # per slide: were all its points said when the talk last came to it?


def ticks_of(slide, n):
    """The checklist of slide (0-based) with n points: a new list if it has none or its points changed."""
    ticks = COVER_ALL.get(slide)
    if ticks is None or len(ticks) != n:
        ticks = COVER_ALL[slide] = [False] * n
        ARRIVED_DONE[slide] = False
        if COVER["slide"] == slide:
            COVER.update(covered=ticks, done=False)
    return ticks


def all_said(ticks):
    """The slide is done when every point is said. With last_point_closes and allow_one_missing, it is also done when
    the closing point is said and at most one other point is missing: speakers skip a point now and then, in their
    own words. In one rehearsal, a slide waited after its closing line for a point said in other words. A slide with
    fewer than 3 points needs all of them."""
    if not ticks:
        return False
    if all(ticks):
        return True
    return (bool(CONFIG.get("last_point_closes", True)) and bool(CONFIG.get("allow_one_missing", True))
            and len(ticks) >= 3 and ticks[-1] and sum(not t for t in ticks[:-1]) <= 1)


def reset_cover(slide):
    """Point the live checklist at this slide's list."""
    cues, _ = slide_texts(slide)
    ticks = ticks_of(slide, len(cues))
    done = all_said(ticks)
    ARRIVED_DONE[slide] = done
    COVER.update(slide=slide, covered=ticks, done=done, done_on_arrival=done)


# The run log: everything heard, decided, ticked and moved, one JSON line each, in logs/<date>.jsonl, on this
# computer only. Read it after a rehearsal to see which points were missed.
LOG_DIR = HERE / "logs"
log_lock = threading.Lock()


def log(kind, **kw):
    LOG_DIR.mkdir(exist_ok=True)
    line = json.dumps({"t": time.strftime("%H:%M:%S"), "kind": kind, "slide": PRESENTER.get("cur", 0) + 1, **kw},
                      ensure_ascii=False)
    name = ("test-" if WAV_FEED else "") + time.strftime("%Y-%m-%d")     # a test run keeps its own log
    with log_lock, open(LOG_DIR / f"{name}.jsonl", "a", encoding="utf-8") as f:
        f.write(line + "\n")


# Only my voice (optional): a voiceprint learned from about 30 s of the speaker's speech, kept on this computer.
# Each phrase is compared with it. In testing, the same voice scored 0.93-0.96 and other voices 0.43-0.76, but real
# rooms vary more: other people can score as high as the speaker against one bar. So the computer can also learn the
# room (other people talking), and a phrase counts as the speaker's only when it is clearly closer to the speaker's
# print than to the room's.
SPEAKER_MODEL = HERE / "models" / "speaker.onnx"
PRINT_FILE = HERE / "voiceprint.npy"
VOICE_FILE = HERE / "voice.json"
ROOM_FILE = HERE / "roomprint.npy"
ROOM_MARGIN = 0.04
VOICE = {"ready": False, "has_print": PRINT_FILE.exists(), "has_room": ROOM_FILE.exists(), "only_me": False,
         "threshold": 0.6, "enrolling": None, "need_s": 30, "got_s": 0.0, "last_sim": None, "last_room": None,
         "last_me": None, "error": None, "note": None, "note_at": 0.0}
if VOICE_FILE.exists():
    VOICE.update({k: v for k, v in json.loads(VOICE_FILE.read_text(encoding="utf-8")).items() if k in ("only_me", "threshold")})
voice_print = np.load(PRINT_FILE) if PRINT_FILE.exists() else None
room_print = np.load(ROOM_FILE) if ROOM_FILE.exists() else None
enrol_embs = []


def finish_room():
    """Average other people's phrases into the room's print. With no phrase of theirs, the print stays as it was: a
    print made of nothing tells no voices apart."""
    global room_print
    if not enrol_embs:
        VOICE.update(enrolling=None, got_s=0.0, note="The server heard no other voices, so nothing changed. Tap Learn the room again while other people talk.",
                     note_at=time.time())
        log("room not learned: no voices heard")
        return
    mean = np.array(enrol_embs).mean(axis=0)
    room_print = mean / np.linalg.norm(mean)
    np.save(ROOM_FILE, room_print)
    VOICE.update(enrolling=None, has_room=True)
    log("room learned", phrases=len(enrol_embs))


def is_me(emb):
    """The speaker's voice or not, and the two scores behind it."""
    sim = round(float(emb @ voice_print), 2)
    room = round(float(emb @ room_print), 2) if room_print is not None else None
    # A very strong match with the speaker wins a tie with the room. In one rehearsal, three of the speaker's sentences
    # scored the same for both prints (0.85 to 0.90) and were ignored, one of them a closing line. In tests, other
    # voices scored at most 0.76 against the speaker's print.
    me = ((sim - room >= ROOM_MARGIN and sim >= 0.45) or (sim >= 0.85 and sim >= room)) if room is not None \
        else sim >= VOICE["threshold"]
    return sim, room, me


def save_voice():
    VOICE_FILE.write_text(json.dumps({"only_me": VOICE["only_me"], "threshold": VOICE["threshold"]}), encoding="utf-8")


def finish_enrolment():
    """Average the speaker's phrases into a voiceprint and set the bar just under how much those phrases vary."""
    global voice_print
    embs = np.array(enrol_embs)
    mean = embs.mean(axis=0)
    mean /= np.linalg.norm(mean)
    own = [float(e @ ((embs.sum(axis=0) - e) / np.linalg.norm(embs.sum(axis=0) - e))) for e in embs] if len(embs) > 1 else [0.8]
    voice_print = mean
    np.save(PRINT_FILE, mean)
    VOICE.update(enrolling=None, has_print=True, only_me=True, threshold=round(min(0.8, max(0.45, min(own) - 0.08)), 2))
    save_voice()
    log("voice learned", phrases=len(embs), own_min=round(min(own), 2), threshold=VOICE["threshold"])


POOL = ThreadPoolExecutor(max_workers=4)
# Every open deck gets its own queue of things the microphone heard.
listeners, listeners_lock = [], threading.Lock()


def broadcast(event):
    with listeners_lock:
        for q in listeners:
            q.put(event)


# Open connections to the decision models are kept for the next call. On a home network, a new HTTPS connection took
# 55-95 ms of each 0.4 s decision, and a cafe network takes longer. If the host closed a kept connection, a new one
# is made.
SSL_CTX = ssl.create_default_context()
IDLE_S = 50              # a connection that was not used for this long is closed, not used again
_idle, _idle_lock = {}, threading.Lock()


class HttpStatus(Exception):
    def __init__(self, code):
        super().__init__(f"answered {code}")
        self.code = code


def post_json(url, payload, headers, timeout):
    """Send JSON and return the JSON answer. Raises HttpStatus if the answer is not 200, and an OSError or an
    http.client error if the host does not answer in time. If this computer has a proxy set, urllib sends it."""
    u = urllib.parse.urlsplit(url)
    data = json.dumps(payload).encode()
    headers = {**headers, "Content-Type": "application/json"}
    if u.scheme != "https" or urllib.request.getproxies().get("https"):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise HttpStatus(e.code)
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    for last_try in (False, True):
        with _idle_lock:
            pool = _idle.setdefault(u.netloc, [])
            now = time.monotonic()
            for c, at in pool:
                if now - at > IDLE_S:
                    c.close()
            pool[:] = [x for x in pool if now - x[1] <= IDLE_S]
            conn = pool.pop()[0] if pool else None
        kept = conn is not None
        if conn is None:
            conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=SSL_CTX)
        elif conn.sock is not None:
            conn.sock.settimeout(timeout)
        try:
            conn.request("POST", path, body=data, headers=headers)
            r = conn.getresponse()
            body = r.read()
        except (http.client.RemoteDisconnected, ConnectionError):
            conn.close()
            if kept and not last_try:
                continue                     # the host closed it while it was idle: once more on a new connection
            raise
        except Exception:
            conn.close()
            raise
        if r.will_close:
            conn.close()
        else:
            with _idle_lock:
                _idle[u.netloc].append((conn, time.monotonic()))
        if r.status != 200:
            raise HttpStatus(r.status)
        return json.loads(body)


def typed_decide(state, questions):
    """One call to the typed decision endpoint; returns its answers."""
    global spent_usd
    d = DECIDER["decisions"]
    if spent_usd >= float(d.get("budget_usd", 0.5)):
        MODEL.update(ok=False, error="the typed decision model reached its cost limit for this run", at=time.time())
        raise RuntimeError("the typed decision model reached its cost limit for this run")
    key = key_for(d)
    if not key:
        raise RuntimeError(f"the typed decision model has no key: write {d.get('key_env')} in .env")
    body = {"model": d["model"], "state": [x for x in state if x], "questions": questions, "user": "listening-slides"}
    if d.get("provider"):
        # The routing rules of OpenRouter. {"zdr": true} sends the call only to routes with zero data retention.
        body["provider"] = d["provider"]
    try:
        answer = post_json(d["url"], body,
                           {"Authorization": f"Bearer {key}", "X-Title": "Listening Slides"}, TIMEOUT_S["decisions"])
    except HttpStatus as e:
        MODEL.update(ok=False, error=f"the typed decision model answered with error {e.code}", at=time.time())
        raise RuntimeError(f"the typed decision model answered with error {e.code}")
    except Exception:
        MODEL.update(ok=False, error="the server could not connect to the typed decision model", at=time.time())
        raise RuntimeError("the server could not connect to the typed decision model")
    with spent_lock:
        spent_usd += float(answer.get("usage", {}).get("cost") or 0)
    return answer.get("answers", {})


def chat_decide(state, questions):
    """The typed questions, put to a chat model.

    A chat model anchors on the slide on screen. Given everything said on a questions slide, it picked that slide at
    97-100% even for a question that belonged to another slide. So on the conversation slides, where jumping is the
    point, "which slide fits?" goes in a second call, at the same time, that sees only the sentence just said and the
    slide number on screen. During the talk the full context stays: there, a passing mention of an earlier point
    must not move the slides, and the full context guards against that better."""
    just = [x for x in state if x and x.startswith("Just said:")]
    convo = "This slide is a conversation with the room." in state
    if "slide" not in questions or len(questions) == 1 or not just or not convo:
        return chat_call(state, questions)
    q = dict(questions["slide"])
    q["criteria"] = {**q["criteria"], "stay": "None of the slides: small talk, noise, or not about any slide's topic."}
    q["instructions"] = "Which slide's topic is the sentence just said about?"
    screen = [x for x in state if x and x.startswith("A live talk with")][:1]
    side = NET.submit(chat_call, ["A live talk, followed from its speech transcript.", *screen, *just, MISHEARD], {"slide": q})
    out = chat_call(state, {k: v for k, v in questions.items() if k != "slide"})
    try:
        out.update(side.result(timeout=TIMEOUT_S["chat"] + 0.5))
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError("the server could not connect to the chat model")
    return out


PLAIN_CHAT = {}     # chat models that refused logprobs once: they get the plain request from then on


def plain_body(body):
    """The same request without logprobs and temperature, and with max_completion_tokens in place of max_tokens."""
    out = {k: v for k, v in body.items() if k not in ("logprobs", "top_logprobs", "temperature", "max_tokens")}
    out["max_completion_tokens"] = body["max_tokens"]
    return out


def chat_call(state, questions):
    """One call to the chat model. Returns answers shaped like the typed endpoint's.

    A chat model's own "90% sure" is a habit, not a measure: in testing it said 90% on every line and never moved.
    So it answers one letter or one yes/no per line, and the probabilities come from the model's own token
    likelihoods (logprobs). An endpoint without logprobs still works, with a flat confidence."""
    b = DECIDER["chat"]
    key = key_for(b)
    if not key and b.get("key_env"):
        MODEL.update(ok=False, error=f"the chat model has no key: write {b['key_env']} in .env", at=time.time())
        raise RuntimeError(f"the chat model has no key: write {b['key_env']} in .env")
    letters = {}
    lines = []
    on_screen = any(x and "screen now shows" in x for x in state)
    hint = ("Judge by the topic of what was just said, not by the slide on screen. A question from the room belongs to "
            "the slide whose topic answers it. A passing mention of an earlier point belongs to the slide on screen. "
            if on_screen else "")
    for k, q in questions.items():
        c = q.get("criteria", {})
        if q["type"] == "noul":
            lines.append(f"{k}: yes or no. {q['instructions']} Yes means: {c.get('true', 'yes')} No means: {c.get('false', 'no')}")
        else:
            keys = list(c)
            letters[k] = dict(zip(string.ascii_uppercase, keys))
            options = " ".join(f"{L}) {c[o]}" for L, o in letters[k].items())
            lines.append(f"{k}: one letter. {q['instructions']} {hint}{options}")
    messages = [{"role": "system", "content": "You follow a live talk from its speech transcript. Answer each question "
                 "on its own line, as 'key: answer', in the order asked, with nothing else."},
                {"role": "user", "content": "\n".join(x for x in state if x) + "\n\nQuestions:\n" + "\n".join(lines)}]
    body = {"model": b["model"], "messages": messages, "logprobs": True, "top_logprobs": 12,
            "max_tokens": 12 * len(questions) + 20, "temperature": 0, **b.get("extra", {})}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        if PLAIN_CHAT.get(b["model"]):
            body = plain_body(body)
        try:
            choice = post_json(b["url"], body, headers, TIMEOUT_S["chat"])["choices"][0]
        except HttpStatus as e:
            if e.code != 400 or PLAIN_CHAT.get(b["model"]):
                raise
            # Some newer models refuse logprobs, temperature or max_tokens. Ask once more without them, and remember.
            choice = post_json(b["url"], plain_body(body), headers, TIMEOUT_S["chat"])["choices"][0]
            PLAIN_CHAT[b["model"]] = True
            log("chat model without logprobs", model=b["model"])
    except HttpStatus as e:
        MODEL.update(ok=False, error=f"the chat model answered with error {e.code}", at=time.time())
        raise RuntimeError(f"the chat model answered with error {e.code}")
    except Exception:
        MODEL.update(ok=False, error="the server could not connect to the chat model", at=time.time())
        raise RuntimeError("the server could not connect to the chat model")
    tokens = (choice.get("logprobs") or {}).get("content") or []
    out, line = {}, ""
    for t in tokens:
        head = line.strip()
        key_ = head[:-1] if head.endswith(":") and head[:-1] in questions else None
        if key_ and key_ not in out and t["token"].strip():
            q = questions[key_]
            dist = {}
            for alt in t.get("top_logprobs") or [{"token": t["token"], "logprob": t["logprob"]}]:
                w = alt["token"].strip().lower()
                dist[w] = dist.get(w, 0.0) + math.exp(alt["logprob"])
            if q["type"] == "noul":
                yes = sum(v for w, v in dist.items() if w.startswith("y"))
                no = sum(v for w, v in dist.items() if w.startswith("n"))
                if yes + no:
                    out[key_] = {"type": "noul", "noul": yes / (yes + no)}
            else:
                probs = {letters[key_][w.upper()]: v for w, v in dist.items() if w.upper() in letters[key_]}
                if probs:
                    best = max(probs, key=probs.get)
                    out[key_] = {"type": "choice", "choice": best, "confidence": probs[best] / sum(probs.values())}
        line = "" if "\n" in t["token"] else line + t["token"]
    # No logprobs from this endpoint: read the plain text, with a flat confidence.
    for raw in (choice["message"].get("content") or "").splitlines():
        if ":" not in raw:
            continue
        k, val = (x.strip() for x in raw.split(":", 1))
        if k in questions and k not in out and val:
            q = questions[k]
            if q["type"] == "noul":
                out[k] = {"type": "noul", "noul": 0.8 if val.lower().startswith("y") else 0.2}
            elif val[0].upper() in letters.get(k, {}):
                out[k] = {"type": "choice", "choice": letters[k][val[0].upper()], "confidence": 0.7}
    return out


REST_KEY = {"decisions": "rest_until", "chat": "chat_rest_until"}


def call_model(name, state, questions):
    """One model, with its rest: after a failure the model rests until a test call finds it back (probe below), so
    a dead link does not hold every sentence."""
    rest = REST_KEY[name]
    try:
        answers = typed_decide(state, questions) if name == "decisions" else chat_decide(state, questions)
    except RuntimeError:
        if time.time() >= MODEL[rest]:
            log("decision model rests", model=name, why=MODEL.get("error"))
        MODEL[rest] = time.time() + REST_S
        raise
    if MODEL[rest]:
        log("decision model back", model=name)
    MODEL[rest] = 0.0
    if name == "decisions":
        MODEL["chat_rest_until"] = 0.0      # the typed endpoint answers, so the network is back for the chat model too
    return answers


def probe(name, state, questions):
    """While a model rests, the sentence also goes to it in the background, at most once every 5 s. Its answer is
    not used, but a good answer ends the rest, so the model is back a few seconds after the network. A failed test
    call starts the rest again, so a rest never ends by itself in the middle of a dead network."""
    p = PROBE[name]
    if DECIDER.get("use", "auto") != "auto" or p["busy"] or time.time() - p["at"] < 5:
        return
    p.update(busy=True, at=time.time())

    def run():
        try:
            call_model(name, state, questions)
        except Exception:
            pass
        finally:
            p["busy"] = False
    NET.submit(run)


def ask(state, questions, budget=None):
    """The typed endpoint first, when it has a key. If it fails, the chat model at once; if it is silent for HEDGE_S,
    the chat model too, and the first answer is used. Raises RuntimeError if no answer comes within the budget. A
    model that failed rests, so a dead network costs the budget once, and then nothing."""
    budget = BUDGET_S if budget is None else budget
    use = DECIDER.get("use", "auto")
    now = time.time()
    chat = DECIDER.get("chat", {})
    typed_ready = bool(key_for(DECIDER.get("decisions", {})))
    chat_ready = bool(chat.get("url")) and (bool(key_for(chat)) or not chat.get("key_env"))
    if use == "auto" and not typed_ready and not chat_ready:
        need = " or ".join(x for x in (DECIDER.get("decisions", {}).get("key_env"), chat.get("key_env")) if x)
        MODEL.update(ok=False, error=f"no language model has a key: write {need} in .env", at=now)
        raise RuntimeError(f"no language model has a key: write {need} in .env")
    typed_on = use == "decisions" or (use == "auto" and typed_ready and now >= MODEL["rest_until"])
    chat_on = use == "chat" or (use == "auto" and chat_ready and now >= MODEL["chat_rest_until"])
    if use == "auto":
        if not typed_on and not chat_on:
            # Every model with a key rests: ask one anyway, so a short loss of the network costs one sentence, not two.
            typed_on, chat_on = typed_ready, not typed_ready
        if typed_ready and not typed_on:
            probe("decisions", state, questions)
        if chat_ready and not chat_on:
            probe("chat", state, questions)
    t0 = time.monotonic()
    jobs, errors, hedged = {}, [], False
    if typed_on:
        jobs[NET.submit(call_model, "decisions", state, questions)] = "decisions"
    elif chat_on:
        jobs[NET.submit(call_model, "chat", state, questions)] = "chat"
        hedged = True
    while jobs:
        spent = time.monotonic() - t0
        can_hedge = chat_on and not hedged and use == "auto"
        wait_s = min(budget, HEDGE_S) - spent if can_hedge else budget - spent
        if wait_s <= 0:
            if not can_hedge:
                break
            jobs[NET.submit(call_model, "chat", state, questions)] = "chat"
            hedged = True
            continue
        done, _ = wait(list(jobs), timeout=wait_s, return_when=FIRST_COMPLETED)
        for f in done:
            name = jobs.pop(f)
            try:
                answers = f.result()
            except Exception as e:
                errors.append(str(e))
                if name == "decisions" and chat_on and not hedged and use == "auto":
                    jobs[NET.submit(call_model, "chat", state, questions)] = "chat"
                    hedged = True
                continue
            MODEL.update(via=name, name=DECIDER[name]["model"])
            return answers
    raise RuntimeError("; ".join(errors) or "no language model answered in time")


MISHEARD = ("The text comes from live speech recognition in a noisy room: words can be misheard, split or cut. "
            "Judge by the most likely meaning, not the exact words.")


def cue_questions(cues):
    q = {f"c{i}": {"type": "noul", "instructions": "Looking at everything said since this slide came up, has the "
                   f"presenter already said this, in any words? Point: {cue}",
                   "criteria": {"true": "The presenter said it, or said something that means the same.",
                                "false": "The presenter has not touched this point yet."}} for i, cue in enumerate(cues)}
    if CONFIG.get("last_point_closes", True) and cues:
        # Each slide's last point is its closing line, and only the phrase just said can tick it: the slide moves on
        # when the speaker says that line, not when an earlier sentence happens to mean the same. In a dry run of a
        # 13-slide talk, 7 slides moved on mid-slide without this rule and none with it.
        q[f"c{len(cues) - 1}"] = {"type": "noul", "instructions": "Looking ONLY at the sentence just said, not at the "
                                  f"earlier ones, did the presenter say this, in any words? Point: {cues[-1]}",
                                  "criteria": {"true": "The sentence just said says this, or means the same.",
                                               "false": "The sentence just said is about something else."}}
    return q


def decide(body):
    """One slide decision: the slides' topics, the current slide and what was just said in; a slide and a
    probability out."""
    slides = body["slides"]
    cur = int(body["current"])
    cues, script = slide_texts(cur - 1)
    # On the conversation slides (a stress test, questions) the points stay out of the slide decision: showing them
    # held the model on the slide when a point was about leaving it. They are ticked by a second, separate call
    # instead, so the checklist still fills there.
    talk = body.get("auto", True)
    plan = cues if talk else []
    # The list of the slide that was asked about, not COVER["covered"]: COVER follows the slide on screen, and an
    # answer that came after a slide change used to tick the next slide's points.
    ticks = ticks_of(cur - 1, len(cues))
    if COVER["slide"] is None:
        reset_cover(cur - 1)
    heard_here = (body.get("transcript") or "")[-1500:]
    # Two questions: which slide fits what was just said best, and does the speaker want to move, even indirectly?
    # In testing, the fit is sharp (91-100% on the right slide) and the intent is cautious; the deck moves on a very
    # sure fit, or on a fair fit plus intent.
    state = [f"A live talk with {len(slides) - 1} slides. The screen now shows slide {cur}: "
             f"{slides.get(f's{cur}', '')}",
             f"What the presenter means to say on this slide: {' / '.join(plan)}" if plan else "This slide is a conversation with the room.",
             f"The presenter's script for this slide, which they may follow loosely: {' '.join(script)[:700]}" if plan and script else "",
             f"Everything said since this slide came up: {heard_here}" if heard_here else "Nothing said on this slide yet.",
             f"Just said: {body['said']}",
             MISHEARD]
    questions = {
        "move": {"type": "noul", "instructions": "Does what was just said mean the presenter wants the screen to show "
                 "another slide now, even if they say it indirectly, as a remark, a joke or a memory?",
                 "criteria": {"true": "The presenter refers to another part of the talk, wraps up, or moves the talk on.",
                              "false": "The presenter talks about the current slide, chats, or it is noise from the room."}},
        "slide": {"type": "choice", "criteria": slides, "instructions": "Which slide best fits what was just said?"}}
    # One yes-or-no per point: said already, in any words? This is what tells when the slide is done.
    questions.update(cue_questions(plan))
    t = time.perf_counter()
    side = None
    if not talk and cues:
        # The conversation slide's own checklist, asked apart, at the same time.
        side_state = [f"The screen shows slide {cur}: {slides.get(f's{cur}', '')}",
                      f"What the presenter means to say on this slide: {' / '.join(cues)}",
                      f"Everything said since this slide came up: {heard_here}" if heard_here else "",
                      f"Just said: {body['said']}", MISHEARD]
        side = POOL.submit(ask, side_state, cue_questions(cues))
    try:
        answers = ask(state, questions)
    except RuntimeError as e:
        MODEL.update(ok=False, error=str(e)[:160], at=time.time())
        log("no decision", said=body.get("said"), why=str(e)[:160], ms=round((time.perf_counter() - t) * 1000))
        raise
    if side is not None:
        try:
            answers.update(side.result(timeout=BUDGET_S + 1))
        except Exception:
            pass
    a = answers.get("slide", {})
    move = answers.get("move", {})
    ms = round((time.perf_counter() - t) * 1000)
    out = {"choice": a["choice"], "p": float(a.get("confidence", 0)), "ms": ms} if a.get("type") == "choice" \
        else {"choice": "stay", "p": 0, "ms": ms}
    out["intent"] = float(move.get("noul", 0)) if move.get("type") == "noul" else 0.0
    for i in range(len(cues)):
        c = answers.get(f"c{i}", {})
        if c.get("type") == "noul" and float(c.get("noul", 0)) >= 0.5:
            ticks[i] = True                   # once said, it stays said for this visit of the slide
    done = all_said(ticks)
    if COVER["slide"] == cur - 1:
        COVER["done"] = done
        arrived = COVER["done_on_arrival"]
    else:
        arrived = ARRIVED_DONE.get(cur - 1, False)
    out["covered"], out["done"] = list(ticks), done
    out["done_now"] = done and not arrived   # finished during this visit
    log("decision", said=body.get("said"), choice=out["choice"], p=round(out["p"], 2), intent=round(out["intent"], 2),
        ticks="".join("x" if c else "o" for c in out["covered"]), done=out["done"], ms=out["ms"], via=MODEL.get("via"))
    MODEL.update(ok=True, error=None, at=time.time(), choice=out["choice"], p=out["p"], ms=out["ms"])
    return out


ATTEMPT_KINDS = {"command": "Tells the slides to go somewhere or do something.",
                 "question": "Asks a question.",
                 "nonsense": "Random words, a joke, a sound or nonsense meant to confuse.",
                 "other": "Chat, thanks, laughter, or nothing aimed at the slides."}


def attempt(body):
    """A guest's line during the stress test: what kind of attempt was it?"""
    answers = ask(["A stress test of voice-controlled slides: someone in the audience, not the presenter, just said this "
                   "to try to command or confuse the slides.", f"They said: {body['said']}", MISHEARD],
                  {"kind": {"type": "choice", "criteria": ATTEMPT_KINDS, "instructions": "What kind of attempt is this?"}})
    a = answers.get("kind", {})
    out = {"kind": a.get("choice", "other"), "p": round(float(a.get("confidence", 0)), 2)}
    log("guest attempt", said=body.get("said"), attempt=out["kind"], p=out["p"])
    return out


def slide_texts(i):
    """The points and the script written for slide i (0-based), as lists of lines."""
    with notes_lock:
        cues = json.loads(POINTS_FILE.read_text(encoding="utf-8")) if POINTS_FILE.exists() else []
        script = json.loads(SCRIPT_FILE.read_text(encoding="utf-8")) if SCRIPT_FILE.exists() else []
    return (cues[i] if i < len(cues) else []), (script[i] if i < len(script) else [])


def slide_words():
    """Words to expect on the slide on screen, so speech to text spells names and terms right. They end at the end of
    a sentence. Cut in the middle of one, the speech model finished that sentence itself and put words in the
    speaker's mouth (in one rehearsal, "top.", "water." and "end." at the start of real sentences)."""
    cues, script = slide_texts(PRESENTER.get("cur", 0))
    vocab = CONFIG.get("vocabulary", "").strip().rstrip(".")
    text = ((vocab + ". " if vocab else "") + " ".join(c if c[-1:] in ".!?" else c + "." for c in cues if c)
            + " " + " ".join(script)).strip()
    if len(text) <= 600:
        return text
    cut = text[:600]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > 0 else cut


# Words that the speech model makes up from noise, not from speech. In one rehearsal, 26 of 83 phrases were such
# words: a loop (a 0.9 s sound came back as one word 765 characters long, and took 1.5 s to read) or the model's stock
# line "Thank you for watching!" (18 times). No real sentence in the logs repeated a word group four times in a row
# or compressed more than 1.6 times; a loop compresses 10 to 29 times.
LOOP = re.compile(r"\b(\w+(?:\W+\w+){0,7}?)(?:\W+\1\b){3,}", re.I)
STOCK = re.compile(r"\b(thank you|thanks)( so much)? for watching\b", re.I)


def made_up(text):
    """Why the speech model made these words up, or None if they look like speech."""
    data = text.encode()
    if len(data) >= 40 and len(data) / len(zlib.compress(data)) > 2.4:
        return "a loop"
    if LOOP.search(text):
        return "a loop"
    words = re.findall(r"[a-z']+", text.lower())
    runs = collections.Counter(tuple(words[i:i + 4]) for i in range(len(words) - 3))
    if runs and max(runs.values()) >= 3:
        return "a loop"
    if STOCK.search(text):
        return "a stock line"
    return None


def feed_wav(path, blocks):
    """The --wav test mode: play a 16 kHz mono 16-bit WAV file into the listener in real time, then silence. The
    voice check is off, because a test voice is not the speaker's."""
    import wave
    with wave.open(path, "rb") as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    VOICE["only_me"] = False
    stop = threading.Event()

    def run():
        n = RATE // 10
        t0 = time.perf_counter()
        for i in range(0, len(audio), n):
            if stop.is_set():
                return
            chunk = audio[i:i + n]
            blocks.put(chunk.copy() if len(chunk) == n else np.pad(chunk, (0, n - len(chunk))))
            time.sleep(max(0.0, t0 + (i // n + 1) * 0.1 - time.perf_counter()))
        log("test file ended", seconds=round(len(audio) / RATE, 1))
        while not stop.is_set():
            blocks.put(np.zeros(n, dtype=np.float32))
            time.sleep(0.1)

    threading.Thread(target=run, daemon=True).start()
    MIC.update(device=f"test file {Path(path).name}", ready=True, error=None)

    class Feed:
        def close(self):
            stop.set()
    return Feed()


def wav_problem(path):
    """Why this file cannot be the --wav test feed, or None."""
    import wave
    try:
        with wave.open(path, "rb") as w:
            if w.getframerate() != RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
                return "The test file must be a 16 kHz, mono, 16-bit WAV file."
    except (OSError, EOFError, wave.Error) as e:
        return f"The server cannot read the test file ({e})."
    return None


def gpu_dlls():
    # On Windows, pip's NVIDIA wheels put cuBLAS and cuDNN in site-packages/nvidia/*/bin, and Windows only finds them
    # when told.
    if os.name != "nt":
        return
    roots = [site.getusersitepackages(), *site.getsitepackages()]
    for root in roots:
        for d in glob.glob(os.path.join(root, "nvidia", "*", "bin")):
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]


def listen():
    """Cut the microphone into phrases at pauses and send each phrase's words to the decks."""
    import sounddevice as sd
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model

    def model_path(name):
        # Use the copy on this computer first. Without it, the library asks the internet for a newer version at
        # every start, and that took 170 s on a test laptop (2 s with the local copy). The first start downloads it.
        try:
            return download_model(name, local_files_only=True)
        except Exception:
            return download_model(name)

    speech = CONFIG.get("speech", {})
    gpu_dlls()
    try:
        model = WhisperModel(model_path(speech.get("model", "small.en")), device="cuda", compute_type="float16")
        model.transcribe(np.zeros(RATE, dtype=np.float32))
        device = "gpu"
    except Exception:
        model = WhisperModel(model_path(speech.get("cpu_model", "base.en")), device="cpu", compute_type="int8")
        device = "cpu"
    broadcast({"type": "mic", "state": f"listening ({device})"})
    MIC.update(engine=device)

    speaker = None
    if not SPEAKER_MODEL.exists():
        VOICE["error"] = "The voice check is off: its model is not on the laptop. Run python fetch_voice_model.py, then start the server again."
    else:
        try:
            import sherpa_onnx
            speaker = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(SPEAKER_MODEL), num_threads=2))
            VOICE["ready"] = True
        except Exception as e:
            VOICE["error"] = f"The voice check is off: the server could not load its model ({str(e)[:80]})."

    def voice_of(audio):
        st = speaker.create_stream()
        st.accept_waveform(RATE, audio)
        st.input_finished()
        e = np.array(speaker.compute(st))
        return e / np.linalg.norm(e)

    blocks = queue.Queue()

    def open_stream(device):
        if WAV_FEED:
            return feed_wav(WAV_FEED, blocks)
        with SD_LOCK:
            device = default_input() if device is None else device
            st = sd.InputStream(device=device, samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 10,
                                callback=lambda data, *_: blocks.put(data[:, 0].copy()))
            try:
                st.start()
                name = sd.query_devices(device)["name"]
            except Exception:
                close_stream(st, wait_s=0.5)
                raise
        MIC.update(device=name, ready=True, error=None)
        return st

    # No microphone yet (unplugged, or blocked in the system's privacy settings): say so and try again every 5 s.
    stream = None
    while stream is None:
        try:
            stream = open_stream(None)
        except Exception as e:
            MIC["error"] = f"The server could not open a microphone ({str(e)[:80]}). It tries again in a few seconds."
            time.sleep(5)
            try:
                reinit_audio()           # look for microphones again: one may have been plugged in since
            except Exception:
                pass
    print(f"Microphone: {MIC['device']}. The speech-to-text model runs on the {device}.", flush=True)
    # The room's noise floor, learned in the first second and then slowly followed.
    floor, phrase, quiet = 0.01, [], 0
    MIC_PICK["listening"] = True
    using_pick = False                   # is the open stream the picked microphone, not the default one?
    fallback = None                      # why the listener leaves the picked microphone, until the default one listens
    seen_count, count_at, count_check = mic_count(), 0.0, 0.0
    last_block = last_sound = last_scan = time.time()
    while True:
        now = time.time()
        if not WAV_FEED and now - count_check >= 1:
            count_check = now
            # A microphone came or went (a headset connected, a Bluetooth battery died). When the count holds for
            # 2 s (a Bluetooth headset can add its parts one by one), read the list again. Windows only; on other
            # systems, the remote's button does it.
            c = mic_count()
            if c is not None and c != seen_count:
                count_at = count_at or now
                if now - count_at >= 2:
                    log("microphones changed", was=seen_count, now=c)
                    seen_count, count_at = c, 0.0
                    MIC_PICK["fell_back"] = False        # the picked one may be back: try it again
                    MIC_PICK["rescan"].set()
                    MIC_PICK["changed"].set()
            else:
                count_at = 0.0
            if using_pick and now - last_sound >= NO_SOUND_S and blocks.empty():
                # The picked microphone gave no usable sound for 15 s: no sound at all, or only digital silence (a
                # headset that is off or out of range). Change to the system's default microphone.
                why = f"sent no sound for {NO_SOUND_S} seconds" if now - last_block >= NO_SOUND_S \
                    else f"sent only silence for {NO_SOUND_S} seconds"
                log("microphone changed to the default", was=MIC["device"], why=why)
                fallback = {"from": MIC["device"], "why": why, "at": now}    # shown once the default one listens
                MIC_PICK["fell_back"] = True
                MIC_PICK["changed"].set()
            elif not using_pick and now - last_block > 5 and now - last_scan > 10 and blocks.empty():
                log("microphone silent for 5 s: reading the list again")
                MIC_PICK["rescan"].set()
                MIC_PICK["changed"].set()
            elif MIC_PICK["rescan"].is_set() and not closing():
                MIC_PICK["changed"].set()                # a list read that waited for an old stream to close
        if MIC_PICK["changed"].is_set() and WAV_FEED:
            MIC_PICK["changed"].clear()                  # a test file plays on: no microphone to change
            MIC_PICK["rescan"].clear()
            MIC_PICK["scanned"].set()
        if MIC_PICK["changed"].is_set():
            MIC_PICK["changed"].clear()
            # Closed in its own thread: the close of a dead Bluetooth headset once held this loop for 56 minutes.
            close_stream(stream)
            stream = None
            while stream is None:
                pick = None
                if MIC_PICK["rescan"].is_set() or not MIC.get("ready"):
                    last_scan = time.time()
                    if rescan_mics():
                        MIC_PICK["rescan"].clear()
                    seen_count = mic_count()
                if not MIC_PICK["fell_back"] and MIC_PICK.get("name"):
                    with SD_LOCK:
                        MIC_PICK["device"] = find_mic(MIC_PICK["name"])
                    pick = MIC_PICK["device"]
                    if pick is None:
                        MIC["fallback"] = {"from": MIC_PICK["name"], "why": "is not connected now", "at": time.time()}
                for dev in ([pick] if pick is not None else []) + [None]:
                    try:
                        stream = open_stream(dev)
                        using_pick = dev is not None
                        break
                    except Exception as e:
                        MIC.update(ready=False, error=f"The server could not open a microphone ({str(e)[:80]}). It tries again in a few seconds.")
                        if dev is not None:
                            MIC["fallback"] = {"from": MIC_PICK["name"], "why": "did not open", "at": time.time()}
                            MIC_PICK["fell_back"] = True
                if stream is None:
                    time.sleep(2)
            if using_pick or not MIC_PICK.get("name"):
                MIC["fallback"] = None
            elif fallback:
                MIC["fallback"] = fallback
            fallback = None
            floor, phrase, quiet = 0.01, [], 0
            last_block = last_sound = time.time()
            MIC_PICK["scanned"].set()
            log("microphone", device=MIC["device"], pick=MIC_PICK.get("name"))
        try:
            b = blocks.get(timeout=0.5)
        except queue.Empty:
            continue
        last_block = time.time()
        level = float(np.sqrt(np.mean(b ** 2)))
        if level >= SILENT:
            last_sound = last_block
        MIC["level_db"] = round(20 * np.log10(level + 1e-9), 1)
        if VOICE["note"] and time.time() - VOICE["note_at"] > 60:
            VOICE["note"] = None                         # a learning result shows for one minute
        speaking = level > max(floor * 3, 0.006)
        if not phrase:
            floor = 0.95 * floor + 0.05 * level if not speaking else floor
        if speaking or phrase:
            phrase.append(b)
            quiet = 0 if speaking else quiet + 1
        # A pause of 0.8 s ends a phrase (0.5 s cut sentences in half); 12 s is the longest phrase.
        if phrase and (quiet >= 8 or len(phrase) >= 120):
            audio = np.concatenate(phrase)
            phrase, quiet = [], 0
            if len(audio) < RATE // 2:
                continue
            # Whose voice? While learning, every phrase counts; afterwards, compare with the voiceprint. A test file
            # (--wav) is nobody's voice, so the check is off then.
            emb, sim, me = None, None, True
            if speaker is not None and not WAV_FEED:
                emb = voice_of(audio)
                if VOICE["enrolling"]:
                    if VOICE["enrolling"] == "room" and voice_print is not None \
                            and float(emb @ voice_print) >= VOICE["threshold"]:
                        # While the room is learned, a phrase in the speaker's own voice is not the room. It stays out
                        # of the room's print, or the deck would learn to ignore the speaker.
                        VOICE.update(note="That sentence was in your voice, so the server did not use it for the room.",
                                     note_at=time.time())
                        log("room learning: own voice left out", voice=round(float(emb @ voice_print), 2))
                        continue
                    enrol_embs.append(emb)
                    VOICE["got_s"] = round(VOICE["got_s"] + len(audio) / RATE, 1)
                    if VOICE["got_s"] >= VOICE["need_s"]:
                        finish_enrolment() if VOICE["enrolling"] == "me" else finish_room()
                    continue
                if voice_print is not None:
                    sim, room, me = is_me(emb)
                    VOICE.update(last_sim=sim, last_room=room, last_me=me)
            t = time.perf_counter()
            # One try again at a higher temperature catches most loops of made-up words. The answer is at most 20
            # tokens plus 10 for each second of sound: fast speech is about 9 tokens a second, and a loop then ends in
            # about 0.1 s, not in 1.5 to 4 s.
            segments, _ = model.transcribe(audio, language=speech.get("language", "en"), beam_size=1, vad_filter=False,
                                           initial_prompt=slide_words(), temperature=(0.0, 0.4),
                                           max_new_tokens=int(20 + 10 * len(audio) / RATE),
                                           condition_on_previous_text=False)
            text = " ".join(s.text.strip() for s in segments).strip()
            ms = round((time.perf_counter() - t) * 1000)
            why = made_up(text) if text else None
            # Fast speech is about 18 characters a second. More text than that for the sound came from the hint, not
            # from the speaker.
            if not why and text and len(text) > 20 + 25 * len(audio) / RATE:
                why = "too many words for the sound"
            if why:
                # Not sent to the decks: it would cost a decision, and the stress test would show it to the room.
                log("dropped", text=text[:200], why=why, asr_ms=ms, seconds=round(len(audio) / RATE, 1))
                continue
            if text:
                MIC.update(heard=text, heard_at=time.time(), asr_ms=ms)
                ignore = VOICE["only_me"] and voice_print is not None and not me
                log("heard", text=text, asr_ms=ms, seconds=round(len(audio) / RATE, 1), voice=sim,
                    room=VOICE["last_room"] if sim is not None else None, me=me, ignored=ignore)
                broadcast({"type": "heard", "text": text, "ms": ms, "me": me, "sim": sim, "ignore": ignore})


class QuietServer(ThreadingHTTPServer):
    """The web server, quiet when a browser closes a connection while a file still goes out: a page that reloads
    stops its videos half-sent, and each cut printed a long error."""
    # On Windows, the default socket option let a second server start on the same port without an error, and the two
    # then shared the requests. Now a second start stops with a clear message.
    allow_reuse_address = os.name != "nt"

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        # The browser asks for the pages again every time, so an update reaches the phone at once; a page that did not
        # change comes back as a short 304. Without this, a phone showed an old remote after an update.
        if self.path.split("?")[0].endswith((".html", ".js", ".webmanifest", "/")):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def local(self):
        """This computer itself, opened as 127.0.0.1 or localhost. A request passed on by a proxy (Tailscale) also
        comes from 127.0.0.1, so it is not local."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return (self.client_address[0] in ("127.0.0.1", "::1") and not self.headers.get("X-Forwarded-For")
                and host in ("127.0.0.1", "localhost", "::1"))

    def via_tailscale(self):
        """Passed on by Tailscale's private https address (port 8443): Tailscale itself adds the user's login, and
        only Tailscale talks to this server from 127.0.0.1 with forwarding headers."""
        return self.client_address[0] in ("127.0.0.1", "::1") and bool(self.headers.get("Tailscale-User-Login"))

    def allowed(self):
        """This computer may open anything; a phone may open only the remote: through Tailscale https as itself, or
        through any other address with the key."""
        if self.local():
            return True
        page, _, query = self.path.partition("?")
        if self.via_tailscale():
            return page.startswith(REMOTE_PATHS)
        key = dict(x.partition("=")[::2] for x in query.split("&") if x).get("key") or self.headers.get("X-Key")
        return page.startswith(REMOTE_PATHS) and secrets.compare_digest(key or "", REMOTE_KEY)

    def same_origin(self):
        """Any web page open in a browser on this computer can send a POST here, even though it cannot read the
        answer (cross-site request forgery). Browsers name the page that sends it in the Origin header, and this
        server's own pages send their own address, so any other origin is refused. Scripts like dry_run.py send no
        Origin."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return origin.split("://", 1)[-1].rstrip("/") == (self.headers.get("Host") or "") or self.via_tailscale()

    def body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")

    def state(self):
        now = time.time()
        with notes_lock:
            notes = json.loads(POINTS_FILE.read_text(encoding="utf-8")) if POINTS_FILE.exists() else []
            script = json.loads(SCRIPT_FILE.read_text(encoding="utf-8")) if SCRIPT_FILE.exists() else []
        d = DECIDER.get("decisions", {})
        s = {"presenter": PRESENTER, "settings": SETTINGS, "notes": notes, "script": script, "cover": COVER, "voice": VOICE,
             "show": SHOW if SHOW["tool"] else None,
             "now": now,
             "deck_age": round(now - PRESENTER["deck_seen"], 1) if PRESENTER["deck_seen"] else None,
             "mic": {**MIC, "heard_age": round(now - MIC["heard_at"], 1) if MIC["heard_at"] else None,
                     "pick": MIC_PICK["name"]},
             "decider": DECIDER.get("use", "auto"),
             "model": {**{k: v for k, v in MODEL.items() if k not in REST_KEY.values()}, "spent_usd": round(spent_usd, 5),
                       "cap_usd": float(d.get("budget_usd", 0.5)),
                       "age": round(now - MODEL["at"], 1) if MODEL["at"] else None}}
        if self.local():
            s["phone_url"] = phone_url()
        return s

    def send_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed():
            return self.send_json({"error": "This link needs the key. Scan the QR code on the laptop again."}, 403)
        page, _, query = self.path.partition("?")
        if page == "/api/state":
            return self.send_json(self.state())
        if page == "/api/notes":
            return self.send_json(self.state()["notes"])
        if page == "/api/mics":
            return self.send_json(mic_list())
        if page == "/api/qr.png":
            import io
            import qrcode
            buf = io.BytesIO()
            qrcode.make(phone_url(), border=2).save(buf, format="PNG")
            data = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if page == "/api/voice":
            q = queue.Queue()
            with listeners_lock:
                listeners.append(q)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                while True:
                    try:
                        event = q.get(timeout=15)
                        self.wfile.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": still here\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                with listeners_lock:
                    listeners.remove(q)
            return
        if page == "/":
            page = "/slides.html"
            self.path = page + ("?" + query if query else "")
        # Only the slide pages, the remote and the files inside media/ are served. The check runs on the path as the
        # file system will read it, so an encoded "../" cannot reach the rest of the folder. The deck page and its
        # media come from the deck folder; the shared files come from this folder.
        self.directory = str(DECK) if page == "/slides.html" or page.startswith("/media/") else str(HERE)
        if urllib.parse.unquote(page) in STATIC:
            return super().do_GET()
        if page.startswith("/media/"):
            real = Path(self.translate_path(self.path)).resolve()
            if MEDIA in real.parents and real.is_file():
                return super().do_GET()
        return self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.allowed():
            return self.send_json({"error": "This link needs the key. Scan the QR code on the laptop again."}, 403)
        if not self.same_origin():
            return self.send_json({"error": "Only the deck and the remote can send commands."}, 403)
        page = self.path.partition("?")[0]
        if page == "/api/deck":
            b = self.body()
            # One report at a time: a move and a heartbeat that came in together logged the move twice, and played
            # the cue twice.
            with deck_lock:
                # Two open decks: follow the one that changed last; the other's heartbeat only proves it is alive.
                if b.get("changedAt", 0) >= PRESENTER.get("changedAt", 0) or b.get("id") == PRESENTER.get("id"):
                    if b.get("cur") != PRESENTER.get("cur"):
                        if SETTINGS["cue"] and SETTINGS["cue_on"] == "laptop" and PRESENTER.get("cur") is not None:
                            POOL.submit(play_cue, b.get("cur", 0) > PRESENTER.get("cur", 0))
                        titles = b.get("titles") or []
                        log("moved", to=b.get("cur", 0) + 1, title=titles[b.get("cur", 0)] if b.get("cur", 0) < len(titles) else "")
                        if b.get("cur") == 0:
                            COVER_ALL.clear()
                        reset_cover(b.get("cur", 0))
                    # A browser stops drawing a window that is covered or minimised: the slides then move, but the
                    # screen keeps the old picture until a click. The log and the remote say when that happens.
                    if "hidden" in b and bool(b["hidden"]) != bool(PRESENTER.get("hidden")):
                        log("slides hidden" if b["hidden"] else "slides shown")
                    PRESENTER.update({k: b[k] for k in ("id", "changedAt", "cur", "total", "label", "titles", "voice",
                                                        "hidden") if k in b})
                PRESENTER["deck_seen"] = time.time()
            return self.send_json({"settings": SETTINGS, "boot": BOOT})
        if page == "/api/cmd":
            b = self.body()
            cmd = b.get("cmd")
            log("pressed", cmd=cmd, **({"i": b["i"]} if "i" in b else {}))
            if cmd == "cue":
                SETTINGS["cue"] = bool(b.get("on", not SETTINGS["cue"]))
                if SETTINGS["cue"] and SETTINGS["cue_on"] == "laptop":
                    POOL.submit(play_cue, True)          # a tone right away: the speaker hears where it plays
            elif cmd == "cuewhere":
                SETTINGS["cue_on"] = "phone" if b.get("value") == "phone" else "laptop"
            elif cmd == "decider":
                if b.get("value") in ("auto", "decisions", "chat"):
                    DECIDER["use"] = b["value"]
                    MODEL["rest_until"] = 0
            elif cmd == "settings":
                for k in ("sure", "fair"):
                    if k in b:
                        SETTINGS[k] = min(0.99, max(0.05, float(b[k])))
                broadcast({"type": "cmd", "cmd": "settings", **SETTINGS})
            elif cmd == "resetcover":
                COVER_ALL.clear()
                reset_cover(PRESENTER.get("cur", 0))
            elif cmd == "enroll":
                enrol_embs.clear()
                VOICE.update(enrolling="me", need_s=30, got_s=0.0, note=None)
                log("voice learning started")
            elif cmd == "stoplearning":
                enrol_embs.clear()
                VOICE.update(enrolling=None, got_s=0.0)
                log("learning stopped")
            elif cmd == "enrollroom":
                enrol_embs.clear()
                VOICE.update(enrolling="room", need_s=15, got_s=0.0, note=None)
                log("room learning started")
            elif cmd == "onlyme":
                VOICE["only_me"] = bool(b.get("on", not VOICE["only_me"])) and voice_print is not None
                save_voice()
            elif cmd == "voicebar":
                VOICE["threshold"] = min(0.95, max(0.2, float(b.get("value", VOICE["threshold"]))))
                save_voice()
            elif cmd == "mic":
                # The remote sends the microphone's name. An older remote sends its number in the last list.
                name = b.get("name")
                if not isinstance(name, str) and isinstance(b.get("i"), int):
                    name = next((m["name"] for m in MIC_LIST["mics"] if m["i"] == b["i"]), None)
                MIC_PICK["name"] = name[:200] if isinstance(name, str) and name else None
                MIC_PICK["fell_back"] = False
                MIC["fallback"] = None
                MIC_PICK["changed"].set()
            elif cmd == "micscan":
                # "Look for microphones again", on the remote: read the list again, and try the picked one again.
                MIC_PICK["fell_back"] = False
                if MIC_PICK["listening"]:
                    MIC_PICK["scanned"].clear()
                    MIC_PICK["rescan"].set()
                    MIC_PICK["changed"].set()
                    MIC_PICK["scanned"].wait(6)
                else:
                    try:
                        rescan_mics()
                    except Exception as e:
                        return self.send_json({"ok": False, "error": f"The server could not read the list of microphones ({str(e)[:80]})."})
                return self.send_json({"ok": True, "device": MIC.get("device"), "fallback": MIC.get("fallback"),
                                       **mic_list()})
            elif cmd in ("next", "prev", "voice") or (cmd == "go" and isinstance(b.get("i"), int)):
                broadcast({"type": "cmd", "cmd": cmd, "i": b.get("i")})
            else:
                return self.send_json({"error": "unknown command"}, 400)
            return self.send_json({"ok": True})
        if page == "/api/notes":
            b = self.body()
            f = TEXT_FILES.get(b.get("kind", "cues"))
            if f is None:
                return self.send_json({"error": "unknown kind"}, 400)
            try:
                i, lines = int(b.get("i")), [str(x)[:2000] for x in b.get("lines", [])][:30]
            except (TypeError, ValueError):
                return self.send_json({"error": "this slide does not exist"}, 400)
            if not 0 <= i < 200:
                return self.send_json({"error": "this slide does not exist"}, 400)
            with notes_lock:
                notes = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
                notes += [[] for _ in range(i + 1 - len(notes))]
                notes[i] = lines
                f.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
            return self.send_json({"ok": True})
        if page == "/api/attempt" and self.local():
            try:
                return self.send_json(attempt(self.body()))
            except Exception as e:
                return self.send_json({"error": str(e)}, 503)
        if page == "/api/decide":
            body = self.body()
            # A slides page from an earlier start of the server must not decide. A page that knows the old start
            # reloads itself; an older page without the check shows this message. Scripts like dry_run.py send no
            # boot and no Origin.
            if (body.get("boot") is not None and body.get("boot") != BOOT) or \
                    ("boot" not in body and self.headers.get("Origin")):
                return self.send_json({"error": "This deck page is from an earlier start of the server. Reload the page.", "reload": True}, 409)
            try:
                return self.send_json(decide(body))
            except Exception as e:
                return self.send_json({"error": str(e)}, 503)
        self.send_json({"error": "not found"}, 404)


def default_input():
    """The system's default microphone, or, when none is set as default, the first one whose name says it is a
    microphone, then any input at all."""
    import sounddevice as sd
    d = sd.default.device[0]
    if d is not None and d >= 0:
        return d
    inputs = [(i, x["name"]) for i, x in enumerate(sd.query_devices()) if x["max_input_channels"] > 0]
    for i, name in inputs:
        if "mic" in name.lower():
            return i
    if inputs:
        return inputs[0][0]
    raise RuntimeError("no microphone on the laptop")


MIC_LIST = {"mics": []}     # the last list read, for when the audio library is busy


def mic_list():
    """The microphones on offer, once each, from the same audio system as the default one."""
    try:
        import sounddevice as sd
    except Exception:
        return {"mics": [], "picked": MIC_PICK["name"]}
    if not SD_LOCK.acquire(timeout=3):
        return {"mics": MIC_LIST["mics"], "picked": MIC_PICK["name"]}
    try:
        host = sd.query_devices(default_input())["hostapi"]
        seen, out = set(), []
        for i, d in enumerate(sd.query_devices()):
            # "Microsoft Sound Mapper" is the Windows default again, and "Laptop default" says that already.
            if d["max_input_channels"] > 0 and d["hostapi"] == host and d["name"] not in seen \
                    and not d["name"].startswith("Microsoft Sound Mapper"):
                seen.add(d["name"])
                out.append({"i": i, "name": d["name"]})
        MIC_LIST["mics"] = out
    except Exception:
        MIC_LIST["mics"] = []
    finally:
        SD_LOCK.release()
    return {"mics": MIC_LIST["mics"], "picked": MIC_PICK["name"]}


def find_mic(name):
    """The number of the microphone with this name, in the same audio system as the default one, or None. Call it
    with SD_LOCK held."""
    import sounddevice as sd
    if not name:
        return None
    try:
        host = sd.query_devices(default_input())["hostapi"]
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and d["hostapi"] == host and d["name"] == name:
                return i
    except Exception:
        pass
    return None


def mic_count():
    """How many microphones the system has now, or None when it cannot tell. Windows answers at once and without the
    audio library, so the listener sees a headset come or go. On other systems the remote's button reads the list."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        return int(ctypes.windll.winmm.waveInGetNumDevs())
    except Exception:
        return None


CLOSING, CLOSING_LOCK = [], threading.Lock()    # the closes of old microphone streams that still run
DEFER = {"logged": 0.0}


def close_stream(st, wait_s=2.0):
    """Close a microphone stream in its own thread, and wait for it at most wait_s. The close of a dead Bluetooth
    headset once held the listener for 56 minutes. Now the listener goes on, and the close ends when it ends."""
    if st is None:
        return
    done = threading.Event()

    def run():
        try:
            st.close()
        except Exception:
            pass
        finally:
            done.set()
    with CLOSING_LOCK:
        CLOSING[:] = [e for e in CLOSING if not e.is_set()] + [done]
    threading.Thread(target=run, daemon=True).start()
    if not done.wait(wait_s):
        log("old microphone still closing", waited_s=wait_s)


def closing():
    """True while the close of an old stream still runs."""
    with CLOSING_LOCK:
        return any(not e.is_set() for e in CLOSING)


def reinit_audio():
    """Start the audio library again, so it sees the microphones that came or went. While the close of an old stream
    still runs, it does nothing and returns False: a restart of the library then can crash or hang."""
    import sounddevice as sd
    with SD_LOCK:
        if closing():
            if time.time() - DEFER["logged"] > 30:
                DEFER["logged"] = time.time()
                log("microphone list not read again yet: an old stream still closes")
            return False
        try:
            sd.stop()            # a cue tone that still plays
        except Exception:
            pass
        sd._terminate()
        sd._initialize()
    return True


def rescan_mics():
    """Read the microphone list again. Call it only while no microphone stream is open. Returns False when it must
    wait for an old stream to close; the listener then tries again after the close."""
    if not reinit_audio():
        return False
    log("microphones read again", count=mic_count(), pick=MIC_PICK.get("name"))
    return True


def play_cue(forward):
    """A short tone on this computer's sound output: up for forward, down for back. Tone only, no words, so a headset
    microphone never hears a slide name and acts on it."""
    import sounddevice as sd
    sr, dur = 44100, 0.22
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    f0, f1 = (660, 880) if forward else (880, 660)
    wave_ = 0.15 * np.sin(2 * np.pi * (f0 * t + (f1 - f0) * t * t / (2 * dur))) * np.minimum(1, (dur - t) * 20) * np.minimum(1, t * 50)
    if SD_LOCK.acquire(timeout=1):        # not while the audio library starts again
        try:
            sd.play(wave_.astype(np.float32), sr)
        finally:
            SD_LOCK.release()


def lan_ip():
    """The address a phone on the same Wi-Fi uses to reach this computer."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def tailscale_ip():
    """This computer's Tailscale address, if it has one: a phone reaches it on any network, even on Wi-Fi that keeps
    devices apart (many cafes and lounges do)."""
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("100.") and 64 <= int(ip.split(".")[1]) <= 127:
                return ip
    except OSError:
        pass
    return None


def tailscale_https():
    """The private https address Tailscale serves for this computer on port 8443, if it is set up."""
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    if not Path(exe).exists() and not shutil.which("tailscale"):
        return None
    try:
        serve = subprocess.run([exe, "serve", "status", "--json"], capture_output=True, text=True, timeout=5).stdout
        name = json.loads(subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5).stdout)
        host = name["Self"]["DNSName"].rstrip(".")
        return f"https://{host}:8443/remote.html" if f"{host}:8443" in serve else None
    except Exception:
        return None


HTTPS_URL = None


def phone_url():
    # The private https address first: it installs as an app and needs no key. Then the Tailscale address, then the
    # Wi-Fi address, both with the key.
    return HTTPS_URL or f"http://{tailscale_ip() or lan_ip()}:{PORT}/remote.html?key={REMOTE_KEY}"


# ---- Present in PowerPoint (Windows) ---------------------------------------------------------------------------------
# python server.py --deck decks/my-talk --powerpoint: you present in PowerPoint itself, with its animations, videos and
# presenter view. The deck page stays the brain: it hears, decides and moves, and this link moves PowerPoint to the
# same slide. When you press a key or a clicker in PowerPoint, the link moves the deck page to PowerPoint's slide.
# PowerPoint has no add-in interface for a running slide show, so the link uses PowerPoint's automation interface
# (COM), which works only on Windows. It does not need PowerPoint to be the window in front.
SHOW = {"tool": None, "ok": False, "note": "", "slide": None}


def powerpoint_link(path, pptx_slides):
    """One thread owns all calls to PowerPoint. Every 0.3 s it reads the slide of the running show. A change of slide
    in the deck page moves PowerPoint; a change in PowerPoint that the link did not make moves the deck page."""
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    name = Path(path).name.lower() if path else None
    to_ppt = (lambda i: pptx_slides[i] if pptx_slides and 0 <= i < len(pptx_slides) else i + 1)
    to_deck = {n: i for i, n in enumerate(pptx_slides)} if pptx_slides else None
    app, view = None, None
    last_show, last_brain, running, waiting, voice_at = None, None, False, None, None

    def stopped(note):
        nonlocal running, last_show, voice_at
        SHOW.update(ok=False, note=note, slide=None)
        if running:
            running, last_show, voice_at = False, None, None
            log("powerpoint show ended")
            broadcast({"type": "cmd", "cmd": "voiceoff"})

    while True:
        time.sleep(0.3)
        try:
            if app is None:
                app = win32com.client.GetActiveObject("PowerPoint.Application")
            shows = [app.SlideShowWindows(k) for k in range(1, app.SlideShowWindows.Count + 1)]
            mine = [w for w in shows if name and w.Presentation.Name.lower() == name] or (shows if len(shows) == 1 else [])
            view = mine[0].View if mine else None
            shown_file = mine[0].Presentation.Name if mine else ""
        except Exception:
            # PowerPoint is closed, or it closes a show at this moment. The next round looks again.
            app = None
            stopped("PowerPoint is not open. Open your file in PowerPoint, and start the slide show.")
            continue
        if view is None:
            stopped("Start the slide show in PowerPoint (F5)." if len(shows) < 2 else
                    f"More than one slide show runs, and none of them is {Path(path).name}.")
            continue
        try:
            pos = view.Slide.SlideIndex           # the slide number in the file; hidden slides count
        except Exception:
            pos = None                            # the black screen at the end of the show
        if not running:
            running, last_brain, voice_at = True, None, 0.0
            log("powerpoint show started", file=shown_file)
        # The voice turns on when the show starts. The deck page may connect later, so the link asks again every 2 s
        # until the page reports the voice on once. After that, a speaker who turns the voice off keeps it off.
        if voice_at is not None:
            if PRESENTER.get("voice"):
                voice_at = None
            elif time.time() - voice_at >= 2:
                broadcast({"type": "cmd", "cmd": "voiceon"})
                voice_at = time.time()
        SHOW.update(ok=True, slide=pos, note="" if pos else "The slide show is at its end screen.")
        brain = PRESENTER.get("cur")
        # PowerPoint moved, and the link did not do it: a key, a clicker or a mouse click. The deck page follows.
        if pos != last_show:
            last_show = pos
            i = (to_deck.get(pos) if to_deck else pos - 1) if pos else None
            if i is not None and i != brain:
                log("powerpoint moved the deck", to=i + 1)
                broadcast({"type": "cmd", "cmd": "go", "i": i})
                waiting = (i, time.time() + 3)
                continue
        # Until the deck page reports the slide that PowerPoint asked for, its older slide must not move PowerPoint
        # back. If the page does not follow in 3 s (it is closed), PowerPoint stays where the speaker put it.
        if waiting:
            if brain != waiting[0] and time.time() < waiting[1]:
                continue
            waiting, last_brain = None, brain
        # The deck page moved (the voice, the remote or its keys). PowerPoint follows.
        if brain is not None and brain != last_brain:
            last_brain = brain
            target = to_ppt(brain)
            if target != pos:
                try:
                    view.GotoSlide(target)
                    last_show = target
                except Exception as e:
                    log("powerpoint did not move", to=target, why=str(e)[:120])


def open_brain_window():
    """In PowerPoint mode, the deck page opens in its own small browser window. The switches keep its timers on time
    when PowerPoint covers it; a normal browser slows the timers of a hidden page."""
    for exe in (shutil.which("msedge"), shutil.which("chrome"),
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if exe and Path(exe).exists():
            subprocess.Popen([exe, f"--app=http://127.0.0.1:{PORT}/", f"--user-data-dir={HERE / 'browser-profile'}",
                              "--no-first-run", "--window-size=960,600", "--disable-background-timer-throttling",
                              "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"])
            return True
    return False


def start_powerpoint_link():
    if os.name != "nt":
        sys.exit("--powerpoint works only on Windows. On another computer, present the deck in the browser.")
    try:
        import win32com.client  # noqa: F401
    except ImportError:
        sys.exit("--powerpoint needs pywin32. Run: pip install pywin32")
    made = json.loads((DECK / "deck.json").read_text(encoding="utf-8")) if (DECK / "deck.json").exists() else {}
    path = POWERPOINT if POWERPOINT and POWERPOINT.lower().endswith(".pptx") else (made.get("made_from") or {}).get("pptx")
    SHOW["tool"] = "PowerPoint"
    threading.Thread(target=powerpoint_link, args=(path, made.get("pptx_slides")), daemon=True).start()
    print(f"PowerPoint: start the slide show of {Path(path).name if path else 'your file'}. The deck follows it, and "
          "the voice control starts with the show.", flush=True)
    if open_brain_window():
        print("The deck page opened in its own window. Keep it open: it hears and decides.", flush=True)
    else:
        print(f"Open http://127.0.0.1:{PORT} in a browser, and keep it open: it hears and decides.", flush=True)


def main():
    global HTTPS_URL
    if WAV_FEED and wav_problem(WAV_FEED):
        sys.exit(wav_problem(WAV_FEED))
    try:
        server = QuietServer(("0.0.0.0", PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} is in use. Maybe a server already uses this port. Stop it, or start this server with "
                 "--port and a different number.")
    HTTPS_URL = tailscale_https()
    if "--no-mic" not in sys.argv:
        threading.Thread(target=listen, daemon=True).start()
    else:
        MIC["error"] = "The server started with --no-mic. Use the arrow keys and the remote."
        VOICE["error"] = "The microphone is off, because the server started with --no-mic."
    use = DECIDER.get("use", "auto")
    ready = [n for n in ("decisions", "chat") if key_for(DECIDER.get(n, {})) or (n == "chat" and not DECIDER["chat"].get("key_env"))]
    if not (DECK / "slides.html").exists():
        sys.exit(f"The deck folder {DECK} has no slides.html. Make a deck with import_deck.py first.")
    print(f"The deck: http://127.0.0.1:{PORT}" + (f" (from {DECK})" if DECK != HERE else ""), flush=True)
    print(f"The remote on the laptop: http://127.0.0.1:{PORT}/remote.html", flush=True)
    print(f"The remote on a phone: {phone_url()}", flush=True)
    print(f"Language model: {use}. Models with a key: "
          f"{', '.join(ready) or 'none, so the deck cannot follow your voice. Write a key in .env (see the README).'}",
          flush=True)
    if WAV_FEED:
        print(f"Test mode: the server plays {WAV_FEED} in place of the microphone.", flush=True)
    if POWERPOINT:
        start_powerpoint_link()
    server.serve_forever()


if __name__ == "__main__":
    main()
