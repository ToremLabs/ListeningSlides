"""A dry run of your talk, without talking: your script goes to the deck sentence by sentence, slide by slide.

    python server.py --no-mic        in one window
    python dry_run.py                in another (or: python dry_run.py 2 3 for slides 2 and 3 only)

For each slide with a script, it shows which points ticked and after which sentence the slide would have moved on
by itself. A slide that moves on before its last sentence needs a clearer last point; a slide that never moves on
has a point the script does not say. Each sentence is one call to the decision model, so a run costs a little.
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv[:-1] else int(CONFIG.get("port", 8090))
URL = f"http://127.0.0.1:{PORT}"

deck = (HERE / "slides.html").read_text(encoding="utf-8")
deck = re.sub(r"/\*.*?\*/|<!--.*?-->", "", deck, flags=re.S)       # comments may mention <section> too
sections = re.findall(r'<section\s+class="slide[^"]*"([^>]*data-topic="[^"]*"[^>]*)>', deck)
topics = [re.search(r'data-topic="([^"]*)"', s).group(1) for s in sections]
talking = ['data-auto="no"' not in s for s in sections]
slides = {"stay": "Keep the current slide."}
slides.update({f"s{i + 1}": t for i, t in enumerate(topics)})
script = json.loads((HERE / "script.json").read_text(encoding="utf-8"))
points = json.loads((HERE / "points.json").read_text(encoding="utf-8"))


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
        transcript, moved_at, d, jumps = "", None, None, []
        for k, s in enumerate(sentences):
            transcript = (transcript + " " + s).strip()
            d = post("/api/decide", {"current": n, "said": s, "before": "", "transcript": transcript,
                                     "auto": talking[i], "slides": slides})
            if d["choice"] != "stay" and int(d["choice"][1:]) != n and d["p"] >= 0.85:
                jumps.append(f"slide {d['choice'][1:]} at {round(d['p'] * 100)}%")
            if d.get("done_now") and moved_at is None:
                moved_at = k + 1
        ticks = "".join("x" if c else "o" for c in d["covered"])
        if talking[i]:
            checked += 1
            ok = moved_at == len(sentences)
            good += ok
            verdict = (f"moves on after sentence {moved_at} of {len(sentences)}"
                       + ("" if ok else "  <-- early" if moved_at else "  <-- never"))
        else:
            verdict = "conversation slide: it waits for you or the room"
        print(f"{n:02d} {ticks:<6} {verdict}{'  sure jumps: ' + ', '.join(jumps) if jumps else ''}")
        for p, t in zip(points[i] if i < len(points) else [], d["covered"]):
            if not t:
                print(f"     not ticked: {p}")
    if checked:
        print(f"{good} of {checked} talk slides move on exactly at their last sentence")
    post("/api/cmd", {"cmd": "resetcover"})


if __name__ == "__main__":
    main()
