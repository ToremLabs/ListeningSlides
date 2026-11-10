"""Listening Slides: a slide deck that follows your voice.

    pip install -r requirements.txt
    python server.py         then open http://127.0.0.1:8090, press F for full screen and V to listen

The phone remote (/remote.html) runs on this computer or on a phone. The phone link carries a key made at the first
start, so nobody else on the network can drive the slides.

The sound never leaves this computer: the microphone goes to a local speech-to-text model, and only the text of
each phrase goes to the decision model set in config.json. The arrow keys always work, so the voice is a bonus,
not a dependency.

Made by Adel Alouani. MIT license. A working prototype, shared as is.
"""
import glob
import json
import math
import os
import queue
import secrets
import shutil
import socket
import site
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv[:-1] else int(CONFIG.get("port", 8090))
RATE = 16000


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
REST_S = 60          # after the typed endpoint fails, the chat endpoint answers alone for this long
spent_usd = 0.0
MODEL = {"ok": None, "choice": "", "p": None, "ms": None, "error": None, "at": 0.0, "via": None, "rest_until": 0}


def key_for(section):
    return os.environ.get(section.get("key_env") or "", "").strip()


# The remote: what the deck shows, the settings, the points, and how each part is doing.
# The key is kept in a file so the phone link stays the same from one start to the next.
KEY_FILE = HERE / "remote-key.txt"
if not KEY_FILE.exists():
    KEY_FILE.write_text(secrets.token_urlsafe(9), encoding="utf-8")
REMOTE_KEY = KEY_FILE.read_text(encoding="utf-8").strip()
POINTS_FILE = HERE / "points.json"
SCRIPT_FILE = HERE / "script.json"
TEXT_FILES = {"cues": POINTS_FILE, "script": SCRIPT_FILE}
notes_lock = threading.Lock()
PRESENTER = {"cur": 0, "total": 0, "label": "", "titles": [], "voice": False, "deck_seen": 0.0}
# The earphone cue plays where the speaker's headphones are: on this computer, or on the phone.
SETTINGS = {"sure": float(CONFIG.get("sure", 0.85)), "fair": float(CONFIG.get("fair", 0.5)), "cue": False, "cue_on": "laptop"}
MIC = {"error": None, "ready": False, "device": None, "engine": None, "level_db": None, "heard": "", "heard_at": 0.0, "asr_ms": None}
# What a phone may open; everything else answers only to this computer.
REMOTE_PATHS = ("/remote.html", "/remote-icon.png", "/remote-icon-512.png", "/manifest.webmanifest", "/sw.js",
                "/api/state", "/api/cmd", "/api/notes", "/api/mics")
# The files this server shows. Nothing else in the folder is served: not the keys, the logs or the voiceprint.
STATIC = ("/slides.html", "/remote.html", "/remote-icon.png", "/remote-icon-512.png", "/manifest.webmanifest", "/sw.js")
MEDIA = (HERE / "media").resolve()
# Which microphone to listen to: None is the default one; the remote can pick another, like a Bluetooth headset.
MIC_PICK = {"device": None, "changed": threading.Event()}
# Which points have been said, in any words, per slide. A slide keeps its ticks when the talk jumps away and comes
# back; every list starts over when the talk starts again at slide 1.
COVER_ALL = {}
COVER = {"slide": None, "covered": [], "done": False, "done_on_arrival": False}


def reset_cover(slide):
    """Point the live checklist at this slide's list."""
    cues, _ = slide_texts(slide)
    ticks = COVER_ALL.get(slide)
    if ticks is None or len(ticks) != len(cues):
        ticks = COVER_ALL[slide] = [False] * len(cues)
    done = bool(cues) and all(ticks)
    COVER.update(slide=slide, covered=ticks, done=done, done_on_arrival=done)


# The run log: everything heard, decided, ticked and moved, one JSON line each, in logs/<date>.jsonl, on this
# computer only. Read it after a rehearsal to see which points were missed.
LOG_DIR = HERE / "logs"
log_lock = threading.Lock()


def log(kind, **kw):
    LOG_DIR.mkdir(exist_ok=True)
    line = json.dumps({"t": time.strftime("%H:%M:%S"), "kind": kind, "slide": PRESENTER.get("cur", 0) + 1, **kw},
                      ensure_ascii=False)
    with log_lock, open(LOG_DIR / f"{time.strftime('%Y-%m-%d')}.jsonl", "a", encoding="utf-8") as f:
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
         "last_me": None, "error": None}
