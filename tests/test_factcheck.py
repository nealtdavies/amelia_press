"""HSE-03 triple verification (factcheck.py)."""

import pytest

from release_me.factcheck import (
    VerificationStatus,
    assess_claim,
    organisation_of,
    search_domains,
)
from release_me.models import Claim, ClaimOrigin, ClearanceStatus, SourceCheck, SourceStance

CLAIM = Claim(claim_id="C1", text="X happened in 1250.", origin=ClaimOrigin.SPEECH,
              start_s=1, end_s=2)


def _src(url, stance=SourceStance.SUPPORTS) -> SourceCheck:
    return SourceCheck(url=url, title="t", stance=stance)


@pytest.mark.parametrize(("url", "org"), [
    ("https://www.ons.gov.uk/a", "Office for National Statistics"),
    ("https://ons.gov.uk/a", "Office for National Statistics"),
    ("https://www.gov.uk/a", "GOV.UK"),
    ("https://digital.nhs.uk/a", "NHS"),
    ("https://evilons.gov.uk/a", None),          # look-alike, not a subdomain
    ("https://ons.gov.uk.example.com/a", None),  # approved name as a prefix only
    ("http://www.ons.gov.uk/a", None),           # HTTPS only
    ("https://en.wikipedia.org/wiki/X", None),   # not an approved source
])
def test_organisation_of(url, org) -> None:
    assert organisation_of(url) == org


def test_search_domains_are_unique_and_sorted() -> None:
    domains = search_domains()
    assert domains == sorted(set(domains)) and "ons.gov.uk" in domains


def test_three_independent_bodies_verify() -> None:
    r = assess_claim(CLAIM, [_src("https://www.ons.gov.uk/1"), _src("https://www.gov.uk/2"),
                             _src("https://historicengland.org.uk/3")])
    assert r.status is VerificationStatus.VERIFIED
    assert r.clearance is ClearanceStatus.LIKELY_CLEARED
    assert r.flags[0].rule_id == "HSE-03" and r.flags[0].severity.value == "info"


def test_same_organisation_counts_once() -> None:
    r = assess_claim(CLAIM, [_src("https://www.nhs.uk/1"), _src("https://digital.nhs.uk/2"),
                             _src("https://www.nhs.uk/3")])
    assert r.status is VerificationStatus.PARTIAL and r.supporting == ["NHS"]
    assert "only 1 of the 3" in r.flags[0].message


def test_unapproved_sources_are_listed_but_not_counted() -> None:
    r = assess_claim(CLAIM, [_src("https://en.wikipedia.org/wiki/X"),
                             _src("https://example.com/x")])
    assert r.status is VerificationStatus.UNVERIFIED
    assert r.clearance is ClearanceStatus.UNCLEARED
    assert [e.kind for e in r.evidence] == ["unapproved_source", "unapproved_source"]


def test_any_contradiction_disputes() -> None:
    r = assess_claim(CLAIM, [_src("https://www.ons.gov.uk/1", SourceStance.CONTRADICTS),
                             _src("https://www.gov.uk/2"), _src("https://www.nhs.uk/3"),
                             _src("https://historicengland.org.uk/4")])
    assert r.status is VerificationStatus.DISPUTED
    assert r.clearance is ClearanceStatus.UNCLEARED
    assert r.contradicting == ["Office for National Statistics"]
    assert r.flags[0].severity.value == "high"


def test_unclear_sources_do_not_count() -> None:
    r = assess_claim(CLAIM, [_src("https://www.ons.gov.uk/1", SourceStance.UNCLEAR)])
    assert r.status is VerificationStatus.UNVERIFIED
