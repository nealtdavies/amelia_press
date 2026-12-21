"""The programme's own title graphics are not reported as third-party artwork or logos."""

from release_me.models import Box, DetectedItem, FindingType, TimeRange
from release_me.own_graphics import own_graphics_windows, remove_own_graphics, title_tokens

TITLE = "Escape to the Country"


def _ocr(text: str, start: float, end: float) -> DetectedItem:
    return DetectedItem(label=text, finding_type=FindingType.IDENTIFIER, confidence=0.85,
                        appearances=[TimeRange(start_s=start, end_s=end)])


def _item(kind: FindingType, label: str, *spans: tuple[float, float]) -> DetectedItem:
    return DetectedItem(label=label, finding_type=kind, confidence=0.9,
                        appearances=[TimeRange(start_s=a, end_s=b) for a, b in spans],
                        boxes=[Box(t_s=a, x=0.1, y=0.1, w=0.2, h=0.2) for a, _ in spans])


def test_a_title_is_matched_on_its_distinctive_words() -> None:
    assert title_tokens(TITLE) == ["escape", "country"]
    assert title_tokens("The Of") == ["the", "of"]  # nothing distinctive: fall back to all the words


def test_the_title_on_screen_marks_a_window() -> None:
    windows = own_graphics_windows(TITLE, [_ocr("ESCAPE to the COUNTRY", 43, 45), _ocr("THE KITCHEN", 60, 62),
                                           _ocr("Escape", 90, 92)])  # only half the title: not a title card
    assert [(w.start_s, w.end_s) for w in windows] == [(43, 45)]


def test_no_title_text_means_nothing_is_removed() -> None:
    items = [_item(FindingType.ARTWORK, "sunflower", (43, 44))]
    kept, notices = remove_own_graphics(items, own_graphics_windows(TITLE, [_ocr("THE KITCHEN", 60, 62)]), TITLE)
    assert kept == items and notices == []


def test_matches_inside_the_title_card_are_set_aside_and_named() -> None:
    windows = own_graphics_windows(TITLE, [_ocr("Escape to the Country", 43, 45)])
    items = [_item(FindingType.ARTWORK, "sunflower", (43, 44)), _item(FindingType.LOGO, "Samsung", (1857, 1858)),
             _item(FindingType.LOCATION, "Minchinhampton", (44, 45))]  # a location is never a title graphic
    kept, notices = remove_own_graphics(items, windows, TITLE)
    assert [i.label for i in kept] == ["Samsung", "Minchinhampton"]
    assert notices == ["1 match(es) were inside the programme's own title graphics (\"Escape to the Country\" is "
                       "on screen) and were not reported: sunflower at 0:43."]


def test_an_item_seen_both_in_and_after_the_title_card_keeps_only_the_later_sighting() -> None:
    windows = own_graphics_windows(TITLE, [_ocr("Escape to the Country", 43, 45)])
    item = _item(FindingType.LOGO, "Samsung", (43, 44), (1857, 1858))
    kept, notices = remove_own_graphics([item], windows, TITLE)
    assert [(a.start_s, a.end_s) for a in kept[0].appearances] == [(1857, 1858)]
    assert [b.t_s for b in kept[0].boxes] == [1857] and notices == []
