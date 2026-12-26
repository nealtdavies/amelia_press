"""The scripts and pins the container image is built from (deploy/, Dockerfile)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import tomllib
from pathlib import Path
from types import ModuleType

import pytest
from packaging.requirements import Requirement

from release_me import api
from release_me.config import Settings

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


def _settings_file(name: str) -> dict[str, str]:
    """The ``NAME: "value"`` lines of one of the deploy/*.env.yaml files; anything else in it fails the test."""
    lines = [line for line in (ROOT / "deploy" / name).read_text("utf-8").splitlines() if not line.startswith("#")]
    found = [re.fullmatch(r'([A-Z_]+): "([^"]*)"', line) for line in lines if line]
    assert all(found), f"{name} has a line that is not NAME: \"value\""
    return {m.group(1): m.group(2) for m in found if m}


@pytest.mark.parametrize("name", ["web.env.yaml", "job.env.yaml"])
def test_every_deployed_setting_is_one_the_service_reads(name: str) -> None:
    code = "".join(p.read_text("utf-8") for p in (ROOT / "release_me").rglob("*.py"))
    unread = [key for key in _settings_file(name) if f'"{key}"' not in code]
    assert not unread, f"{name}: nothing reads {unread}"


def test_the_website_s_settings_pass_its_own_start_up_check(monkeypatch: pytest.MonkeyPatch,
                                                            tmp_path: Path) -> None:
    values = _settings_file("web.env.yaml")
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("K_SERVICE", "release-me")
    monkeypatch.setenv("RELEASE_ME_DATA_DIR", str(tmp_path))  # the bucket's mount, which is not on this machine
    monkeypatch.setattr(api, "_inside_the_container", lambda folder: False)
    monkeypatch.delenv("RELEASE_ME_AUTH_MODE", raising=False)
    api._check_cloud_run(Settings.from_env())


def test_the_web_address_reaches_the_website_that_is_deployed() -> None:
    hosting = json.loads((ROOT / "firebase.json").read_text("utf-8"))["hosting"]
    assert hosting["rewrites"] == [{"source": "**", "run": {"serviceId": "release-me", "region": "europe-west2"}}]
    public = ROOT / hosting["public"]  # a page here would be served in place of the website
    assert public.is_dir() and [p.name for p in public.iterdir()] == [".gitkeep"]
    assert json.loads((ROOT / "deploy" / "cleanup-policy.json").read_text("utf-8"))
