from pathlib import Path

import pytest

from release_me.models import FindingType
from release_me.music import (CATALOG_CUSTOM, RIGHTS_HOLDER_MISSING, UNSCORED_CONFIDENCE,
                              MusicMatch, MusicProvider, MusicServiceError, merge_cues,
                              to_detected_item)
from release_me.pipeline import run_pipeline
from release_me.providers import build_music_provider, get_provider_set
from release_me.providers.mock import MockMusicProvider
from release_me.releases import parse_releases


def m(title="Song", artist="Artist", start=0.0, end=12.0, **kw) -> MusicMatch:
    return MusicMatch(vendor="test", title=title, artist=artist, start_s=start, end_s=end, **kw)


# ------------------------------------------------------------------ merging


def test_consecutive_fragments_of_one_track_become_one_cue() -> None:
    cues = merge_cues([m(start=24, end=36), m(start=0, end=12), m(start=12, end=24)])
    assert [(c.start_s, c.end_s) for c in cues] == [(0, 36)]


def test_same_track_returning_later_is_a_second_cue() -> None:
    cues = merge_cues([m(start=0, end=12), m(start=300, end=312)])
    assert [(c.start_s, c.end_s) for c in cues] == [(0, 12), (300, 312)]


def test_different_tracks_stay_separate_and_ordered() -> None:
    cues = merge_cues([m("B", "Y", 12, 24), m("A", "X", 0, 12)])
    assert [c.title for c in cues] == ["A", "B"]


def test_track_identity_prefers_isrc_over_spelling() -> None:
    cues = merge_cues([m("Song", "Artist", 0, 12, isrc="gb-abc-01"),
                       m("SONG (Remix)", "Artist", 12, 24, isrc="GB-ABC-01")])
    assert len(cues) == 1


def test_merge_keeps_best_score_and_fills_missing_fields() -> None:
    cues = merge_cues([m(start=0, end=12, score=40, confidence=0.4),
                       m(start=12, end=24, score=90, confidence=0.9, label="Lbl", composers=("A Writer",))])
    assert (cues[0].score, cues[0].confidence, cues[0].label, cues[0].composers) == (90, 0.9, "Lbl", ("A Writer",))


def test_unidentified_matches_are_dropped_and_untimed_ones_deduplicated() -> None:
    blank = MusicMatch(vendor="test", start_s=0, end_s=5)
    untimed = [MusicMatch(vendor="test", title="T", artist="A")] * 2
    cues = merge_cues([blank, *untimed])
    assert len(cues) == 1 and cues[0].start_s is None


# ------------------------------------------------------------------ findings


def test_finding_without_rights_holders_says_so_and_never_invents_them() -> None:
    item = to_detected_item(m(isrc="GB-ABC-01", label="Lbl"), duration_s=60)
    assert item.finding_type is FindingType.MUSIC
    assert item.label == "Song — Artist"
    assert item.attributes["rights_holders"] == RIGHTS_HOLDER_MISSING
    assert "composer" not in item.attributes and "publisher" not in item.attributes
    assert item.confidence == UNSCORED_CONFIDENCE
    assert "no vendor score" in item.evidence[0].detail


def test_finding_with_rights_holders_lists_them() -> None:
    item = to_detected_item(m(composers=("A Writer", "B Writer"), publishers=("Pub Ltd",),
                              score=80, confidence=0.8), 60)
    assert item.attributes["composer"] == "A Writer; B Writer"
    assert item.attributes["publisher"] == "Pub Ltd"
    assert "rights_holders" not in item.attributes
    assert item.confidence == 0.8 and item.attributes["vendor_score"] == "80"


def test_custom_catalogue_match_is_labelled_as_such() -> None:
    item = to_detected_item(MusicMatch(vendor="test", custom_id=42, start_s=1, end_s=9, catalog=CATALOG_CUSTOM), 60)
    assert item.label == "Custom catalogue track 42"
    assert item.attributes["category"] == "custom_catalogue" and item.attributes["custom_id"] == "42"


