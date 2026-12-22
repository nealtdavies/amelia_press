"""Rule-level tests with controlled inputs (rules.py / compliance.py)."""

import ast
from pathlib import Path

from release_me.compliance import (
    ProgrammeContext,
    assess_minor,
    brand_prominence,
    find_mentions,
    incidental_reason,
    is_possible_minor,
    minor_reason,
    sensitive_place_flag,
)
from release_me.models import (
    AgeBand,
    ClearanceStatus,
    DetectedItem,
    FindingType,
    IdentificationLevel,
    PersonCandidate,
    ReleaseRecord,
    TimeRange,
    TranscriptSegment,
)
from release_me.rules import RULES, RuleStatus, Thresholds

TH = Thresholds()


def _tr(a: float, b: float) -> TimeRange:
    return TimeRange(start_s=a, end_s=b)


def _logo(appearances, share=None, label="Acme") -> DetectedItem:
    return DetectedItem(label=label, finding_type=FindingType.LOGO, confidence=0.9,
                        appearances=appearances, max_frame_share=share)


def _ids(flags) -> set[str]:
    return {f.rule_id for f in flags}


# ------------------------------------------------------------------ registry


def test_every_rule_cites_a_source_and_clause() -> None:
    for rule in RULES.values():
        assert rule.source and rule.clause
        if rule.status is RuleStatus.IMPLEMENTED:
            assert not rule.clause.startswith("Pending")


def test_every_flagged_rule_id_exists() -> None:
    root = Path(__file__).resolve().parent.parent / "release_me"
    used = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "flag":
                if node.args and isinstance(node.args[0], ast.Constant):
                    used.add(node.args[0].value)
    assert used and used <= set(RULES), used - set(RULES)


# ------------------------------------------------------------------ brands


def test_mentions_match_whole_phrase_only() -> None:
    t = [TranscriptSegment(start_s=0, end_s=1, text="I love ACME products"),
         TranscriptSegment(start_s=1, end_s=2, text="acmeville is lovely")]
    assert [m.start_s for m in find_mentions("Acme", t)] == [0]


def test_quiet_background_logo_is_covered_or_cleared_but_not_called_prominent() -> None:
    _, flags = brand_prominence(_logo([_tr(0, 1)], share=0.02), [], TH, shots=1)
    assert _ids(flags) == {"BRD-01", "HSE-06"}  # well known, so covered or cleared, but not prominent


def test_closeup_linger_recurrence() -> None:
    item = _logo([_tr(0, 6), _tr(10, 11), _tr(20, 21)], share=0.25)
    attrs, flags = brand_prominence(item, [], TH, shots=3)
    assert {"BRD-02", "BRD-03", "BRD-06"} <= _ids(flags)
    assert attrs["longest_s"] == "6.0" and attrs["appearances"] == "3"


def test_spoken_and_combined_reference() -> None:
    transcript = [TranscriptSegment(start_s=30, end_s=31, text="Acme is great"),
                  TranscriptSegment(start_s=100, end_s=101, text="back to Acme")]
    _, flags = brand_prominence(_logo([_tr(29, 32)]), transcript, TH, shots=1)
    ids = _ids(flags)
    assert "BRD-04" in ids and "BRD-05" in ids
    combined = next(f for f in flags if f.rule_id == "BRD-05")
    assert "00:00:30" in combined.message and "00:01:40" not in combined.message


# ------------------------------------------------------------------ children


def _child(band=AgeBand.UNDER_16, **kw) -> PersonCandidate:
    return PersonCandidate(track_id="t", appearances=[_tr(10, 12)], age_band=band, **kw)


def test_possible_minor_logic() -> None:
    adult_release = ReleaseRecord(release_id="R1", full_name="A", age=40)
    assert is_possible_minor(_child(AgeBand.UNKNOWN), None)            # fail-safe
    assert not is_possible_minor(_child(AgeBand.UNKNOWN), adult_release)
    assert not is_possible_minor(_child(AgeBand.ADULT), None)
    assert is_possible_minor(_child(AgeBand.ADULT),
                             ReleaseRecord(release_id="R2", full_name="B", is_minor=True))