if VOICE_FILE.exists():
    VOICE.update({k: v for k, v in json.loads(VOICE_FILE.read_text(encoding="utf-8")).items() if k in ("only_me", "threshold")})
voice_print = np.load(PRINT_FILE) if PRINT_FILE.exists() else None
room_print = np.load(ROOM_FILE) if ROOM_FILE.exists() else None
enrol_embs = []


def finish_room():
    """Average other people's phrases into the room's print."""
    global room_print
    mean = np.array(enrol_embs).mean(axis=0)
    room_print = mean / np.linalg.norm(mean)
    np.save(ROOM_FILE, room_print)
    VOICE.update(enrolling=None, has_room=True)
    log("room learned", phrases=len(enrol_embs))


def is_me(emb):
    """The speaker's voice or not, and the two scores behind it."""
    sim = round(float(emb @ voice_print), 2)
    room = round(float(emb @ room_print), 2) if room_print is not None else None
    me = (sim - room >= ROOM_MARGIN and sim >= 0.45) if room is not None else sim >= VOICE["threshold"]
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


def typed_decide(state, questions):
    """One call to the typed decision endpoint; returns its answers."""
    global spent_usd
    d = DECIDER["decisions"]
    if spent_usd >= float(d.get("budget_usd", 0.5)):
        MODEL.update(ok=False, error="budget used up", at=time.time())
        raise RuntimeError("the decision budget for this run is used up")
    key = key_for(d)
    if not key:
        raise RuntimeError(f"no key for the decision model: set {d.get('key_env')} in .env")
    req = urllib.request.Request(d["url"], data=json.dumps({"model": d["model"], "state": [x for x in state if x],
                                                            "questions": questions, "user": "listening-slides"}).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "X-Title": "Listening Slides"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            answer = json.load(r)
    except urllib.error.HTTPError as e:
        MODEL.update(ok=False, error=f"answered {e.code}", at=time.time())
        raise RuntimeError(f"the decision model answered {e.code}")
    except Exception:
        MODEL.update(ok=False, error="could not be reached", at=time.time())
        raise RuntimeError("the decision model could not be reached")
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
    side = POOL.submit(chat_call, ["A live talk, followed from its speech transcript.", *screen, *just, MISHEARD], {"slide": q})
    out = chat_call(state, {k: v for k, v in questions.items() if k != "slide"})
    out.update(side.result(timeout=10))
    return out


def chat_call(state, questions):
    """One call to the chat model. Returns answers shaped like the typed endpoint's.

    A chat model's own "90% sure" is a habit, not a measure: in testing it said 90% on every line and never moved.
    So it answers one letter or one yes/no per line, and the probabilities come from the model's own token
    likelihoods (logprobs). An endpoint without logprobs still works, with a flat confidence."""
    b = DECIDER["chat"]
    key = key_for(b)
    if not key and b.get("key_env"):
        MODEL.update(ok=False, error=f"no key: set {b['key_env']} in .env", at=time.time())
        raise RuntimeError(f"no key for the chat model: set {b['key_env']} in .env")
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
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    req = urllib.request.Request(b["url"], data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            choice = json.load(r)["choices"][0]
    except urllib.error.HTTPError as e:
        MODEL.update(ok=False, error=f"chat model answered {e.code}", at=time.time())
        raise RuntimeError(f"the chat model answered {e.code}")
    except Exception:
        MODEL.update(ok=False, error="chat model could not be reached", at=time.time())
        raise RuntimeError("the chat model could not be reached")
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


def ask(state, questions):
    """The typed endpoint first when it has a key, the chat endpoint when it cannot answer. After a failure the typed
    endpoint rests a minute, so a dead link does not add its timeout to every phrase."""
    use = DECIDER.get("use", "auto")
    typed_ready = bool(key_for(DECIDER.get("decisions", {})))
    if use == "decisions" or (use == "auto" and typed_ready and time.time() >= MODEL["rest_until"]):
        try:
            answers = typed_decide(state, questions)
            MODEL.update(via="decisions", rest_until=0, name=DECIDER["decisions"]["model"])
            return answers
        except RuntimeError:
            if use == "decisions":
                raise
            MODEL["rest_until"] = time.time() + REST_S
            log("chat model in use", why=MODEL.get("error"))
    answers = chat_decide(state, questions)
    MODEL.update(via="chat", name=DECIDER["chat"]["model"])
    return answers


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
    if COVER["slide"] != cur - 1 or len(COVER["covered"]) != len(cues):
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
    answers = ask(state, questions)
    if side is not None:
        try:
            answers.update(side.result(timeout=8))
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
            COVER["covered"][i] = True        # once said, it stays said for this visit of the slide
    COVER["done"] = bool(cues) and all(COVER["covered"])
    out["covered"], out["done"] = list(COVER["covered"]), COVER["done"]
    out["done_now"] = COVER["done"] and not COVER["done_on_arrival"]   # finished during this visit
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
    """Words to expect on the slide on screen, so speech to text spells names and terms right."""
    cues, script = slide_texts(PRESENTER.get("cur", 0))
    vocab = CONFIG.get("vocabulary", "").strip()
    return ((vocab + ". " if vocab else "") + " ".join(cues) + " " + " ".join(script))[:600]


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
        VOICE["error"] = "Voice check is off: no voice model. Run python fetch_voice_model.py, then restart."
    else:
        try:
            import sherpa_onnx
            speaker = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(SPEAKER_MODEL), num_threads=2))
            VOICE["ready"] = True
        except Exception as e:
            VOICE["error"] = f"The voice model did not load ({str(e)[:80]})"

    def voice_of(audio):
        st = speaker.create_stream()
        st.accept_waveform(RATE, audio)
        st.input_finished()
        e = np.array(speaker.compute(st))
        return e / np.linalg.norm(e)

    blocks = queue.Queue()

    def open_stream(device):
        device = default_input() if device is None else device
        st = sd.InputStream(device=device, samplerate=RATE, channels=1, dtype="float32", blocksize=RATE // 10,
                            callback=lambda data, *_: blocks.put(data[:, 0].copy()))
        st.start()
        MIC.update(device=sd.query_devices(device)["name"], ready=True, error=None)
        return st

    # No microphone yet (unplugged, or blocked in the system's privacy settings): say so and try again every 5 s.
    stream = None
    while stream is None:
        try:
            stream = open_stream(None)
        except Exception as e:
            MIC["error"] = f"no microphone could be opened ({str(e)[:80]}); trying again"
            time.sleep(5)
            try:
                sd._terminate()          # look for microphones again: one may have been plugged in since
                sd._initialize()
            except Exception:
                pass
    print(f"listening on {MIC['device']}, speech to text on the {device}", flush=True)
    # The room's noise floor, learned in the first second and then slowly followed.
    floor, phrase, quiet = 0.01, [], 0
    while True:
        if MIC_PICK["changed"].is_set():
            MIC_PICK["changed"].clear()
            stream.close()
            try:
                stream = open_stream(MIC_PICK["device"])
            except Exception as e:
                stream = open_stream(None)
                MIC["error"] = f"could not open that microphone ({str(e)[:80]}), back to the default"
            floor, phrase, quiet = 0.01, [], 0
        try:
            b = blocks.get(timeout=0.5)
        except queue.Empty:
            continue
        level = float(np.sqrt(np.mean(b ** 2)))
        MIC["level_db"] = round(20 * np.log10(level + 1e-9), 1)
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
            # Whose voice? While learning, every phrase counts; afterwards, compare with the voiceprint.
            emb, sim, me = None, None, True
            if speaker is not None:
                emb = voice_of(audio)
                if VOICE["enrolling"]:
                    enrol_embs.append(emb)
                    VOICE["got_s"] = round(VOICE["got_s"] + len(audio) / RATE, 1)
                    if VOICE["got_s"] >= VOICE["need_s"]:
                        finish_enrolment() if VOICE["enrolling"] == "me" else finish_room()
                    continue
                if voice_print is not None:
                    sim, room, me = is_me(emb)
                    VOICE.update(last_sim=sim, last_room=room, last_me=me)
            t = time.perf_counter()
            segments, _ = model.transcribe(audio, language=speech.get("language", "en"), beam_size=1, vad_filter=False,
                                           initial_prompt=slide_words(), condition_on_previous_text=False)
            text = " ".join(s.text.strip() for s in segments).strip()
            if text:
                ms = round((time.perf_counter() - t) * 1000)
                MIC.update(heard=text, heard_at=time.time(), asr_ms=ms)
                ignore = VOICE["only_me"] and voice_print is not None and not me
                log("heard", text=text, asr_ms=ms, seconds=round(len(audio) / RATE, 1), voice=sim,
                    room=VOICE["last_room"] if sim is not None else None, me=me, ignored=ignore)
                broadcast({"type": "heard", "text": text, "ms": ms, "me": me, "sim": sim, "ignore": ignore})


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def log_message(self, *a):
        pass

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
             "now": now,
             "deck_age": round(now - PRESENTER["deck_seen"], 1) if PRESENTER["deck_seen"] else None,
             "mic": {**MIC, "heard_age": round(now - MIC["heard_at"], 1) if MIC["heard_at"] else None},
             "decider": DECIDER.get("use", "auto"),
             "model": {**{k: v for k, v in MODEL.items() if k != "rest_until"}, "spent_usd": round(spent_usd, 5),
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
            return self.send_json({"error": "This link needs the key from the laptop."}, 403)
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
        # file system will read it, so an encoded "../" cannot reach the rest of the folder.
        if urllib.parse.unquote(page) in STATIC:
            return super().do_GET()
        if page.startswith("/media/"):
            real = Path(self.translate_path(self.path)).resolve()
            if MEDIA in real.parents and real.is_file():
                return super().do_GET()
        return self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.allowed():
            return self.send_json({"error": "This link needs the key from the laptop."}, 403)
        if not self.same_origin():
            return self.send_json({"error": "Only the slides and the remote may send commands."}, 403)
        page = self.path.partition("?")[0]
        if page == "/api/deck":
            b = self.body()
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
                PRESENTER.update({k: b[k] for k in ("id", "changedAt", "cur", "total", "label", "titles", "voice") if k in b})
            PRESENTER["deck_seen"] = time.time()
            return self.send_json({"settings": SETTINGS})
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
                VOICE.update(enrolling="me", need_s=30, got_s=0.0)
                log("voice learning started")
            elif cmd == "stoplearning":
                enrol_embs.clear()
                VOICE.update(enrolling=None, got_s=0.0)
                log("learning stopped")
            elif cmd == "enrollroom":
                enrol_embs.clear()
                VOICE.update(enrolling="room", need_s=15, got_s=0.0)
                log("room learning started")
            elif cmd == "onlyme":
                VOICE["only_me"] = bool(b.get("on", not VOICE["only_me"])) and voice_print is not None
                save_voice()
            elif cmd == "voicebar":
                VOICE["threshold"] = min(0.95, max(0.2, float(b.get("value", VOICE["threshold"]))))
                save_voice()
            elif cmd == "mic":
                MIC_PICK["device"] = b.get("i") if isinstance(b.get("i"), int) else None
                MIC_PICK["changed"].set()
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
            i, lines = int(b["i"]), [str(x)[:2000] for x in b.get("lines", [])][:30]
            if not 0 <= i < 200:
                return self.send_json({"error": "no such slide"}, 400)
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
            try:
                return self.send_json(decide(self.body()))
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
    raise RuntimeError("no microphone found")


def mic_list():
    """The microphones on offer, once each, from the same audio system as the default one."""
    import sounddevice as sd
    try:
        host = sd.query_devices(default_input())["hostapi"]
    except Exception:
        return {"mics": [], "picked": MIC_PICK["device"]}
    seen, out = set(), []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and d["hostapi"] == host and d["name"] not in seen:
            seen.add(d["name"])
            out.append({"i": i, "name": d["name"]})
    return {"mics": out, "picked": MIC_PICK["device"]}


def play_cue(forward):
    """A short tone on this computer's sound output: up for forward, down for back. Tone only, no words, so a headset
    microphone never hears a slide name and acts on it."""
    import sounddevice as sd
    sr, dur = 44100, 0.22
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    f0, f1 = (660, 880) if forward else (880, 660)
    wave_ = 0.15 * np.sin(2 * np.pi * (f0 * t + (f1 - f0) * t * t / (2 * dur))) * np.minimum(1, (dur - t) * 20) * np.minimum(1, t * 50)
    sd.play(wave_.astype(np.float32), sr)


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


def main():
    global HTTPS_URL
    HTTPS_URL = tailscale_https()
    if "--no-mic" not in sys.argv:
        threading.Thread(target=listen, daemon=True).start()
    else:
        MIC["error"] = "started with --no-mic: arrow keys and the remote only"
        VOICE["error"] = "The microphone is off (--no-mic)."
    use = DECIDER.get("use", "auto")
    ready = [n for n in ("decisions", "chat") if key_for(DECIDER.get(n, {})) or (n == "chat" and not DECIDER["chat"].get("key_env"))]
    print(f"slides: http://127.0.0.1:{PORT}", flush=True)
    print(f"remote on this computer: http://127.0.0.1:{PORT}/remote.html", flush=True)
    print(f"remote on a phone: {phone_url()}", flush=True)
    print(f"decision model: {use}; with a key: {', '.join(ready) or 'none, so the voice cannot move the slides yet (see README)'}",
          flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
