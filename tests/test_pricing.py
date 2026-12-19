import pytest

from release_me.pricing import PRICES, BudgetError, StageCaps, plan_calls

FORTY_FIVE_MIN = 45 * 60


def test_only_acrcloud_is_unverified() -> None:
    assert [k for k, p in PRICES.items() if not p.verified] == ["acrcloud"]


def test_45_minute_worst_case_is_under_six_dollars() -> None:
    # Worst case: every stage saturates its cap; 75 GB master (broadcast mezzanine).
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=10_000,
                      source_gb=75, budget_usd=6.0)
    summary = plan.cost(6.0)
    assert summary.total_usd < 6.0
    assert not summary.trimmed
    by_key = {l.key: l.usd for l in summary.lines}
    assert by_key["vision_logo"] == pytest.approx(0.90)
    assert by_key["transcribe"] == pytest.approx(0.27)
    assert by_key["compute"] == pytest.approx(0.357)  # one worker-hour per 45 min
    assert by_key["vision_text"] == pytest.approx(0.45)  # OCR cap 300 frames
    assert summary.total_usd == pytest.approx(4.5005)


def test_over_budget_trims_least_critical_first() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=100,
                      source_gb=10, budget_usd=3.0)
    summary = plan.cost(3.0)
    assert summary.total_usd <= 3.0
    assert list(summary.trimmed)[0] == "web_frames"
    assert plan.celebrity_faces == 100  # higher-priority stage untouched


def test_budget_below_fixed_costs_raises() -> None:
    with pytest.raises(BudgetError):
        plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0,
                   source_gb=1, budget_usd=0.10)


def test_caps_bound_cost_regardless_of_length() -> None:
    caps = StageCaps()
    plan = plan_calls(duration_s=4 * 3600, unique_frames=50_000, face_clusters=5_000,
                      source_gb=1, budget_usd=100)
    assert plan.logo_frames == caps.logo_frames
    assert plan.music_requests == caps.music_requests
    assert plan.celebrity_faces == caps.celebrity_faces
