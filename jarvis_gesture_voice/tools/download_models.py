#!/usr/bin/env python3
"""Download the model files into jarvis_gesture_voice/models/.

    python -m jarvis_gesture_voice.tools.download_models

Nothing here is bundled with the source: the MediaPipe task bundles and the
Vosk acoustic model together come to about 55 MB.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"

MEDIAPIPE_BASE = "https://storage.googleapis.com/mediapipe-models"

TASK_MODELS = {
    "gesture_recognizer.task": (
        f"{MEDIAPIPE_BASE}/gesture_recognizer/gesture_recognizer/float16/latest/"
        "gesture_recognizer.task",
        "hand landmarks + canned gesture labels (required)",
    ),
    "hand_landmarker.task": (
        f"{MEDIAPIPE_BASE}/hand_landmarker/hand_landmarker/float16/latest/"
        "hand_landmarker.task",
        "landmarks only (optional, kept for experimentation)",
    ),
    "face_landmarker.task": (
        f"{MEDIAPIPE_BASE}/face_landmarker/face_landmarker/float16/latest/"
        "face_landmarker.task",
        "head pose for nod/shake/tilt (optional)",
    ),
}

VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
VOSK_MODEL_DIR = "vosk-model-small-en-us-0.15"


def _progress(done: int, total: int, label: str) -> None:
    if total <= 0:
        sys.stdout.write(f"\r  {label}: {done / 1e6:.1f} MB")
    else:
        pct = done * 100 // total
        bars = "=" * (pct // 3)
        sys.stdout.write(f"\r  {label}: [{bars:<33}] {pct:3d}%  {done / 1e6:5.1f} MB")
    sys.stdout.flush()


def download(url: str, destination: Path, label: str) -> bool:
    # Download beside the target and rename on success, so an interrupted run
    # never leaves a half-written file that looks complete.
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            total = int(response.headers.get("Content-Length", 0))
            done = 0
            with temporary.open("wb") as handle:
                while chunk := response.read(256 * 1024):
                    handle.write(chunk)
                    done += len(chunk)
                    _progress(done, total, label)
        print()
        temporary.replace(destination)
        return True
    except Exception as exc:
        print(f"\n  FAILED: {exc}")
        temporary.unlink(missing_ok=True)
        return False


def fetch_task_models(force: bool) -> bool:
    ok = True
    for filename, (url, description) in TASK_MODELS.items():
        target = MODELS_DIR / filename
        if target.exists() and not force:
            print(f"  {filename} already present ({target.stat().st_size / 1e6:.1f} MB)")
            continue
        print(f"{filename} - {description}")
        ok &= download(url, target, filename)
    return ok


def fetch_vosk(force: bool) -> bool:
    target_dir = MODELS_DIR / VOSK_MODEL_DIR
    if target_dir.exists() and not force:
        print(f"  {VOSK_MODEL_DIR} already present")
        return True
    if force and target_dir.exists():
        shutil.rmtree(target_dir)

    archive = MODELS_DIR / "vosk-model.zip"
    print(f"{VOSK_MODEL_DIR} - offline speech recognition (~41 MB)")
    if not download(VOSK_MODEL_URL, archive, "vosk model"):
        return False

    print("  extracting...")
    try:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(MODELS_DIR)
    except zipfile.BadZipFile as exc:
        print(f"  FAILED to extract: {exc}")
        return False
    finally:
        archive.unlink(missing_ok=True)

    if not target_dir.exists():
        print(f"  WARNING: expected {target_dir} after extraction")
        return False
    print(f"  extracted to {target_dir}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Download Jarvis model files")
    parser.add_argument("--force", action="store_true", help="re-download existing files")
    parser.add_argument("--skip-vosk", action="store_true", help="skip the speech model")
    parser.add_argument("--skip-vision", action="store_true", help="skip the MediaPipe models")
    args = parser.parse_args()

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Downloading into {MODELS_DIR}\n")

    ok = True
    if not args.skip_vision:
        ok &= fetch_task_models(args.force)
        print()
    if not args.skip_vosk:
        ok &= fetch_vosk(args.force)

    print("\nDone." if ok else "\nSome downloads failed; re-run to retry.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
