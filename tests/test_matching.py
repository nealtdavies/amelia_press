from release_me.matching import FACE_NAMES, LIKELY_THRESHOLD, name_similarity, rank_matches, rival, score_pair
from release_me.models import PersonCandidate, ReleaseRecord, TimeRange

APP = [TimeRange(start_s=0, end_s=1)]
JANE = ReleaseRecord(release_id="R1", full_name="Jane Smith", age=42, profession="Head Chef")
TOM = ReleaseRecord(release_id="R2", full_name="Tom Okafor", age=35)


def test_name_similarity_is_order_and_accent_insensitive() -> None:
    assert name_similarity("Smith, Jane", "Jane Smith") == 1.0
    assert name_similarity("Zoë Brown", "Zoe Brown") == 1.0
    assert name_similarity("Jane Smith", "Tom Okafor") < 0.5


def test_no_identity_signal_means_no_match() -> None:
    p = PersonCandidate(track_id="t", appearances=APP, estimated_age_low=40, estimated_age_high=45)
    assert score_pair(p, JANE) is None


def test_face_plus_name_is_high_confidence() -> None:
    p = PersonCandidate(track_id="t", appearances=APP, reference_similarity={"R1": 0.95},
                        on_screen_name="Jane Smith", on_screen_role="Head Chef",
                        estimated_age_low=38, estimated_age_high=46)
    m = score_pair(p, JANE)
    assert m is not None and m.confidence >= LIKELY_THRESHOLD
    assert {e.kind for e in m.evidence} == {"face_similarity", "name_match",
                                            "age_consistency", "profession_match"}


def test_a_face_alone_names_someone_only_when_it_is_very_alike_and_clearly_seen() -> None:
    def person(score: float, sightings: int = 5, clear: int = 3) -> PersonCandidate:
        return PersonCandidate(track_id="t", appearances=APP, reference_similarity={"R1": score},
                               sightings=sightings, clear_sightings=clear)

    assert score_pair(person(0.59), JANE) is None  # over the model's same-person line, as a relative can be
    assert score_pair(person(FACE_NAMES), JANE) is not None
    assert score_pair(person(0.9, clear=0), JANE) is None  # nothing clear enough to judge by
    captioned = PersonCandidate(track_id="t", appearances=APP, reference_similarity={"R1": 0.55},
                                on_screen_name="Jane Smith")
    assert score_pair(captioned, JANE) is not None  # a caption with the name is a second reason


def test_two_people_who_look_alike_are_not_told_apart_by_face() -> None:
    def ranked(first: float, second: float, **said: str) -> list:
        person = PersonCandidate(track_id="t", appearances=APP, reference_similarity={"R1": first, "R2": second},
                                 **said)
        return rank_matches(person, [JANE, TOM])

    assert rival(ranked(0.76, 0.72)).release_id == "R2"  # as sisters can
    assert rival(ranked(0.83, 0.66)) is None
    assert rival(ranked(0.76, 0.72, on_screen_name="Jane Smith")) is None  # the caption says which
    assert rival(ranked(0.76, 0.2)) is None and rival([]) is None


def test_name_only_is_capped_below_likely() -> None:
    p = PersonCandidate(track_id="t", appearances=APP, on_screen_name="Jane Smith")
    m = score_pair(p, JANE)
    assert m is not None and m.confidence < LIKELY_THRESHOLD


def test_rank_orders_best_first() -> None:
    p = PersonCandidate(track_id="t", appearances=APP,
                        reference_similarity={"R1": 0.70, "R2": 0.92})
    ranked = rank_matches(p, [JANE, TOM])
    assert [m.release_id for m in ranked] == ["R2", "R1"]
