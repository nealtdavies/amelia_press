from datetime import date

from release_me.models import (
    ClearanceStatus,
    Finding,
    FindingType,
    MediaInfo,
    Report,
    TimeRange,
)
from release_me.series import build_series_report


def _report(job: str, tx: date | None, brands: dict[str, int]) -> Report:
    findings = [
        Finding(finding_id=f"L{i}", finding_type=FindingType.LOGO, label=label, confidence=0.9,
                clearance=ClearanceStatus.NEEDS_REVIEW,
                appearances=[TimeRange(start_s=0, end_s=1)] * n,
                attributes={"appearances": str(n), "screen_time_s": f"{n * 2.0}",
                            "spoken_mentions": "1"})
        for i, (label, n) in enumerate(brands.items())
    ]
    return Report(job_id=job, title=job, media=MediaInfo(duration_s=60, has_audio=True),
                  provider_set="mock", findings=findings, series="S", transmission_date=tx)


def test_series_totals_and_flags() -> None:
    d1, d2 = date(2027, 1, 4), date(2027, 1, 5)
    reports = [_report("e1", d1, {"Acme": 2, "Zed": 1}),
               _report("e2", d1, {"ACME": 3}),          # same brand, different case
               _report("e3", d2, {"Acme": 1})]
    s = build_series_report("S", reports)
    acme = next(b for b in s.brands if b.label.lower() == "acme")
    assert len(acme.episodes) == 3 and acme.appearances == 6
    assert acme.screen_time_s == 12.0 and acme.spoken_mentions == 3
    assert acme.by_date == {"2027-01-04": 2, "2027-01-05": 1}
    assert {f.rule_id for f in acme.flags} == {"BRD-07", "BRD-08"}
    zed = next(b for b in s.brands if b.label == "Zed")
    assert zed.flags == []
    assert s.brands[0] is acme  # most widespread first
