"""Unidentified badges and logos on clothing (HSE-08)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from release_me.badges import BADGE_KIND, ClothingBadges, OwlBadgeBackend, choose_looks
from release_me.models import (AgeBand, Box, ClearanceStatus, DetectedItem, FindingType, Frame, PersonCandidate,
                               Report, TimeRange)
from release_me.pipeline import build_findings
from release_me.providers.google_vision import GoogleLogoProvider, _Logo
from release_me.review import Category, category_of
from release_me.summary import key_points

W, H = 800, 600
BADGE = (0.4, 40.0, 60.0, 20.0, 20.0)  # score, then pixels inside the close-up


class FakeBackend:
    def __init__(self, found: list[tuple[float, float, float, float, float]]) -> None:
        self.found, self.pictures, self.close_ups, self.convinced = found, [], [], True

    def find(self, pictures):
        self.pictures += pictures
        return [list(self.found) for _ in pictures]

    def confirm(self, pictures, places):
        self.close_ups += zip(pictures, places, strict=True)
        return [self.convinced] * len(pictures)


def _face(t: float, x: float = 0.4) -> Box:
    return Box(t_s=t, x=x, y=0.1, w=0.1, h=0.15)


def _person(track: str, times: list[float], x: float = 0.4, clear: int = 5, band: AgeBand = AgeBand.ADULT):
    return PersonCandidate(track_id=track, appearances=[TimeRange(start_s=times[0], end_s=times[-1] + 1)],
                           boxes=[_face(t, x) for t in times], sightings=len(times), clear_sightings=clear,
                           age_band=band)


@pytest.fixture
def frames(tmp_path: Path) -> list[Frame]:
    made = []
    for i in range(20):
        path = tmp_path / f"frame_{i + 1:06d}.jpg"
        Image.new("RGB", (W, H), (120, 120, 120)).save(path)
        made.append(Frame(index=i, timestamp_s=i * 2.0, path=str(path)))
    return made


def _same(chosen: list[Frame]) -> list[Frame]:
    return chosen


def test_a_hundred_shots_of_one_badge_are_one_row_named_after_the_wearer(frames: list[Frame]) -> None:
    people = [_person("a", [f.timestamp_s for f in frames])]
    items = ClothingBadges(FakeBackend([BADGE])).analyse(frames, people, 96, _same)
    assert len(items) == 1 and len(items[0].boxes) == 12
    findings = build_findings(people, items, [], frames)
    [badge] = [f for f in findings if f.finding_type is FindingType.LOGO]
    assert badge.label == "Badge or logo worn by unidentified person 1"
    assert category_of(badge) is Category.UNIDENTIFIED and badge.clearance is ClearanceStatus.NEEDS_REVIEW
    assert {f.rule_id for f in badge.flags} == {"BRD-01", "HSE-08"}
    assert "12 of 12 close looks" in badge.evidence[0].detail
    assert [(a.start_s, a.end_s) for a in badge.appearances][0] == (0.0, 2.0)


@pytest.mark.parametrize("reading", ["LANVIN PARIS", "ANVIN", "RADIO 1XTRA"])
def test_a_logo_already_reported_is_not_listed_again(frames: list[Frame], reading: str) -> None:
    people = [_person("a", [0.0, 2.0])]
    stage = ClothingBadges(FakeBackend([BADGE]), read=lambda spots: [reading] * len(spots))
    assert stage.analyse(frames, people, 96, _same, known=["Lanvin", "BBC", "1Xtra"]) == []
    assert stage.readings == 2
    assert len(stage.analyse(frames, people, 96, _same, known=["Samsung"])) == 1


def test_a_logo_named_at_the_same_spot_is_not_listed_again(frames: list[Frame]) -> None:
    people = [_person("a", [0.0])]
    [found] = ClothingBadges(FakeBackend([BADGE])).analyse(frames, people, 96, _same)
    named = DetectedItem(label="Puma", finding_type=FindingType.LOGO, confidence=0.9, appearances=[],
                         boxes=found.boxes)
    assert ClothingBadges(FakeBackend([BADGE])).analyse(frames, people, 96, _same, named=[named]) == []


def test_what_fails_the_second_look_is_dropped_before_anything_is_read(frames: list[Frame]) -> None:
    backend = FakeBackend([BADGE])
    backend.convinced = False
    stage = ClothingBadges(backend, read=lambda spots: pytest.fail("nothing should be sent"))
    assert stage.analyse(frames, [_person("a", [0.0])], 96, _same) == [] and stage.readings == 0
    [(picture, (x, y, w, h))] = backend.close_ups
    assert picture.shape[0] < 60 and (round(x), round(y), round(w), round(h)) == (12, 12, 20, 20)


def test_a_badge_belongs_to_the_nearest_wearer_not_to_whoever_was_looked_at(frames: list[Frame]) -> None:
    # The second person stands to the right; the badge is found at the right-hand edge of the first one's close-up.
    people = [_person("a", [0.0], x=0.4), _person("b", [0.0], x=0.55)]
    looks = choose_looks(frames, people, 1, (W, H))
    assert [look.person for look in looks] == [0]
    [item] = ClothingBadges(FakeBackend([(0.4, 200.0, 60.0, 20.0, 20.0)])).analyse(frames, people, 1, _same)
    assert item.attributes == {"brand_kind": BADGE_KIND, "wearer": "b"}


def test_looks_are_shared_out_and_skip_glimpses_and_close_ups_of_faces(frames: list[Frame]) -> None:
    times = [f.timestamp_s for f in frames]
    glimpsed = _person("g", times, clear=1)
    close_up = _person("c", times)
    close_up.boxes = [Box(t_s=t, x=0.2, y=0.1, w=0.5, h=0.8) for t in times]  # no clothing in view
    looks = choose_looks(frames, [_person("a", times), glimpsed, _person("b", times), close_up], 10, (W, H))
    assert [look.person for look in looks] == [0] * 5 + [2] * 5
    assert looks[4].frame.timestamp_s > 30  # spread through the programme, not all at the start


def test_only_covered_pictures_are_examined_and_read(frames: list[Frame], tmp_path: Path) -> None:
    black = tmp_path / "black.jpg"
    Image.new("RGB", (W, H)).save(black)
    backend, sent = FakeBackend([BADGE]), []

    def read(spots: list[tuple[str, Box]]) -> list[str]:
        sent.extend(path for path, _ in spots)
        return [""] * len(spots)

    ClothingBadges(backend, read).analyse(
        frames, [_person("a", [0.0, 2.0], band=AgeBand.AGE_CHECK)], 96,
        lambda chosen: [f.model_copy(update={"path": str(black)}) for f in chosen])
    assert backend.pictures and all(p.max() < 5 for p in backend.pictures)
    assert sent == [str(black)] * 2


def test_nobody_on_screen_means_nothing_to_do(frames: list[Frame]) -> None:
    assert ClothingBadges(FakeBackend([BADGE])).analyse(frames, [], 96, _same) == []
    assert ClothingBadges(FakeBackend([BADGE])).analyse([], [_person("a", [0.0])], 96, _same) == []


def test_unclear_logos_share_the_category_and_the_key_point(frames: list[Frame]) -> None:
    people = [_person("a", [0.0])]
    unclear = GoogleLogoProvider._unclear_item(
        [_Logo("Marmite", "", positions=[0], score=0.7), _Logo("Danone", "", positions=[1], score=0.6)], frames)
    items = [unclear, *ClothingBadges(FakeBackend([BADGE])).analyse(frames, people, 96, _same)]
    findings = build_findings(people, items, [], frames)
    assert [category_of(f) for f in findings[1:]] == [Category.UNIDENTIFIED] * 2
    report = Report.model_construct(findings=findings, notices=[])
    assert "3 badges or logos the scan could not name: identify by eye." in [p.text for p in key_points(report)]


MODELS = Path(__file__).resolve().parents[1] / "models"


@pytest.mark.skipif(not (MODELS / "owlv2_base_patch16_ensemble_int8.onnx").is_file(), reason="model not installed")
def test_the_real_model_finds_a_drawn_badge_and_places_it() -> None:
    import cv2

    shirt = np.full((400, 300, 3), (200, 170, 220), np.uint8)
    plain = shirt.copy()
    cv2.circle(shirt, (150, 150), 50, (0, 0, 200), -1)
    cv2.circle(shirt, (150, 150), 38, (255, 255, 255), -1)
    cv2.putText(shirt, "ACE", (113, 162), cv2.FONT_HERSHEY_DUPLEX, 1.1, (0, 0, 200), 3)
    model = OwlBadgeBackend(MODELS)
    nothing, found = model.find([plain, shirt])
    assert nothing == []
    _, x, y, w, h = max(found)
    assert (x, y, w, h) == pytest.approx((100, 100, 100, 100), abs=30)
    assert model.confirm([shirt], [(x, y, w, h)]) == [True]
    assert model.confirm([plain], [(x, y, w, h)]) == [False]
