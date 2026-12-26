"""Rewrite deploy/constraints.txt: the installed version of everything the container installs.

    .venv/bin/python deploy/pin.py

Run it only after the tests have passed with those versions.
"""

from __future__ import annotations

import re
import tomllib
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
EXTRAS = ("local", "cloud", "google")  # what the Dockerfile installs
HEADER = "# The versions every test passed with. Regenerate with deploy/pin.py after changing dependencies.\n"


def _plain(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed_versions(requirements: list[str]) -> dict[str, str]:
    """Everything ``requirements`` pull in, with the version installed here."""
    found: dict[str, str] = {}
    waiting = [Requirement(line) for line in requirements]
    seen: set[tuple[str, str]] = set()
    while waiting:
        wanted = waiting.pop()
        for extra in {""} | wanted.extras:
            if (_plain(wanted.name), extra) in seen:
                continue
            seen.add((_plain(wanted.name), extra))
            package = metadata.distribution(wanted.name)
            found[_plain(wanted.name)] = package.version
            for line in package.requires or []:
                child = Requirement(line)
                if child.marker is None or child.marker.evaluate({"extra": extra}):
                    waiting.append(child)
    return found


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    wanted = list(project["dependencies"])
    for extra in EXTRAS:
        wanted += project["optional-dependencies"][extra]
    versions = installed_versions(wanted)
    lines = "".join(f"{name}=={version}\n" for name, version in sorted(versions.items()))
    (ROOT / "deploy" / "constraints.txt").write_text(HEADER + lines, "utf-8")
    print(f"{len(versions)} packages pinned")


if __name__ == "__main__":
    main()
