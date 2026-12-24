import pytest

from release_me.pricing import PRICES, BudgetError, StageCaps, plan_calls

FORTY_FIVE_MIN = 45 * 60


def test_unconfirmed_prices_are_marked() -> None:
    assert [k for k, p in PRICES.items() if not p.verified] == ["acrcloud", "web_search"]


def test_45_minute_worst_case_without_fact_checks_is_under_six_dollars() -> None:
    # Worst case: every stage saturates its cap; a 3 GB file (the upload cap).
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=10_000,
                      source_gb=3, budget_usd=6.0, fact_checking=False)
    summary = plan.cost(6.0)
    assert summary.total_usd < 6.0
    assert not summary.trimmed
    by_key = {line.key: line.usd for line in summary.lines}
    assert by_key["vision_logo"] == pytest.approx(0.90)
    assert by_key["transcribe"] == pytest.approx(1.08)  # 2,700 s at $0.024 a minute
    assert by_key["compute"] == pytest.approx(0.357)  # one worker-hour per 45 min
    assert by_key["vision_text"] == pytest.approx(0.54)  # OCR cap 300 frames + 60 logos and badges read
    assert by_key["vision_object"] == pytest.approx(0.54)  # 240 frames at $2.25 per 1,000
    assert by_key["vision_web"] == pytest.approx(0.35)  # 60 frames + 40 pictures looked up
    assert summary.total_usd == pytest.approx(5.8853, abs=1e-4)


def test_over_budget_trims_least_critical_first() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=100,
                      source_gb=10, budget_usd=4.5, fact_checking=False)
    summary = plan.cost(4.5)
    assert summary.total_usd <= 4.5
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


def test_fact_check_cost_uses_verified_gemini_prices() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0,
                      source_gb=0, budget_usd=100)
    plan.fact_claims = 20
    summary = plan.cost(100)
    by_key = {line.key: line for line in summary.lines}
    # 20 claims x 3 searches at $14 per 1,000 searches.
    assert by_key["web_search"].quantity == 60 and by_key["web_search"].usd == pytest.approx(0.84)
    # Extraction 3,000 + 45 min x 200 tokens; 20 claims x 20,000 tokens; $1.65 / MTok.
    assert by_key["gemini_input"].quantity == 12_000 + 400_000
    assert by_key["gemini_input"].usd == pytest.approx(0.6798)
    # 4,000 + 20 x 1,500 output tokens at $8.25 / MTok.
    assert by_key["gemini_output"].usd == pytest.approx(0.2805)
    # 20,000 x $1.65/MTok + 1,500 x $8.25/MTok + 3 x $0.014.
    assert plan.claim_usd() == pytest.approx(0.087375)
    assert summary.outside_budget_usd == pytest.approx(20 * 0.087375)


def test_planning_includes_extraction_but_no_checks() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=1_000,
                      source_gb=75, budget_usd=6.0)
    summary = plan.cost(6.0)
    assert plan.fact_claims == 0 and summary.outside_budget_usd == 0
    assert summary.total_usd <= 6.0 and not summary.trimmed
    assert next(line for line in summary.lines if line.key == "gemini_input").quantity == 12_000


def test_fact_checks_are_never_trimmed_even_over_budget() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=10_000, face_clusters=1_000,
                      source_gb=75, budget_usd=6.0)
    plan.fact_claims = 100
    summary = plan.cost(6.0)
    assert summary.total_usd > 6.0
    assert summary.outside_budget_usd == pytest.approx(8.7375)
    # Everything except fact verification stays within the budget.
    assert summary.total_usd - summary.outside_budget_usd <= 6.0
    assert next(line for line in summary.lines if line.key == "web_search").quantity == 300


def test_skip_extraction_costs_nothing() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0,
                      source_gb=0, budget_usd=6.0)
    plan.skip_extraction()
    by_key = {line.key: line for line in plan.cost(6.0).lines}
    assert by_key["gemini_input"].usd == by_key["gemini_output"].usd == 0


