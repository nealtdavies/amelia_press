from release_me.matching import LIKELY_THRESHOLD, name_similarity, rank_matches, score_pair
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


def test_name_only_is_capped_below_likely() -> None:
    p = PersonCandidate(track_id="t", appearances=APP, on_screen_name="Jane Smith")
    m = score_pair(p, JANE)
    assert m is not None and m.confidence < LIKELY_THRESHOLD


def test_rank_orders_best_first() -> None:
    p = PersonCandidate(track_id="t", appearances=APP,
                        reference_similarity={"R1": 0.55, "R2": 0.92})
    ranked = rank_matches(p, [JANE, TOM])
    assert [m.release_id for m in ranked] == ["R2", "R1"]