def test_child_with_consent_is_never_likely_cleared() -> None:
    release = ReleaseRecord(release_id="R1", full_name="Amy Jones", age=11, is_minor=True,
                            consent_by="parent")
    status, flags = assess_minor(_child(), release, ClearanceStatus.LIKELY_CLEARED,
                                 ProgrammeContext())
    assert status is ClearanceStatus.NEEDS_REVIEW
    assert {"CHD-01", "CHD-02", "CHD-08"} <= _ids(flags) and "CHD-03" not in _ids(flags)


def test_under_16_without_parental_consent_is_uncleared() -> None:
    release = ReleaseRecord(release_id="R1", full_name="Amy Jones", age=11, is_minor=True)
    status, flags = assess_minor(_child(), release, ClearanceStatus.LIKELY_CLEARED,
                                 ProgrammeContext())
    assert status is ClearanceStatus.UNCLEARED and "CHD-03" in _ids(flags)


def test_16_17_without_consent_is_uncleared_under_house_policy() -> None:
    # HSE-01 is stricter than BBC 9.4.4: every under-18 needs parental consent.
    release = ReleaseRecord(release_id="R1", full_name="Sam", age=17, is_minor=True)
    status, flags = assess_minor(_child(AgeBand.AGE_16_17), release,
                                 ClearanceStatus.LIKELY_CLEARED, ProgrammeContext())
    assert status is ClearanceStatus.UNCLEARED
    by_id = {f.rule_id: f for f in flags}
    assert by_id["CHD-03"].severity.value == "high" and "age 17" in by_id["CHD-03"].message
    assert by_id["CHD-01"].severity.value == "high"
    assert by_id["HSE-01"].message == "Treated as a child: release states under 18."


def test_house_policy_who_counts_as_a_child() -> None:
    adult = ReleaseRecord(release_id="R1", full_name="A", age=40)
    no_age = ReleaseRecord(release_id="R2", full_name="B")
    straddling = _child(AgeBand.ADULT, estimated_age_low=15, estimated_age_high=25)
    young = _child(AgeBand.ADULT, estimated_age_low=12, estimated_age_high=16)
    grown = _child(AgeBand.ADULT, estimated_age_low=30, estimated_age_high=40)

    assert minor_reason(_child(AgeBand.UNKNOWN), no_age) == "age not confirmed as 18 or over"
    assert minor_reason(straddling, None) == "age not confirmed as 18 or over"
    assert minor_reason(straddling, adult) is None          # paperwork resolves doubt
    assert minor_reason(young, None) == "appears clearly young"
    assert "verify age" in minor_reason(young, adult)        # appearance beats paperwork
    assert minor_reason(grown, None) is None


def test_identification_level_breach() -> None:
    release = ReleaseRecord(release_id="R1", full_name="Amy Jones", age=11, is_minor=True,
                            consent_by="parent",
                            identification_allowed=IdentificationLevel.FIRST_NAME)
    ok, ok_flags = assess_minor(_child(spoken_name="Amy"), release,
                                ClearanceStatus.LIKELY_CLEARED, ProgrammeContext())
    assert "CHD-04" not in _ids(ok_flags)
    bad, bad_flags = assess_minor(_child(on_screen_name="Amy Jones"), release,
                                  ClearanceStatus.LIKELY_CLEARED, ProgrammeContext())
    assert bad is ClearanceStatus.UNCLEARED and "CHD-04" in _ids(bad_flags)