def test_fixed_costs_including_extraction_must_fit_the_budget() -> None:
    with pytest.raises(BudgetError):
        plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0, source_gb=0,
                   budget_usd=0.30)


# ---- caps and budget grow with programme length

def test_scale_factor_is_one_up_to_45_minutes_then_proportional() -> None:
    from release_me.pricing import scale_factor
    assert [scale_factor(s) for s in (1, 15 * 60, 45 * 60)] == [1.0, 1.0, 1.0]
    assert scale_factor(90 * 60) == 2.0 and scale_factor(180 * 60) == 4.0


def test_scaled_caps_multiply_only_the_per_stage_ceilings() -> None:
    caps = StageCaps().scaled(4.0)
    assert (caps.logo_frames, caps.landmark_frames, caps.web_frames, caps.text_frames) == (2400, 1200, 240, 1200)
    assert (caps.object_frames, caps.picture_lookups, caps.logo_readings) == (960, 160, 240)
    assert (caps.celebrity_faces, caps.music_requests) == (400, 1200)
    base = StageCaps()
    assert (caps.claim_input_tokens, caps.searches_per_claim, caps.compute_hours_per_programme_hour) == (
        base.claim_input_tokens, base.searches_per_claim, base.compute_hours_per_programme_hour)
    assert StageCaps().scaled(1.0) == StageCaps()


@pytest.mark.parametrize(("minutes", "budget"), [(45, 6.0), (90, 12.0), (180, 24.0)])
def test_worst_case_scales_linearly_and_fits_the_scaled_budget_untrimmed(minutes, budget) -> None:
    from release_me.pricing import scale_factor
    seconds = minutes * 60
    factor = scale_factor(seconds)
    plan = plan_calls(duration_s=seconds, unique_frames=100_000, face_clusters=100_000,
                      source_gb=minutes / 45 * 3.4, budget_usd=6.0 * factor,
                      caps=StageCaps().scaled(factor), fact_checking=False)
    summary = plan.cost(6.0 * factor)
    assert 6.0 * factor == budget
    assert not summary.trimmed and summary.total_usd < budget
    assert summary.total_usd == pytest.approx(5.8856 * factor, rel=0.01)


def test_measured_fact_usage_replaces_the_estimate() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0, source_gb=0, budget_usd=100)
    plan.fact_claims = 10
    plan.measured_facts = (1_000_000, 100_000, 7)
    summary = plan.cost(100)
    by_key = {line.key: line for line in summary.lines}
    assert by_key["web_search"].quantity == 7
    assert by_key["gemini_input"].usd == pytest.approx(1.65) and by_key["gemini_output"].usd == pytest.approx(0.825)
    assert summary.outside_budget_usd == pytest.approx(1.65 + 0.825 + 7 * 0.014)


def test_stages_with_no_service_connected_cost_nothing() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=0, face_clusters=0, source_gb=0, budget_usd=6.0,
                      fact_checking=False, music=False)
    by_key = {line.key: line for line in plan.cost(6.0).lines}
    assert by_key["acrcloud"].usd == by_key["gemini_input"].usd == by_key["gemini_output"].usd == 0


def test_only_connected_checks_are_planned_and_costed() -> None:
    plan = plan_calls(duration_s=FORTY_FIVE_MIN, unique_frames=500, face_clusters=0, source_gb=0, budget_usd=6.0,
                      connected=frozenset({"vision_text"}))
    assert plan.text_frames == 300
    assert plan.logo_frames == plan.landmark_frames == plan.web_frames == plan.object_frames == 0
    assert plan.picture_lookups == plan.logo_readings == 0
    lines = {line.key: line for line in plan.cost(6.0).lines}
    assert lines["vision_logo"].usd == lines["vision_web"].usd == lines["vision_object"].usd == 0
