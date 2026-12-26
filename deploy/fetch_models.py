"""Download the models the scans use and check each against its known fingerprint.

    python deploy/fetch_models.py <folder>

Sources and licences are in README.md ("Local face analysis"). A file that does not match is deleted and the run fails,
so a changed or damaged download never reaches the service.
"""

from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

_ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models"
_HUB = "https://huggingface.co/onnx-community"

# file name: (where from, SHA-256)
MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        f"{_ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        f"{_ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
    "ediffiqa_tiny_jun2024.onnx": (
        f"{_ZOO}/face_image_quality_assessment_ediffiqa/ediffiqa_tiny_jun2024.onnx",
        "9426c899cc0f01665240cb7d9e7f98e18e24e456c178326c771a43da289bfc6a"),
    "fairface_age_vit.onnx": (
        f"{_HUB}/fairface_age_image_detection-ONNX/resolve/main/onnx/model.onnx",
        "7f28fc7e890b4c21bf48f65d9985cefaea3430c28df1391e4f91293c0d89555a"),
    "owlv2_base_patch16_ensemble_int8.onnx": (
        f"{_HUB}/owlv2-base-patch16-ensemble-ONNX/resolve/main/onnx/model_quantized.onnx",
        "88efc8080e992f8a600c069f2cf5a33b5012dff048c1fe1991e94cdb4e3127c5"),
}
CHUNK_BYTES = 1024 * 1024
TIMEOUT_S = 120


def fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(folder: Path, name: str, url: str, expected: str) -> None:
    target = folder / name
    if target.is_file() and fingerprint(target) == expected:
        return
    part = folder / f"{name}.part"
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as reply, part.open("wb") as out:  # noqa: S310 - fixed https
        while chunk := reply.read(CHUNK_BYTES):
            out.write(chunk)
    found = fingerprint(part)
    if found != expected:
        part.unlink()
        raise SystemExit(f"{name}: downloaded file has fingerprint {found}, not {expected}")
    part.replace(target)


def main(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, (url, expected) in MODELS.items():
        fetch(folder, name, url, expected)
        print(f"{name}: verified", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python deploy/fetch_models.py <folder>")
    main(Path(sys.argv[1]))
