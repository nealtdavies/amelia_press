import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from release_me.music import MusicMatch, MusicServiceError
from release_me.music_eval import (Clip, Expectation, Manifest, Outcome, evaluate, load_matches, main,
                                   save_matches, score_clip, similar)


def clip(cid="c1", kind="library", **expect) -> Clip:
    return Clip(id=cid, path=Path(f"{cid}.wav"), kind=kind, expect=Expectation(**expect))


def hit(title="Cue One", artist="Lib", start=0.0, **kw) -> MusicMatch:
    return MusicMatch(vendor="v", title=title, artist=artist, start_s=start, end_s=start + 10, **kw)


def test_similar_tolerates_case_punctuation_and_feature_suffixes() -> None:
    assert similar("Cue One!", "cue one")
    assert similar("Song (feat. Someone)", "Song")
    assert not similar("Cue One", "Totally Different")
    assert not similar("Go", "Gone Fishing")   # too short for substring matching
    assert not similar(None, "x")


def test_correct_track_is_scored_with_author_and_timing() -> None:
    c = clip(title="Cue One", composer="A Writer", publisher="Pub Ltd", start_s=2)
    good = hit(start=3, composers=("A. Writer",), publishers=("Pub Ltd",))
    r = score_clip(c, [good])
    assert (r.outcome, r.author_returned, r.author_correct, r.timing_ok) == (Outcome.CORRECT, True, True, True)


def test_author_missing_is_reported_separately_from_wrong() -> None:
    r = score_clip(clip(title="Cue One", composer="A Writer"), [hit()])
    assert (r.outcome, r.author_returned, r.author_correct) == (Outcome.CORRECT, False, False)


def test_author_not_expected_is_not_scored() -> None:
    r = score_clip(clip(title="Cue One"), [hit(composers=("X",))])
    assert r.author_returned is True and r.author_correct is None and r.timing_ok is None


def test_timing_outside_tolerance_is_flagged() -> None:
    assert score_clip(clip(title="Cue One", start_s=0), [hit(start=60)]).timing_ok is False


def test_wrong_track_missed_and_unidentified_matches() -> None:
    assert score_clip(clip(title="Cue One"), [hit("Other", "Else")]).outcome is Outcome.WRONG_TRACK
    assert score_clip(clip(title="Cue One"), []).outcome is Outcome.MISSED
    blank = MusicMatch(vendor="v", start_s=0, end_s=1)
    assert score_clip(clip(title="Cue One"), [blank]).outcome is Outcome.MISSED


def test_correct_track_is_found_among_several_matches() -> None:
    r = score_clip(clip(title="Cue One"), [hit("Other", "Else"), hit()])
    assert r.outcome is Outcome.CORRECT and r.best.title == "Cue One"


def test_control_clips() -> None:
    control = clip("ctl", "control", matchable=False)
    assert score_clip(control, []).outcome is Outcome.CORRECT_NO_MATCH
    assert score_clip(control, [hit()]).outcome is Outcome.FALSE_POSITIVE


def test_summary_rates_and_errors_excluded() -> None:
    manifest = Manifest(clips=[clip("a", "library", title="Cue One"), clip("b", "library", title="Cue Two"),
                               clip("c", "commercial", title="Song"), clip("d", "control", matchable=False),
                               clip("e", "commercial", title="Song")])
    replies = {"a": [hit(composers=("W",))], "b": [], "c": [hit("Song", "Art")], "d": [hit()]}

    def fetch(c: Clip) -> list[MusicMatch]:
        if c.id == "e":
            raise MusicServiceError("quota")
        return replies[c.id]

    s = evaluate(manifest, fetch, "v").summary()
    assert s["outcomes"]["error"] == 1 and s["outcomes"]["missed"] == 1
    assert s["identification_rate"] == pytest.approx(0.667, abs=1e-3)   # 2 of 3 findable, error excluded
    assert s["false_positive_rate"] == 1.0
    assert s["author_returned_rate"] == 0.5                              # a has it, c does not
    assert s["by_kind"]["library"] == {"clips": 2, "identified": 0.5, "author_returned": 1.0}
    assert s["by_kind"]["commercial"]["identified"] == 1.0


def test_rates_are_none_not_zero_when_there_is_nothing_to_measure() -> None:
    s = evaluate(Manifest(clips=[clip("a", title="Cue One")]), lambda c: [], "v").summary()
    assert s["false_positive_rate"] is None and s["author_returned_rate"] is None


def test_manifest_validation(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="expected title or artist"):
        Expectation()
    with pytest.raises(ValidationError, match="duplicate clip id"):
        Manifest(clips=[clip("a", title="T"), clip("a", title="T")])
    with pytest.raises(ValidationError):
        Clip(id="../evil", path=Path("x.wav"), expect=Expectation(title="T"))
    (tmp_path / "m.json").write_text(json.dumps(
        {"clips": [{"id": "a", "path": "audio/a.wav", "expect": {"title": "T"}}]}))
    assert Manifest.load(tmp_path / "m.json").clips[0].path == (tmp_path / "audio" / "a.wav").resolve()


def test_record_and_replay_round_trip(tmp_path: Path) -> None:
    original = [hit(composers=("A", "B"), publishers=("P",), isrc="GB1", score=80, confidence=0.8)]
    save_matches(tmp_path, "a", "v", original)
    vendor, loaded = load_matches(tmp_path, "a")
    assert vendor == "v" and loaded == original
    with pytest.raises(MusicServiceError, match="no recorded result"):
        load_matches(tmp_path, "missing")


def test_command_line_replay_writes_report_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "m.json").write_text(json.dumps({"clips": [
        {"id": "a", "path": "a.wav", "kind": "library", "expect": {"title": "Cue One", "composer": "A Writer"}}]}))
    save_matches(tmp_path / "rec", "a", "v", [hit(composers=("A Writer",))])
    out = tmp_path / "report.json"
    assert main([str(tmp_path / "m.json"), "--replay", str(tmp_path / "rec"), "--json", str(out)]) == 0
    text = capsys.readouterr().out
    assert "correct" in text and "identified (of findable clips):        100%" in text
    assert json.loads(out.read_text())["summary"]["author_correct_rate"] == 1.0


def test_command_line_rejects_bad_manifest_and_missing_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "bad.json").write_text('{"clips": []}')
    assert main([str(tmp_path / "bad.json"), "--replay", str(tmp_path)]) == 2
    (tmp_path / "m.json").write_text(json.dumps({"clips": [{"id": "a", "path": "a.wav", "expect": {"title": "T"}}]}))
    monkeypatch.delenv("AUDD_API_TOKEN", raising=False)
    assert main([str(tmp_path / "m.json"), "--vendor", "audd"]) == 2
    assert "AUDD_API_TOKEN" in capsys.readouterr().err
    with pytest.raises(SystemExit):   # --record without --vendor
        main([str(tmp_path / "m.json"), "--replay", str(tmp_path), "--record", str(tmp_path)])