def test_positions_are_clamped_to_the_programme() -> None:
    item = to_detected_item(m(start=50, end=90), duration_s=60)
    assert (item.appearances[0].start_s, item.appearances[0].end_s) == (50, 60)
    assert to_detected_item(MusicMatch(vendor="test", title="T"), 60).appearances == []


# ------------------------------------------------------------------ provider


class FakeRecogniser:
    vendor = "fake"

    def __init__(self, matches=None, error: str | None = None) -> None:
        self.matches, self.error, self.calls = matches or [], error, 0

    def identify(self, audio_path: Path) -> list[MusicMatch]:
        self.calls += 1
        if self.error:
            raise MusicServiceError(self.error)
        return self.matches


def test_provider_returns_cues_for_a_programme_with_audio(tmp_path: Path) -> None:
    provider = MusicProvider(FakeRecogniser([m(start=0, end=12), m(start=12, end=24)]))
    items = provider.analyse(tmp_path / "a.wav", 60, max_requests=5)
    assert len(items) == 1 and provider.notices == []


def test_vendor_failure_is_a_notice_not_a_silent_empty_list(tmp_path: Path) -> None:
    provider = MusicProvider(FakeRecogniser(error="quota exceeded"))
    assert provider.analyse(tmp_path / "a.wav", 60, 5) == []
    assert "NOT checked" in provider.notices[0] and "quota exceeded" in provider.notices[0]


def test_no_budget_is_a_notice_and_makes_no_vendor_call(tmp_path: Path) -> None:
    rec = FakeRecogniser([m()])
    provider = MusicProvider(rec)
    assert provider.analyse(tmp_path / "a.wav", 60, max_requests=0) == []
    assert rec.calls == 0 and "NOT checked" in provider.notices[0]


def test_programme_without_audio_is_silent_and_not_an_error() -> None:
    rec = FakeRecogniser([m()])
    provider = MusicProvider(rec)
    assert provider.analyse(None, 60, 5) == [] and provider.notices == [] and rec.calls == 0


def test_notices_reset_between_runs(tmp_path: Path) -> None:
    provider = MusicProvider(FakeRecogniser(error="boom"))
    provider.analyse(tmp_path / "a.wav", 60, 5)
    provider.analyse(None, 60, 5)
    assert provider.notices == []


# ------------------------------------------------------------------ wiring


def test_music_vendor_registry() -> None:
    assert isinstance(build_music_provider("mock"), MockMusicProvider)
    with pytest.raises(ValueError, match="Unknown music vendor"):
        build_music_provider("nope")


def test_audd_vendor_refuses_to_start_without_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUDD_API_TOKEN", raising=False)
    with pytest.raises(ValueError, match="AUDD_API_TOKEN"):
        build_music_provider("audd")


def test_pipeline_report_carries_music_findings_and_failure_notice(
        sample_video: Path, sample_releases: Path, tmp_path: Path) -> None:
    def run(recogniser, sub: str):
        providers = get_provider_set("mock")
        providers.audio = [MusicProvider(recogniser)]
        return run_pipeline(job_id="t", title="T", video=sample_video, work_dir=tmp_path / sub,
                            releases=parse_releases(sample_releases), providers=providers,
                            scene_threshold=0.4, allow_public_figures=False, budget_usd=6.0)

    ok = run(FakeRecogniser([m("Cue 1", "Library", 1, 4, composers=("A Writer",))]), "ok")
    music = [f for f in ok.findings if f.finding_type is FindingType.MUSIC]
    assert [f.label for f in music] == ["Cue 1 — Library"]
    assert music[0].attributes["composer"] == "A Writer"

    failed = run(FakeRecogniser(error="service down"), "failed")
    assert not [f for f in failed.findings if f.finding_type is FindingType.MUSIC]
    assert any("Music was NOT checked" in n for n in failed.notices)
