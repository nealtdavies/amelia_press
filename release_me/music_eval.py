"""Evaluation harness for music recognisers.

Answers, with evidence, the questions marketing pages cannot: does a vendor identify
*production library* tracks, does it return the composer and publisher, does it find
music under speech, and does it stay quiet when it should?

Usage::

    python -m release_me.music_eval clips.json --vendor audd --record recorded/
    python -m release_me.music_eval clips.json --replay recorded/      # free re-score

Clips are sent to the vendor: use only audio you are permitted to share with a third
party. A manifest looks like::

    {"clips": [
      {"id": "chart-01", "path": "audio/chart-01.wav", "kind": "commercial",
       "expect": {"title": "Song", "artist": "Artist", "start_s": 0}},
      {"id": "lib-01", "path": "audio/lib-01.wav", "kind": "library",
       "expect": {"title": "Cue", "artist": "Library", "composer": "A Writer",
                  "publisher": "A Publisher"}},
      {"id": "speech-01", "path": "audio/speech-01.wav", "kind": "under_speech",
       "expect": {"title": "Song"}},
      {"id": "control-01", "path": "audio/control-01.wav", "kind": "control",
       "expect": {"matchable": false}}
    ]}

``matchable: false`` marks a negative control, a clip no catalogue should know (for
example a recording you made yourself): any match on it is a false positive.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError, model_validator

from .music import MusicMatch, MusicServiceError, norm_text

TITLE_MATCH_THRESHOLD = 0.8
TIMING_TOLERANCE_S = 5.0
_ID_PATTERN = r"^[A-Za-z0-9_.-]+$"  # also the recorded file's name: no path separators


class Outcome(str, Enum):
    CORRECT = "correct"                    # the expected track was found
    WRONG_TRACK = "wrong_track"            # something was found, but not the expected track
    MISSED = "missed"                      # a findable track returned no match
    FALSE_POSITIVE = "false_positive"      # a control clip returned a match
    CORRECT_NO_MATCH = "correct_no_match"  # a control clip returned nothing
    ERROR = "error"                        # the vendor failed; excluded from every rate


class Expectation(BaseModel):
    matchable: bool = True
    title: str | None = None
    artist: str | None = None
    composer: str | None = None
    publisher: str | None = None
    start_s: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _matchable_needs_a_track(self) -> "Expectation":
        if self.matchable and not (self.title or self.artist):
            raise ValueError("a matchable clip needs an expected title or artist")
        return self


class Clip(BaseModel):
    id: str = Field(pattern=_ID_PATTERN)
    path: Path
    kind: str = "unspecified"
    expect: Expectation
    note: str = ""


class Manifest(BaseModel):
    clips: list[Clip] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> "Manifest":
        ids = [c.id for c in self.clips]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate clip id(s): {', '.join(dupes)}")
        return self

    @classmethod
    def load(cls, path: Path) -> "Manifest":
        manifest = cls.model_validate_json(path.read_text(encoding="utf-8"))
        for clip in manifest.clips:
            if not clip.path.is_absolute():
                clip.path = (path.parent / clip.path).resolve()
        return manifest


@dataclass
class ClipResult:
    clip_id: str
    kind: str
    outcome: Outcome
    matches: list[MusicMatch] = field(default_factory=list)
    best: MusicMatch | None = None
    author_returned: bool | None = None   # composer or publisher present (correct clips only)
    author_correct: bool | None = None    # matches the expected composer/publisher, if one was given
    timing_ok: bool | None = None         # start within tolerance of the expected start, if given
    error: str | None = None


def _core_title(text: str | None) -> str:
    """The title without bracketed notes ('(Remix)', '[Live]') or a trailing 'feat. ...'."""
    text = re.sub(r"[(\[].*?[)\]]", " ", text or "")
    return norm_text(re.sub(r"\b(?:feat|ft|featuring)\b.*$", " ", text, flags=re.IGNORECASE))


def similar(a: str | None, b: str | None) -> bool:
    """Close text match, tolerant of case, punctuation, bracketed notes and 'feat.' suffixes.

    Deliberately strict otherwise: a looser rule would score wrong tracks as correct.
    """
    x, y = _core_title(a), _core_title(b)
    if not x or not y:
        return False
    return SequenceMatcher(None, x, y).ratio() >= TITLE_MATCH_THRESHOLD


def _fits(m: MusicMatch, e: Expectation) -> bool:
    return ((not e.title or similar(m.title, e.title))
            and (not e.artist or similar(m.artist, e.artist)))


def score_clip(clip: Clip, matches: list[MusicMatch], tolerance_s: float = TIMING_TOLERANCE_S) -> ClipResult:
    e = clip.expect
    found = [m for m in matches if m.identified]
    if not e.matchable:
        outcome = Outcome.FALSE_POSITIVE if found else Outcome.CORRECT_NO_MATCH
        return ClipResult(clip.id, clip.kind, outcome, found, found[0] if found else None)
    if not found:
        return ClipResult(clip.id, clip.kind, Outcome.MISSED)
    right = [m for m in found if _fits(m, e)]
    if not right:
        return ClipResult(clip.id, clip.kind, Outcome.WRONG_TRACK, found, found[0])
    best = right[0]
    result = ClipResult(clip.id, clip.kind, Outcome.CORRECT, found, best,
                        author_returned=bool(best.composers or best.publishers))
    wants = [(e.composer, best.composers), (e.publisher, best.publishers)]
    wants = [(want, have) for want, have in wants if want]
    if wants:
        result.author_correct = all(any(similar(h, want) for h in have) for want, have in wants)
    if e.start_s is not None and best.start_s is not None:
        result.timing_ok = abs(best.start_s - e.start_s) <= tolerance_s
    return result


@dataclass
class EvalReport:
    vendor: str
    results: list[ClipResult]

    @staticmethod
    def _rate(num: int, den: int) -> float | None:
        return round(num / den, 3) if den else None

    def summary(self) -> dict:
        ok = [r for r in self.results if r.outcome is not Outcome.ERROR]
        counts = {o.value: sum(1 for r in self.results if r.outcome is o) for o in Outcome}
        findable = [r for r in ok if r.outcome in (Outcome.CORRECT, Outcome.WRONG_TRACK, Outcome.MISSED)]
        controls = [r for r in ok if r.outcome in (Outcome.FALSE_POSITIVE, Outcome.CORRECT_NO_MATCH)]
        correct = [r for r in ok if r.outcome is Outcome.CORRECT]
        with_author_expectation = [r for r in correct if r.author_correct is not None]
        with_timing = [r for r in correct if r.timing_ok is not None]
        by_kind: dict[str, dict] = {}
        for kind in sorted({r.kind for r in findable}):
            group = [r for r in findable if r.kind == kind]
            right = [r for r in group if r.outcome is Outcome.CORRECT]
            by_kind[kind] = {
                "clips": len(group),
                "identified": self._rate(len(right), len(group)),
                "author_returned": self._rate(sum(1 for r in right if r.author_returned), len(right)),
            }
        return {
            "vendor": self.vendor,
            "clips": len(self.results),
            "outcomes": counts,
            "identification_rate": self._rate(len(correct), len(findable)),
            "false_positive_rate": self._rate(counts[Outcome.FALSE_POSITIVE.value], len(controls)),
            "author_returned_rate": self._rate(sum(1 for r in correct if r.author_returned), len(correct)),
            "author_correct_rate": self._rate(sum(1 for r in with_author_expectation if r.author_correct),
                                              len(with_author_expectation)),
            "timing_ok_rate": self._rate(sum(1 for r in with_timing if r.timing_ok), len(with_timing)),
            "by_kind": by_kind,
        }

    def to_json(self) -> dict:
        return {"summary": self.summary(),
                "clips": [{**asdict(r), "outcome": r.outcome.value} for r in self.results]}


Fetch = Callable[[Clip], list[MusicMatch]]


def evaluate(manifest: Manifest, fetch: Fetch, vendor: str,
             tolerance_s: float = TIMING_TOLERANCE_S) -> EvalReport:
    results: list[ClipResult] = []
    for clip in manifest.clips:
        try:
            matches = fetch(clip)
        except MusicServiceError as exc:
            results.append(ClipResult(clip.id, clip.kind, Outcome.ERROR, error=str(exc)))
            continue
        results.append(score_clip(clip, matches, tolerance_s))
    return EvalReport(vendor, results)


# ---------------------------------------------------------------- record / replay


def save_matches(directory: Path, clip_id: str, vendor: str, matches: list[MusicMatch]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"{clip_id}.json"
    out.write_text(json.dumps({"vendor": vendor, "matches": [asdict(m) for m in matches]}, indent=2),
                   encoding="utf-8")
    return out


def load_matches(directory: Path, clip_id: str) -> tuple[str, list[MusicMatch]]:
    path = directory / f"{clip_id}.json"
    if not path.is_file():
        raise MusicServiceError(f"no recorded result for clip '{clip_id}' in {directory}")
    data = json.loads(path.read_text(encoding="utf-8"))
    matches = [MusicMatch(**{**m, "composers": tuple(m.get("composers", ())),
                             "publishers": tuple(m.get("publishers", ()))})
               for m in data["matches"]]
    return data["vendor"], matches


# ---------------------------------------------------------------- command line


def format_report(report: EvalReport) -> str:
    def pct(v: float | None) -> str:
        return "n/a" if v is None else f"{v:.0%}"

    lines = [f"{'clip':<16}{'kind':<14}{'outcome':<18}{'track found':<40}author  timing"]
    for r in report.results:
        found = (f"{r.best.title or '?'} — {r.best.artist or '?'}" if r.best else r.error or "")[:38]
        author = {None: "-", True: "yes", False: "NO"}[r.author_returned]
        timing = {None: "-", True: "ok", False: "OFF"}[r.timing_ok]
        lines.append(f"{r.clip_id:<16}{r.kind:<14}{r.outcome.value:<18}{found:<40}{author:<8}{timing}")
    s = report.summary()
    lines += ["", f"vendor: {s['vendor']}   clips: {s['clips']}   outcomes: "
                  + ", ".join(f"{k}={v}" for k, v in s["outcomes"].items() if v),
              f"identified (of findable clips):        {pct(s['identification_rate'])}",
              f"false positives (of control clips):    {pct(s['false_positive_rate'])}",
              f"composer/publisher returned (of hits): {pct(s['author_returned_rate'])}",
              f"composer/publisher correct (if given): {pct(s['author_correct_rate'])}",
              f"start time within tolerance:           {pct(s['timing_ok_rate'])}"]
    for kind, g in s["by_kind"].items():
        lines.append(f"  {kind:<14} identified {pct(g['identified'])} of {g['clips']}, "
                     f"author returned {pct(g['author_returned'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m release_me.music_eval", description=__doc__.split("\n")[0])
    ap.add_argument("manifest", type=Path)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--vendor", choices=["audd"], help="send the clips to this vendor")
    source.add_argument("--replay", type=Path, metavar="DIR", help="score previously recorded results")
    ap.add_argument("--record", type=Path, metavar="DIR", help="save each vendor reply for re-scoring")
    ap.add_argument("--json", type=Path, metavar="FILE", dest="json_out", help="write the full report as JSON")
    ap.add_argument("--tolerance", type=float, default=TIMING_TOLERANCE_S, help="start-time tolerance, seconds")
    args = ap.parse_args(argv)
    if args.record and not args.vendor:
        ap.error("--record needs --vendor")
    try:
        manifest = Manifest.load(args.manifest)
    except (OSError, ValidationError) as exc:
        print(f"Cannot read manifest: {exc}", file=sys.stderr)
        return 2

    if args.replay:
        vendor = "replay"

        def fetch(clip: Clip) -> list[MusicMatch]:
            return load_matches(args.replay, clip.id)[1]
    else:
        from .providers.audd_music import AuddRecogniser

        try:
            recogniser = AuddRecogniser.from_env()
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        vendor = recogniser.vendor
        print(f"Sending {len(manifest.clips)} clip(s) to {vendor}. Use only audio you may share "
              "with a third party.", file=sys.stderr)

        def fetch(clip: Clip) -> list[MusicMatch]:
            if not clip.path.is_file():
                raise MusicServiceError(f"clip file not found: {clip.path}")
            matches = recogniser.identify(clip.path)
            if args.record:
                save_matches(args.record, clip.id, vendor, matches)
            return matches

    report = evaluate(manifest, fetch, vendor, args.tolerance)
    print(format_report(report))
    if args.json_out:
        args.json_out.write_text(json.dumps(report.to_json(), indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
