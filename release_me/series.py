"""Series-wide brand totals: the cumulative effect (s15 15.4.2) and same-day
referral (s15 15.3.1) across every completed episode in a series."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from pydantic import BaseModel, Field

from .compliance import flag, normalise_label
from .listing import is_one_shot_wording
from .models import FindingType, Report, RuleFlag, Severity, utcnow
from .rules import Thresholds


class EpisodeRef(BaseModel):
    job_id: str
    title: str
    transmission_date: date | None = None


class SeriesBrand(BaseModel):
    label: str
    episodes: list[str]  # job ids
    appearances: int
    screen_time_s: float
    spoken_mentions: int
    by_date: dict[str, int] = Field(default_factory=dict)  # ISO date -> programmes
    flags: list[RuleFlag] = Field(default_factory=list)


class SeriesReport(BaseModel):
    series: str
    generated_at: datetime = Field(default_factory=utcnow)
    episodes: list[EpisodeRef]
    brands: list[SeriesBrand]


def _num(value: str | None) -> float:
    try:
        return float(value) if value is not None else 0.0
    except ValueError:
        return 0.0


def build_series_report(
    series: str, reports: list[Report], th: Thresholds = Thresholds()
) -> SeriesReport:
    episodes = [EpisodeRef(job_id=r.job_id, title=r.title, transmission_date=r.transmission_date)
                for r in sorted(reports, key=lambda r: (r.transmission_date or date.max, r.title))]
    totals: dict[str, dict] = {}
    for report in reports:
        seen_here: set[str] = set()
        for f in report.findings:
            if f.finding_type not in (FindingType.LOGO, FindingType.ARTWORK):
                continue
            if is_one_shot_wording(f):  # any lettering at all: far too much of it to add up
                continue
            key = normalise_label(f.label)
            t = totals.setdefault(key, {"label": f.label, "episodes": [], "appearances": 0,
                                        "screen_time_s": 0.0, "spoken_mentions": 0,
                                        "by_date": defaultdict(int)})
            t["appearances"] += int(_num(f.attributes.get("appearances")))
            t["screen_time_s"] += _num(f.attributes.get("screen_time_s"))
            t["spoken_mentions"] += int(_num(f.attributes.get("spoken_mentions")))
            if key not in seen_here:
                seen_here.add(key)
                t["episodes"].append(report.job_id)
                if report.transmission_date:
                    t["by_date"][report.transmission_date.isoformat()] += 1

    brands: list[SeriesBrand] = []
    for t in totals.values():
        flags: list[RuleFlag] = []
        if len(t["episodes"]) >= th.series_min_episodes:
            flags.append(flag("BRD-07", Severity.WARN,
                              f"Appears in {len(t['episodes'])} of {len(reports)} episodes; "
                              "consider the cumulative effect, including repeats and marketing."))
        busy = {d: n for d, n in t["by_date"].items() if n >= th.same_day_min_programmes}
        if busy:
            days = ", ".join(f"{d} ({n} programmes)" for d, n in sorted(busy.items()))
            flags.append(flag("BRD-08", Severity.HIGH,
                              f"Featured in several programmes on one day: {days}. Referral to "
                              "the output controller and Editorial Policy may be required."))
        brands.append(SeriesBrand(label=t["label"], episodes=t["episodes"],
                                  appearances=t["appearances"],
                                  screen_time_s=round(t["screen_time_s"], 1),
                                  spoken_mentions=t["spoken_mentions"],
                                  by_date=dict(t["by_date"]), flags=flags))
    brands.sort(key=lambda b: (-len(b.episodes), -b.screen_time_s, b.label))
    return SeriesReport(series=series, episodes=episodes, brands=brands)
