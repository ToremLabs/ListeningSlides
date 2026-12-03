"""Make a Listening Slides deck from your own slides: a PDF, and if you have it, the PowerPoint file (.pptx).

    python import_deck.py my-talk.pdf                    pictures and text from the PDF
    python import_deck.py my-talk.pdf my-talk.pptx       the same, plus your speaker notes from the .pptx
    python import_deck.py my-talk.pptx                   Windows with PowerPoint: PowerPoint makes the PDF
    python server.py --deck decks/my-talk                then open http://127.0.0.1:8090

Every slide tool can save a PDF and a .pptx:
    PowerPoint       File > Save a Copy > PDF, or use the .pptx itself
    Google Slides    File > Download > PDF document, and File > Download > Microsoft PowerPoint
    Keynote          File > Export To > PDF, and File > Export To > PowerPoint
    Canva            Share > Download > PDF Standard, and Share > Download > PowerPoint

The deck shows each slide as a picture, so animations and videos do not play. To present in PowerPoint itself, with
the animations, see "Present in PowerPoint" in the README.

The script writes the folder decks/<name>/: the pictures in media/, slides.html, points.json and script.json.
  - The topic of each slide, which the language model reads to choose a slide, goes in slides.html (data-topic).
  - The points of each slide go in points.json. If your speaker notes have a list (lines that start with "-", "*",
    a bullet or a number), the list becomes the points. If not, the language model in config.json writes 2 to 4 points
    from the slide and the notes. Read them, and change them in your own words.
  - The rest of your speaker notes becomes the script in script.json. The remote shows it.
If points.json is already in the folder, the script keeps it, so your changes are safe. Delete it to get new points.
Your slide text goes to the language model once, to write the topics and the points. Use --offline to send nothing:
the topics then come from the slide text, and the points only from the lists in your notes.

Made by Adel Alouani. MIT license.
"""
import html
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
WIDTH = 1920                       # the picture width; a projector usually shows 1920 x 1080
LIST_LINE = re.compile(r"^\s*(?:[-*•・●▪]|\d+[.)])\s+(.+)$")
CONVERSATION = re.compile(r"\b(questions?|q\s*&\s*a|thank you|thanks|discussion)\b|質問|ありがとう", re.I)


def stop(message):
    sys.exit("import_deck: " + message)


def load_env():
    """The same keys as the server: the environment, or the .env file next to this script."""
    f = HERE / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() and not name.strip().startswith("#"):
                os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


# ---- Read the slides -------------------------------------------------------------------------------------------------

def pptx_slides(path):
    """Each slide of a .pptx: its number in the file, hidden or not, its text and its speaker notes."""
    try:
        from pptx import Presentation
    except ImportError:
        stop("this needs python-pptx. Run: pip install python-pptx")

    def texts(shapes):
        for sh in shapes:
            if sh.shape_type == 6:                            # a group: read the shapes inside it
                yield from texts(sh.shapes)
            elif getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip():
                yield sh.text_frame.text
            elif getattr(sh, "has_table", False):
                for row in sh.table.rows:
                    yield " | ".join(c.text for c in row.cells if c.text.strip())

    try:
        deck = Presentation(str(path))
    except Exception as e:
        stop(f"{path.name} is not a .pptx file that this script can read ({str(e)[:100]}).")
    out = []
    for i, s in enumerate(deck.slides, 1):
        title = s.shapes.title.text_frame.text if s.shapes.title is not None and s.shapes.title.has_text_frame else ""
        body = [t for t in texts(s.shapes) if clean(t) and clean(t) != clean(title)]
        notes = s.notes_slide.notes_text_frame.text if s.has_notes_slide and s.notes_slide.notes_text_frame else ""
        out.append({"index": i, "hidden": s._element.get("show") == "0", "title": clean(title),
                    "text": "\n".join(body), "notes": notes.replace("\r", "\n").replace("\x0b", "\n")})
    return out


