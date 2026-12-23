"""Landmark matches are checked against what the programme says and shows."""

from release_me.corroboration import (LANDMARK_ALONE_MIN, corroborate_locations, distinctive_tokens,
                                      find_mention)
from release_me.models import DetectedItem, FindingType, TimeRange, TranscriptSegment


def _landmark(label: str, confidence: float, t: float = 100.0) -> DetectedItem:
    return DetectedItem(label=label, finding_type=FindingType.LOCATION, confidence=confidence,
                        appearances=[TimeRange(start_s=t, end_s=t + 2)], attributes={"detector": "landmark"})


def _speech(*lines: tuple[float, str]) -> list[TranscriptSegment]:
    return [TranscriptSegment(start_s=t, end_s=t + 3, text=text) for t, text in lines]


def _ocr(text: str, t: float) -> DetectedItem:
    return DetectedItem(label=text, finding_type=FindingType.IDENTIFIER, confidence=0.85,
                        appearances=[TimeRange(start_s=t, end_s=t + 2)])


def test_only_the_words_that_name_a_place_are_used() -> None:
    assert distinctive_tokens("Minchinhampton Market House") == ["minchinhampton"]
    assert distinctive_tokens("Henry Ford Museum Of American Innovation") == ["henry", "ford"]
    assert distinctive_tokens("Plaza De Mayo") == ["mayo"]  # "plaza" and "de" say nothing about which one
    assert distinctive_tokens("The Covered Bridge") == []


def test_a_place_named_in_the_speech_is_corroborated_with_the_time_and_word() -> None:
    speech = _speech((10.0, "Welcome to the Cotswolds"), (754.0, "we're heading into Minchinhampton now"))
    mention = find_mention("Minchinhampton Market House", speech, [])
    assert (mention.source, mention.t_s, mention.word) == ("speech", 754.0, "minchinhampton")


def test_every_distinctive_word_of_a_name_must_be_present_together() -> None:
    speech = _speech((1210.0, "that's my brother Henry over there"), (3000.0, "a car from Ford, you know"))
    assert find_mention("Henry Ford Museum Of American Innovation", speech, []) is None  # a name, and far apart
    close = _speech((1210.0, "we visited the Henry Ford museum"))
    assert find_mention("Henry Ford Museum Of American Innovation", close, []).word == "henry ford"
    near = _speech((100.0, "Henry said"), (110.0, "to look at the Ford"))  # ten seconds apart: still together
    assert find_mention("Henry Ford Museum", near, []) is not None


def test_naming_a_big_city_does_not_confirm_a_landmark_in_it() -> None:
    city = _speech((479.0, "Lord Sugar's sent them all over London today"))
    assert find_mention("London Bridge", city, []) is None and find_mention("Tower Of London", city, []) is None
    assert find_mention("Tower Of London", _speech((5.0, "outside the Tower of London")), []).word == "tower of london"


def test_whole_words_only() -> None:
    assert find_mention("Stroudwater Canal", _speech((1.0, "down by the stroud valley")), []) is None
    assert find_mention("Stroud Valley", _speech((1.0, "down by the stroud valley")), []) is not None


def test_on_screen_text_also_counts() -> None:
    mention = find_mention("Robin Hoods Bay", [], [_ocr("WELCOME TO ROBIN HOODS BAY", 300.0)])
    assert (mention.source, mention.t_s) == ("on-screen text", 300.0)


def test_corroborated_matches_are_kept_whatever_google_scored() -> None:
    items = [_landmark("Minchinhampton Market House", 0.19)]
    kept, notices = corroborate_locations(items, _speech((754.0, "into Minchinhampton")), [])
    assert kept == items and notices == []
    assert kept[0].attributes["corroboration"] == "speech at 12:34"
    assert any(e.kind == "corroboration" and "minchinhampton" in e.detail for e in kept[0].evidence)


def test_a_confident_match_alone_is_kept_but_labelled() -> None:
    kept, notices = corroborate_locations([_landmark("Tower Bridge", LANDMARK_ALONE_MIN)], [], [])
    assert len(kept) == 1 and notices == []
    assert kept[0].attributes["corroboration"] == "none: Google's match alone"


def test_a_weak_match_nothing_supports_is_dropped_and_named() -> None:
    items = [_landmark("Ackley Covered Bridge", 0.39), _landmark("Plaza De Mayo", 0.19),
             _landmark("Minchinhampton Market House", 0.46)]
    kept, notices = corroborate_locations(items, _speech((5.0, "we are in the Cotswolds")), [])
    assert [i.label for i in kept] == ["Minchinhampton Market House"]  # 0.46 alone is above the floor
    assert notices == ["2 possible location(s) were not reported: Google matched them below 0.45 confidence and "
                       "nothing in the speech or on-screen text names them: Ackley Covered Bridge (0.39); "
                       "Plaza De Mayo (0.19)."]


def test_items_that_are_not_landmark_matches_are_left_alone() -> None:
    other = DetectedItem(label="Granary", finding_type=FindingType.LOCATION, confidence=0.1,
                         appearances=[TimeRange(start_s=1, end_s=2)])  # e.g. a location from another source
    music = DetectedItem(label="Song", finding_type=FindingType.MUSIC, confidence=0.1,
                         appearances=[TimeRange(start_s=1, end_s=2)], attributes={"detector": "landmark"})
    kept, notices = corroborate_locations([other, music], [], [])
    assert kept == [other, music] and notices == []
