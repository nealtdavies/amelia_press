"""The product owner's three brand rules: HSE-05 (names in several shots), HSE-06 (well-known brands) and
HSE-07 (trade mark imagery)."""

from __future__ import annotations

import pytest

from release_me.camera_shots import count_shots, shot_starts
from release_me.models import Box, ClearanceStatus, DetectedItem, FindingType, Frame, TimeRange
from release_me.pipeline import build_findings
from release_me.signs import repeated_names
from release_me.trademarks import merge_marks, trademark_in

# Cuts at 3 s and 6.5 s; the other frames are the regular 2-second samples.
FRAMES = [Frame(index=i, timestamp_s=t, path=f"{i}.jpg") for i, t in enumerate((0, 2, 3, 5, 6.5, 8.5))]
STARTS = shot_starts(FRAMES)


def _item(label: str, *times: float, kind: FindingType = FindingType.IDENTIFIER, **attributes: str) -> DetectedItem:
    return DetectedItem(label=label, finding_type=kind, confidence=0.9, attributes=attributes,
                        appearances=[TimeRange(start_s=t, end_s=t + 0.5) for t in times])


def _rules(item: DetectedItem) -> set[str]:
    [finding] = build_findings([], [item], [], FRAMES)
    return {f.rule_id for f in finding.flags}


def test_a_new_shot_starts_at_each_cut_and_not_at_each_sample() -> None:
    assert STARTS == [0, 3, 6.5]
    assert count_shots(_item("Shop", 0, 2), STARTS) == 1  # seen twice, same shot
    assert count_shots(_item("Shop", 0, 3, 5), STARTS) == 2


def test_one_long_appearance_across_a_cut_counts_every_shot_it_was_seen_in() -> None:
    item = _item("Acme", 0, kind=FindingType.LOGO)
    item.boxes = [Box(t_s=t, x=0, y=0, w=0.1, h=0.1) for t in (0, 3, 6.5)]
    assert count_shots(item, STARTS) == 3


@pytest.mark.parametrize(("times", "listed"), [((0,), False), ((0, 2), False), ((0, 3), True), ((0, 3, 6.5), True)])
def test_a_shop_name_is_listed_only_when_it_is_in_two_or_more_shots(times: tuple[float, ...], listed: bool) -> None:
    found = repeated_names([_item("Vinnies", *times)], STARTS, 2)
    assert [f.label for f in found] == (["Vinnies"] if listed else [])
    if listed:
        assert _rules(found[0]) == {"BRD-01", "BRD-06"}  # prominence to check, not a well-known brand


def test_a_misread_letter_is_still_the_same_shop() -> None:
    [found] = repeated_names([_item("Vinnies", 0), _item("Vinmies", 3)], STARTS, 2)
    assert found.label == "Vinnies" and len(found.appearances) == 2


def test_several_readings_of_one_sign_are_one_name_but_two_shops_in_one_street_are_not() -> None:
    [sign] = repeated_names([_item("DOG 1XTRA", 0), _item("BOS XTRA", 3), _item("AD1XTRA", 6.5)], STARTS, 2)
    assert len(sign.appearances) == 3
    assert repeated_names([_item("High Street Bakery", 0), _item("High Street Books", 3)], STARTS, 2) == []


def test_lines_of_one_notice_are_one_finding() -> None:
    [board] = repeated_names([_item("NO YELLING", 0, 3), _item("BACK CHAT", 3, 6.5), _item("Vinnies", 0)], STARTS, 2)
    assert board.label == "NO YELLING (and 1 more on the same sign)" and "BACK CHAT" in board.evidence[0].detail
    assert [a.start_s for a in board.appearances] == [0, 3, 6.5]


def test_a_sign_has_one_outline_for_each_moment_round_all_of_its_lines() -> None:
    first, second = _item("NO YELLING", 0, 3), _item("BACK CHAT", 0, 3)
    first.boxes = [Box(t_s=t, x=0.2, y=0.1, w=0.3, h=0.1) for t in (0, 3)]
    second.boxes = [Box(t_s=0, x=0.25, y=0.25, w=0.4, h=0.1)]
    [sign] = repeated_names([first, second], STARTS, 2)
    assert [(b.t_s, b.x, b.y, b.w, b.h) for b in sign.boxes] == [(0, 0.2, 0.1, 0.45, 0.25), (3, 0.2, 0.1, 0.3, 0.1)]


