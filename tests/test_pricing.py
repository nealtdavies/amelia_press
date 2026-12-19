import pytest

from release_me.pricing import PRICES, BudgetError, StageCaps, plan_calls

FORTY_FIVE_MIN = 45 * 60


def test_only_acrcloud_is_unverified() -> None:
    assert [k for k, p in PRICES.items() if not p.verified] == ["acrcloud"]


def test_45_minute_worst_case_without_fact_checks_is_under_six_dollars() -> None:
    # Worst case: every stage saturates its cap; 75 GB master (broadcast mezzanine).
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=10_000,
                      source_gb=75, budget_usd=6.0, fact_checking=False)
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
                      source_gb=10, budget_usd=3.0, fact_checking=False)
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


def test_fact_check_cost_uses_verified_claude_prices() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0,
                      source_gb=0, budget_usd=100)
    by_key = {l.key: l for l in plan.cost(100).lines}
    # 20 claims x 3 searches at $10 per 1,000 searches.
    assert by_key["web_search"].quantity == 60 and by_key["web_search"].usd == pytest.approx(0.60)
    # Extraction 3,000 + 45 min x 200 tokens; 20 claims x 20,000 tokens; $4 / MTok.
    assert by_key["claude_input"].quantity == 12_000 + 400_000
    assert by_key["claude_input"].usd == pytest.approx(1.648)
    # 4,000 + 20 x 1,500 output tokens at $20 / MTok.
    assert by_key["claude_output"].usd == pytest.approx(0.68)
    assert plan.claim_usd() == pytest.approx(0.14)


def test_fact_checks_are_trimmed_last() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=0,
                      source_gb=10, budget_usd=6.0)
    summary = plan.cost(6.0)
    assert summary.total_usd <= 6.0
    assert "fact_claims" not in summary.trimmed and plan.fact_claims == 20
    assert list(summary.trimmed)[0] == "web_frames"


def test_extraction_dropped_when_no_claims_fit() -> None:
    plan = plan_calls(duration_s=6, unique_frames=2, face_clusters=0, source_gb=0.01,
                      budget_usd=0.019)
    assert plan.fact_claims == 0 and plan.trimmed.get("fact_extraction") == 1
    assert plan.cost(0.019).total_usd <= 0.019