def pdf_with_powerpoint(pptx, folder):
    """Windows with PowerPoint: PowerPoint saves the .pptx as a PDF. It leaves out the hidden slides."""
    if os.name != "nt":
        return None
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None
    pythoncom.CoInitialize()
    try:
        app = win32com.client.DispatchEx("PowerPoint.Application")
    except Exception:
        return None
    pdf = Path(folder) / (pptx.stem + ".pdf")
    pres = None
    try:
        pres = app.Presentations.Open(str(pptx.resolve()), True, False, False)   # read-only, no window
        pres.SaveAs(str(pdf), 32)                                                # 32 = PDF
        return pdf
    except Exception as e:
        print(f"PowerPoint could not save a PDF ({str(e)[:120]}).")
        return None
    finally:
        if pres is not None:
            pres.Close()
        if app.Presentations.Count == 0:
            app.Quit()


def read_pdf(path, media):
    """The text of each page, and each page as a picture in media/. The pictures are JPEG files 1920 pixels wide."""
    try:
        import pymupdf
    except ImportError:
        stop("this needs PyMuPDF. Run: pip install pymupdf")
    try:
        doc = pymupdf.open(str(path))
    except Exception as e:
        stop(f"{path.name} is not a PDF that this script can read ({str(e)[:100]}). Save the PDF again.")
    if doc.page_count == 0:
        stop(f"{path.name} has no pages.")
    for old in media.glob("slide-*.jpg"):
        old.unlink()
    pages = []
    for i, page in enumerate(doc, 1):
        zoom = WIDTH / page.rect.width
        page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).save(str(media / f"slide-{i:03d}.jpg"), jpg_quality=90)
        # No added spaces: Canva writes spaced-out titles letter by letter, and the default made "A L i v i n g".
        text = page.get_text("text", flags=pymupdf.TEXT_INHIBIT_SPACES)
        lines = [clean(x) for x in text.splitlines() if clean(x)]
        pages.append({"title": (lines[0] if lines else "")[:90], "text": "\n".join(lines[1:])})
    return pages


def match(pages, slides):
    """Pair the PDF pages with the .pptx slides. A PDF from PowerPoint leaves out the hidden slides."""
    if len(slides) == len(pages):
        return slides
    shown = [s for s in slides if not s["hidden"]]
    if len(shown) == len(pages):
        return shown
    stop(f"the PDF has {len(pages)} pages, but the .pptx has {len(slides)} slides ({len(shown)} not hidden). "
         "Save the PDF again from the same file, and do not use the option to put more than one slide on a page.")


# ---- Topics and points -----------------------------------------------------------------------------------------------

def split_notes(notes):
    """The list lines of the speaker notes are the points; the other lines are the script."""
    points, script = [], []
    for line in (notes or "").splitlines():
        m = LIST_LINE.match(line)
        if m and clean(m.group(1)):
            points.append(clean(m.group(1)))
        elif clean(line):
            script.append(clean(line))
    return points[:6], script


def ask_model(slides):
    """One call to the chat model in config.json: a topic for each slide, and points for the slides without a list."""
    load_env()
    chat = CONFIG["decider"]["chat"]
    key = os.environ.get(chat.get("key_env") or "", "").strip()
    if chat.get("key_env") and not key:
        print(f"No key for the language model ({chat['key_env']} in .env), so the topics come from the slide text.")
        return None
    parts = []
    for i, s in enumerate(slides, 1):
        parts.append(f"Slide {i}\nTitle: {s['title']}\nText: {s['text'][:900]}\nSpeaker notes: {s['notes'][:1500]}"
                     + ("\nPoints: (the speaker wrote them, do not write new ones)" if s["points"] else ""))
    prompt = (
        "These are the slides of a talk. A program follows the talk by voice: it reads one topic for each slide to "
        "choose the slide that fits what the speaker says, and it marks a slide as done when the speaker has said all "
        "its points.\n\nFor each slide, write:\n"
        "- topic: one sentence that says what the slide is about, specific enough to tell it apart from the other "
        "slides.\n"
        "- points: 2 to 4 short points that the speaker will say on this slide, as the speaker would say them, at most "
        "10 words each. Use the speaker notes when there are notes. The last point is the closing line: one short "
        "sentence that the speaker says last, just before the next slide. Write an empty list if the slide says the speaker wrote the "
        "points.\n"
        "- conversation: true only for a slide where the speaker talks with the room, such as questions or a "
        "discussion, and false for the others.\n"
        "Write the topic and the points in the language of the slide.\n"
        'Answer with JSON only: {"slides": [{"topic": "...", "points": ["..."], "conversation": false}, ...]}, '
        f"with exactly {len(slides)} items, in order.\n\n" + "\n\n".join(parts))
    body = {"model": chat["model"], "messages": [{"role": "user", "content": prompt}], **chat.get("extra", {})}
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    try:
        req = urllib.request.Request(chat["url"], data=json.dumps(body).encode(), headers=headers)
        answer = json.load(urllib.request.urlopen(req, timeout=180))["choices"][0]["message"]["content"]
        data = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])["slides"]
    except Exception as e:
        print(f"The language model did not answer ({str(e)[:120]}), so the topics come from the slide text.")
        return None
    if len(data) != len(slides):
        print(f"The language model answered for {len(data)} slides, not {len(slides)}, so the topics come from the slide text.")
        return None
    return data


