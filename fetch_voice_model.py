"""Download the optional voice model for "Only my voice".

    python fetch_voice_model.py

The voice model identifies different voices. It is WeSpeaker ResNet34, trained on VoxCeleb (approximately 26 MB) and
converted to ONNX by the sherpa-onnx project. This repository does not contain it. This script downloads it from the
release page of sherpa-onnx, and the model keeps its own license (CC BY 4.0). The script compares the download with
the checksum of the file that we tested. After the download, restart server.py.
"""
import hashlib
import sys
import urllib.request
from pathlib import Path

URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
       "wespeaker_en_voxceleb_resnet34_LM.onnx")
SHA256 = "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012"
DEST = Path(__file__).resolve().parent / "models" / "speaker.onnx"


def main():
    if DEST.exists():
        print(f"The voice model is already here: {DEST}")
        return
    DEST.parent.mkdir(exist_ok=True)
    part = DEST.with_suffix(".part")
    print(f"The script downloads the voice model from\n  {URL}")
    digest = hashlib.sha256()
    with urllib.request.urlopen(URL, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            digest.update(chunk)
            got += len(chunk)
            if total:
                sys.stdout.write(f"\r  {got / 1e6:.1f} of {total / 1e6:.1f} MB")
                sys.stdout.flush()
    print()
    if digest.hexdigest() != SHA256 and "--accept-new" not in sys.argv:
        part.unlink()
        sys.exit("This file is not the file that we tested, so the script deleted it.\n"
                 "If sherpa-onnx changed the model on purpose, run: python fetch_voice_model.py --accept-new")
    part.replace(DEST)
    print(f"The voice model is in {DEST}. Restart server.py. Then open the settings of the remote, "
          "and tap Learn my voice.")


if __name__ == "__main__":
    main()