def test_jigsaw_needs_two_kinds_of_identifier_anywhere_in_programme() -> None:
    school = DetectedItem(label="St Mark's", finding_type=FindingType.IDENTIFIER, confidence=1,
                          appearances=[_tr(300, 301)], attributes={"identifying": "school"})
    street = DetectedItem(label="High St", finding_type=FindingType.IDENTIFIER, confidence=1,
                          appearances=[_tr(1800, 1801)], attributes={"identifying": "street_sign"})
    _, one = assess_minor(_child(), None, ClearanceStatus.UNCLEARED,
                          ProgrammeContext(identifiers=[school]))
    assert "CHD-05" in _ids(one) and "CHD-06" not in _ids(one)
    _, two = assess_minor(_child(), None, ClearanceStatus.UNCLEARED,
                          ProgrammeContext(identifiers=[school, street]))
    assert "CHD-06" in _ids(two)  # school at 5 min + street at 30 min: still a jigsaw


def test_archive_overlap() -> None:
    archive = DetectedItem(label="Old photo", finding_type=FindingType.ARTWORK, confidence=1,
                           appearances=[_tr(11, 15)], attributes={"material": "archive"})
    elsewhere = archive.model_copy(update={"appearances": [_tr(50, 60)]})
    _, hit = assess_minor(_child(), None, ClearanceStatus.UNCLEARED,
                          ProgrammeContext(archive=[archive]))
    _, miss = assess_minor(_child(), None, ClearanceStatus.UNCLEARED,
                           ProgrammeContext(archive=[elsewhere]))
    assert "CHD-07" in _ids(hit) and "CHD-07" not in _ids(miss)


# ----------------------------------------------------------- Ofcom additions


def test_parallels_point_at_registered_rules() -> None:
    for rule in RULES.values():
        assert all(p in RULES and p != rule.rule_id for p in rule.parallels)


def _place(label, identifying=None, ftype=FindingType.LOCATION) -> DetectedItem:
    attrs = {"identifying": identifying} if identifying else {}
    return DetectedItem(label=label, finding_type=ftype, confidence=0.9,
                        appearances=[_tr(5, 6)], attributes=attrs)


def test_sensitive_place_flag() -> None:
    school = ProgrammeContext(identifiers=[_place("St Mark's Primary", "school",
                                                  FindingType.IDENTIFIER)])
    hospital = ProgrammeContext(locations=[_place("Royal County Hospital")])
    market = ProgrammeContext(locations=[_place("Example Market Square")])

    fl = sensitive_place_flag(school, has_consent=False)
    assert fl is not None and fl.rule_id == "OFC-8.8" and "St Mark's Primary" in fl.message
    assert sensitive_place_flag(hospital, has_consent=False) is not None
    assert sensitive_place_flag(hospital, has_consent=True) is None
    assert sensitive_place_flag(market, has_consent=False) is None
    # Whole words only: "Schooner Bay" is not a school.
    assert sensitive_place_flag(ProgrammeContext(locations=[_place("Schooner Bay")]),
                                has_consent=False) is None


def _bystander(share=0.02, secs=2.0, **kw) -> PersonCandidate:
    return PersonCandidate(track_id="t", appearances=[_tr(10, 10 + secs)],
                           age_band=AgeBand.ADULT, estimated_age_low=30,
                           estimated_age_high=45, max_frame_share=share, **kw)


def test_incidental_adult() -> None:
    street = ProgrammeContext(locations=[_place("Example Market Square")])
    school = ProgrammeContext(locations=[_place("Example High School")])
    assert "consent not normally required" in incidental_reason(_bystander(), street, TH)
    assert incidental_reason(_bystander(share=0.08), street, TH) is None     # too prominent
    assert incidental_reason(_bystander(share=None), street, TH) is None     # unmeasured
    assert incidental_reason(_bystander(secs=8.0), street, TH) is None       # too long
    assert incidental_reason(_bystander(spoken_name="Bob"), street, TH) is None
    assert incidental_reason(_bystander(), school, TH) is None               # Ofcom 8.8
    young = PersonCandidate(track_id="t", appearances=[_tr(1, 2)], age_band=AgeBand.UNKNOWN,
                            max_frame_share=0.01)
    assert incidental_reason(young, street, TH) is None                      # HSE-01 first