def test_a_name_held_on_screen_across_a_cut_counts_as_two_shots() -> None:
    shop = _item("Vinnies", 0)  # one appearance, which runs on into the next shot
    shop.boxes = [Box(t_s=t, x=0.2, y=0.1, w=0.3, h=0.1) for t in (0, 3)]
    assert [f.label for f in repeated_names([shop], STARTS, 2)] == ["Vinnies"]


def _read(label: str, *times: float, height: str = "0.0300", **attributes: str) -> DetectedItem:
    item = _item(label, *times, text_height=height, **attributes)
    item.boxes = [Box(t_s=t, x=0.2, y=0.1, w=0.3, h=0.1) for t in times]
    return item


def test_a_brand_is_counted_where_its_name_is_read_and_its_logo_was_missed() -> None:
    brand = _item("Hotel Chocolat", 0, kind=FindingType.LOGO)
    brand.boxes = [Box(t_s=0, x=0.1, y=0.1, w=0.1, h=0.1)]
    repeated_names([_read("HOTEL", 3), _read("Chocolat", 3), _read("The Hotel Chocolat shop", 6.5)], STARTS, 2,
                   brands=[brand], known=[brand.label])
    assert [b.t_s for b in brand.boxes] == [0, 3, 6.5] and count_shots(brand, STARTS) == 3
    assert "in 2 more camera shots" in brand.evidence[-1].detail


@pytest.mark.parametrize(("name", "read"), [
    ("Hotel Chocolat", [_read("HOTEL", 3), _read("Caramel milk Chocolate", 3)]),  # a near word is not the name
    ("Hotel Chocolat", [_read("Chocolat", 3)]),  # half the name
    ("Sharp Corporation", [_read("Sharp edges", 3)]),  # an ordinary word among others
    ("Lanvin", [_read("Lanvin", 3, text_kind="caption")]),  # our own caption
    ("Lanvin", [_read("Lanvin", 3, height="0.0100")]),  # small print
    ("Boss (possibly Boss Audio)", [_read("Boss", 3)]),  # a doubtful name
])
def test_other_writing_is_not_counted_as_the_brand(name: str, read: list[DetectedItem]) -> None:
    brand = _item(name, 0, kind=FindingType.LOGO)
    repeated_names(read, STARTS, 2, brands=[brand], known=[name])
    assert brand.boxes == [] and len(brand.appearances) == 1


def test_wording_that_never_appears_together_is_not_chained_into_one_row() -> None:
    # A is seen with B and B with C, but A never with C: 33 unrelated readings once became one row this way.
    starts = [float(i) for i in range(12)]
    a, b, c = _item("Alphabet", 0, 1, 2, 3), _item("Brewster", 2, 3, 4, 5), _item("Cromwell", 4, 5, 6, 7)
    found = repeated_names([a, b, c], starts, 2)
    assert [f.label for f in found] == ["Alphabet (and 1 more on the same sign)", "Cromwell"]


@pytest.mark.parametrize(("height", "listed"), [("0.0250", True), ("0.0200", True), ("0.0121", False)])
def test_small_print_and_computer_menus_are_not_business_names(height: str, listed: bool) -> None:
    assert bool(repeated_names([_item("Outliner", 0, 3, text_height=height)], STARTS, 2)) is listed


def test_a_brands_own_packaging_is_noted_on_its_row() -> None:
    starts = [float(i) for i in range(12)]
    brand = _item("Hotel Chocolat", *range(8), kind=FindingType.LOGO)
    rare = _item("Samsung", 9, kind=FindingType.LOGO)
    packet, shop = _item("milk free", 1, 2), _item("Vinnies", 9, 10)
    found = repeated_names([packet, shop], starts, 2, brands=[brand, rare])
    assert [f.label for f in found] == ["Vinnies"]  # Samsung is in one shot only: no reason to call the shop its own
    assert brand.evidence[-1].detail == 'Other wording mostly seen beside it: "milk free" (2 shots).'
    assert rare.evidence == []


