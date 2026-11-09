"""Download the optional voice model, for "Only my voice".

    python fetch_voice_model.py

The model tells voices apart. It is WeSpeaker's ResNet34 trained on VoxCeleb (about 26 MB), converted to ONNX by the
sherpa-onnx project. It is not part of this repository: it is downloaded from sherpa-onnx's release page and follows
its own license (the WeSpeaker VoxCeleb models are shared under CC BY 4.0). The download is checked against the
checksum of the file this project was tested with. Restart server.py after the download.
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
        print(f"Already there: {DEST}")
        return
    DEST.parent.mkdir(exist_ok=True)
    part = DEST.with_suffix(".part")
    print(f"Downloading the voice model from\n  {URL}")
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
        sys.exit("The downloaded file is not the one this project was tested with, so it was not kept.\n"
                 "If the model was updated on purpose upstream, run: python fetch_voice_model.py --accept-new")
    part.replace(DEST)
    print(f"Saved to {DEST}. Restart server.py, then open the remote's settings and tap Learn my voice.")


if __name__ == "__main__":
    main()
