"""The scripts and pins the container image is built from (deploy/, Dockerfile)."""

from __future__ import annotations

import hashlib
import importlib.util
import re
import tomllib
from pathlib import Path
from types import ModuleType

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"deploy_{name}", ROOT / "deploy" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch_models = _script("fetch_models")
pin = _script("pin")


def test_a_model_is_kept_only_when_its_fingerprint_matches(tmp_path: Path) -> None:
    source = tmp_path / "source.onnx"
    source.write_bytes(b"model")
    folder = tmp_path / "models"
    folder.mkdir()
    fetch_models.fetch(folder, "m.onnx", source.as_uri(), hashlib.sha256(b"model").hexdigest())
    assert (folder / "m.onnx").read_bytes() == b"model"
    with pytest.raises(SystemExit, match="fingerprint"):
        fetch_models.fetch(folder, "other.onnx", source.as_uri(), "0" * 64)
    assert sorted(p.name for p in folder.iterdir()) == ["m.onnx"]  # nothing of the rejected file is left


def test_every_model_the_service_needs_is_fetched_from_https() -> None:
    wanted = set(re.findall(r'"([a-z0-9_]+\.onnx)"', "".join(
        p.read_text("utf-8") for p in (ROOT / "release_me" / "providers").glob("*.py"))))
    assert wanted and wanted <= set(fetch_models.MODELS)
    for url, fingerprint in fetch_models.MODELS.values():
        assert url.startswith("https://") and re.fullmatch(r"[0-9a-f]{64}", fingerprint)


def test_every_library_the_image_installs_is_pinned() -> None:
    pinned = {line.split("==")[0] for line in (ROOT / "deploy" / "constraints.txt").read_text("utf-8").splitlines()
              if line and not line.startswith("#")}
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    asked = list(project["dependencies"])
    for extra in pin.EXTRAS:
        asked += project["optional-dependencies"][extra]
    missing = {re.sub(r"[-_.]+", "-", Requirement(line).name).lower() for line in asked} - pinned
    assert not missing, f"run deploy/pin.py: {sorted(missing)} not in deploy/constraints.txt"
    assert f'".[{",".join(pin.EXTRAS)}]"' in (ROOT / "Dockerfile").read_text("utf-8")