# ---- Write the deck --------------------------------------------------------------------------------------------------

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
/* A deck that import_deck.py made from {source}. Each slide is a picture; data-topic says what the slide is about,
   and the language model reads it. You can change the topics here, and the points in points.json. */
html, body {{ margin: 0; height: 100%; background: #000; overflow: hidden; font-family: system-ui, "Segoe UI", sans-serif; }}
#stage {{ position: absolute; left: 50%; top: 50%; width: 1600px; height: 900px; transform-origin: center; overflow: hidden; }}
.slide {{ position: absolute; inset: 0; display: none; }}
.slide.on {{ display: block; }}
.slide img {{ width: 100%; height: 100%; object-fit: contain; display: block; }}
.slide h2 {{ display: none; }}
#num {{ display: none; }}
/* The status line: hidden in front of the room. H shows it. The remote shows the same and more. */
.foot {{ position: fixed; left: 0; right: 0; bottom: 0; display: none; gap: 16px; align-items: center; padding: 8px 16px;
  background: rgba(0, 0, 0, .75); color: #ddd; font-size: 15px; }}
body.status .foot, body.start .foot {{ display: flex; }}
.dot {{ width: 10px; height: 10px; border-radius: 50%; border: 1px solid #999; flex: none; }}
.dot.on {{ background: #8fd0a6; border-color: #8fd0a6; }}
#said {{ flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.hud {{ display: none; }}
</style>
</head>
<body class="start">
<div id="stage">
{sections}
  <span id="num"></span>
  <div class="hud" id="hud"><span id="hudHeard"></span><span id="hudDecision"></span></div>
</div>
<footer class="foot">
  <span class="dot" id="dot" title="Microphone"></span>
  <span id="said">Press F for full screen, V to listen, N for the remote, and H to show or hide this line.</span>
  <span id="decided"></span>
</footer>
<script src="/deck.js"></script>
<script>
// The status line shows at the start and hides at the first key press. H shows it again.
addEventListener("keydown", e => {{
  document.body.classList.remove("start");
  if (e.key === "h" || e.key === "H") document.body.classList.toggle("status");
}});
</script>
</body>
</html>
"""


def write_page(folder, slides, source):
    sections = []
    for i, s in enumerate(slides, 1):
        auto = ' data-auto="no"' if s["conversation"] else ""
        sections.append(f'  <section class="slide{" on" if i == 1 else ""}"{auto} data-topic="{html.escape(s["topic"])}">'
                        f'<img src="/media/slide-{i:03d}.jpg" alt="{html.escape(s["title"] or f"Slide {i}")}">'
                        f'<h2>{html.escape(s["title"] or f"Slide {i}")}</h2></section>')
    (folder / "slides.html").write_text(PAGE.format(title=html.escape(folder.name), source=html.escape(source),
                                                    sections="\n".join(sections)), encoding="utf-8")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    offline = "--offline" in sys.argv
    out = Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv[:-1] else None
    if "--out" in sys.argv[:-1]:
        args.remove(sys.argv[sys.argv.index("--out") + 1])
    files = [Path(a) for a in args]
    pdf = next((f for f in files if f.suffix.lower() == ".pdf"), None)
    pptx = next((f for f in files if f.suffix.lower() == ".pptx"), None)
    if not files or (pdf is None and pptx is None):
        stop("give a PDF, a .pptx, or both. Example: python import_deck.py my-talk.pdf my-talk.pptx")
    for f in (pdf, pptx):
        if f is not None and not f.is_file():
            stop(f"the file {f} does not exist.")
    name = re.sub(r"[^\w-]+", "-", (pptx or pdf).stem, flags=re.UNICODE).strip("-").lower() or "deck"
    folder = (out or HERE / "decks" / name).resolve()
    media = folder / "media"
    media.mkdir(parents=True, exist_ok=True)

    tmp = None
    if pdf is None:
        same = pptx.with_suffix(".pdf")
        if same.is_file():
            pdf = same
        else:
            tmp = tempfile.mkdtemp()
            pdf = pdf_with_powerpoint(pptx, tmp)
            if pdf is None:
                stop(f"to make the pictures, this needs a PDF of the slides. Save {pptx.name} as a PDF too, and run: "
                     f"python import_deck.py {pptx.with_suffix('.pdf').name} {pptx.name}")
            print("PowerPoint saved the slides as a PDF.")
    try:
        pages = read_pdf(pdf, media)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    if pptx is not None:
        slides = match(pages, pptx_slides(pptx))
        for s, p in zip(slides, pages):
            # Some decks have no title placeholder, only text boxes: the title is then the first line of the page.
            s["title"] = s["title"] or p["title"] or clean(s["text"].split("\n")[0])[:90]
    else:
        slides = [{"index": i, "hidden": False, "title": p["title"], "text": p["text"], "notes": ""}
                  for i, p in enumerate(pages, 1)]
    for s in slides:
        s["points"], s["script"] = split_notes(s["notes"])

    answers = None if offline else ask_model(slides)
    for i, s in enumerate(slides):
        a = answers[i] if answers else {}
        body = clean(s["text"])
        body = body[len(s["title"]):].strip() if s["title"] and body.startswith(s["title"]) else body
        fallback = clean(f"{s['title']}. {body}" if s["title"] else body)[:240] or f"Slide {i + 1}"
        s["topic"] = clean(a.get("topic")) or fallback
        if not s["points"]:
            s["points"] = [clean(p) for p in a.get("points") or [] if clean(p)][:4]
        s["conversation"] = bool(a.get("conversation")) if answers else bool(CONVERSATION.search(s["title"]))

    write_page(folder, slides, (pptx or pdf).name)
    points_file = folder / "points.json"
    kept = points_file.exists()
    points = [s["points"] for s in slides]
    if kept:
        points = json.loads(points_file.read_text(encoding="utf-8"))
        if len(points) != len(slides):
            print(f"Note: points.json has points for {len(points)} slides, and the deck now has {len(slides)} slides.")
    else:
        points_file.write_text(json.dumps(points, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "script.json").write_text(json.dumps([[" ".join(s["script"])] if s["script"] else [] for s in slides],
                                                   ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "deck.json").write_text(json.dumps({
        "made_from": {"pdf": None if tmp else str(pdf.resolve()),
                      "pptx": str(pptx.resolve()) if pptx else None},
        "pptx_slides": [s["index"] for s in slides] if pptx else None}, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\nThe deck has {len(slides)} slides, in {folder}")
    for i, s in enumerate(slides, 1):
        flag = "  (a conversation slide: it moves only on a clear wish)" if s["conversation"] else ""
        print(f"  {i:2}. {s['title'][:60] or '(no title)'}{flag}")
        for p in (points[i - 1] if i - 1 < len(points) else []):
            print(f"        - {p}")
    print(("\nYour points.json was kept. " if kept else "\n") + "Read the points, and change them in your own words. "
          "The last point of each slide is its closing line.")
    try:
        where = os.path.relpath(folder, Path.cwd())
    except ValueError:                                    # another drive
        where = str(folder)
    where = str(folder) if where.startswith("..") else where
    print(f'Then start: python server.py --deck "{where}"')


if __name__ == "__main__":
    main()