def test_the_channels_own_logo_never_absorbs_a_shop() -> None:
    starts = [float(i) for i in range(12)]
    own = _item("BBC Radio 1", *range(8), kind=FindingType.LOGO)
    assert [f.label for f in repeated_names([_item("Vinnies", 1, 2)], starts, 2, own_brands=["BBC"], brands=[own])] == [
        "Vinnies"]


@pytest.mark.parametrize("item", [
    _item("Sally Douglas", 0, 3, text_kind="caption"), _item("COUNTRY", 0, 3), _item("BBC Radio", 0, 3),
    _item("Samsung", 0, 3), _item("hick", 0, 3), _item("CORNWALL", 0, 3),
    _item("a long line of wording that is not a name", 0, 3)])
def test_captions_titles_own_brands_and_scraps_are_not_business_names(item: DetectedItem) -> None:
    assert repeated_names([item], STARTS, 2, title="Escape to the Country", own_brands=["BBC"], known=["Samsung"]) == []


@pytest.mark.parametrize("reading", ["ANVIN", "PARIS", "DOG 1XTRA", "DEXTRA", "BBG XTRA"])
def test_a_poor_reading_of_a_reported_logo_is_not_a_second_brand(reading: str) -> None:
    # All five were read off two signs in The Rap Game UK that the logo stage had already reported.
    known = ["Lanvin", "LANVIN PARIS", "BBC", "RADIO 1XTRA"]
    assert repeated_names([_item(reading, 0, 3)], STARTS, 2, known=known) == []
    assert repeated_names([_item("Vinnies", 0, 3)], STARTS, 2, known=known) != []


def test_a_well_known_logo_is_flagged_even_in_one_shot_but_not_the_channels_own() -> None:
    logo = _item("Samsung", 0, kind=FindingType.LOGO)
    assert _rules(logo) == {"BRD-01", "HSE-06"}
    [own] = build_findings([], [logo], [], FRAMES, own_brands=["Samsung"])
    assert own.clearance is ClearanceStatus.NOT_REQUIRED and own.flags == []


def test_a_picture_on_a_wall_keeps_its_own_limit() -> None:
    assert "BRD-06" not in _rules(_item("Picture", 0, 3, kind=FindingType.ARTWORK))
    assert "BRD-06" in _rules(_item("Picture", 0, 3, 6.5, kind=FindingType.ARTWORK))


def _web(*entities: tuple[str, float]) -> dict[str, object]:
    return {"webEntities": [{"description": d, "score": s} for d, s in entities]}


def test_a_character_is_named_with_its_owner() -> None:
    # Google's real answer for three black circles in the shape of mouse ears.
    reply = _web(("Mickey Mouse", 1.1), ("Minnie Mouse", 1.07), ("Logo", 0.72), ("Disney logo", 0.71), ("Disney", 0.7))
    assert trademark_in(reply) == ("Mickey Mouse (Disney)", 1.1)


@pytest.mark.parametrize(("entities", "expected"), [
    ([("Room", 0.9), ("Tree", 0.8)], None), ([("Mickey Mouse", 0.3)], None), ([("Company logo", 0.9)], None),
    ([("Acme logo", 0.7), ("Acme", 0.8)], ("Acme", 0.7)), ([], None)])
def test_only_named_trade_marks_count(entities: list[tuple[str, float]], expected: tuple[str, float] | None) -> None:
    assert trademark_in(_web(*entities)) == expected


def test_a_trade_mark_is_flagged_once_however_often_it_is_recognised() -> None:
    marks = [_item("Trade mark: Mickey Mouse (Disney)", t, kind=FindingType.LOGO, brand_kind="trademark")
             for t in (3, 0)]
    [merged] = merge_marks(marks)
    assert [a.start_s for a in merged.appearances] == [0, 3]
    assert _rules(merged) == {"BRD-01", "BRD-06", "HSE-07"}
