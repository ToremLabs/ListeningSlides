"""Test your talk without your voice. This script sends script.json to the server, one sentence at a time.

    python server.py --no-mic        in one window
    python dry_run.py                in a second window (python dry_run.py 2 3 tests only slides 2 and 3)
    python dry_run.py --deck decks/my-talk    the same for a deck that import_deck.py made

For each slide with a script, it shows the points that got a tick. It also shows the sentence where the deck goes to
the next slide. If the deck goes to the next slide before the last sentence, write a clearer last point. If the deck
never goes to the next slide, your script does not say one of the points. Each sentence is one call to the language
model, so each run costs a small amount of money.
"""
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv[:-1] else int(CONFIG.get("port", 8090))
URL = f"http://127.0.0.1:{PORT}"
DECK = Path(sys.argv[sys.argv.index("--deck") + 1]).resolve() if "--deck" in sys.argv[:-1] else HERE

deck = (DECK / "slides.html").read_text(encoding="utf-8")
deck = re.sub(r"/\*.*?\*/|<!--.*?-->", "", deck, flags=re.S)       # comments may mention <section> too
sections = re.findall(r'<section\s+class="slide[^"]*"([^>]*data-topic="[^"]*"[^>]*)>', deck)
topics = [re.search(r'data-topic="([^"]*)"', s).group(1) for s in sections]
talking = ['data-auto="no"' not in s for s in sections]
slides = {"stay": "Keep the current slide."}
slides.update({f"s{i + 1}": t for i, t in enumerate(topics)})
script = json.loads((DECK / "script.json").read_text(encoding="utf-8"))
points = json.loads((DECK / "points.json").read_text(encoding="utf-8"))


def post(path, body):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def main():
    only = {int(x) for x in sys.argv[1:] if x.isdigit() and x != str(PORT)}
    good = checked = 0
    for i, paras in enumerate(script):
        n = i + 1
        if (only and n not in only) or n > len(topics) or not paras:
            continue
        post("/api/cmd", {"cmd": "resetcover"})
        sentences = [s.strip() for p in paras for s in re.split(r"(?<=[.!?…])\s+", p) if s.strip()]
        transcript, moved_at, d, jumps, late = "", None, None, [], 0
        for k, s in enumerate(sentences):
            transcript = (transcript + " " + s).strip()
            try:
                d = post("/api/decide", {"current": n, "said": s, "before": "", "transcript": transcript,
                                         "auto": talking[i], "slides": slides})
            except urllib.error.HTTPError as e:
                if e.code != 503:
                    raise
                late += 1      # no answer in time: in a talk, the deck does nothing for this sentence
                continue
            if d["choice"] != "stay" and int(d["choice"][1:]) != n and d["p"] >= 0.85:
                jumps.append(f"slide {d['choice'][1:]} at {round(d['p'] * 100)}%")
            if d.get("done_now") and moved_at is None:
                moved_at = k + 1
        if d is None:
            print(f"{n:02d} no answer in time for any sentence")
            continue
        ticks ="".join("x" if c else "o" for c in d["covered"])
        if talking[i]:
            checked += 1
            ok = moved_at == len(sentences)
            good += ok
            verdict = (f"next slide after sentence {moved_at} of {len(sentences)}"
                       + ("" if ok else "  <-- too early" if moved_at else "  <-- never"))
        else:
            verdict = "conversation slide: the deck waits for you"
        print(f"{n:02d} {ticks:<6} {verdict}{'  sure jumps: ' + ', '.join(jumps) if jumps else ''}"
              f"{f'  late answers: {late}' if late else ''}")
        for p, t in zip(points[i] if i < len(points) else [], d["covered"]):
            if not t:
                print(f"     no tick: {p}")
    if checked:
        print(f"{good} of {checked} talk slides go to the next slide at their last sentence")
    post("/api/cmd", {"cmd": "resetcover"})


if __name__ == "__main__":
    main()
