"""HSE-03 triple verification (factcheck.py)."""

import pytest

from release_me.factcheck import (
    VerificationStatus,
    DEFAULT_SOURCES,
    assess_claim,
    named_in,
    not_searched,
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
    ("https://www.apply-thing.service.gov.uk/x", "GOV.UK"),
    ("https://www.english-heritage.org.uk/x", "English Heritage"),
    ("https://collection.britishmuseum.org/x", "British Museum"),
    ("https://www.nms.ac.uk/x", "National Museums Scotland"),  # named, so not merely "a university"
    ("https://www.cam.ac.uk/x", "cam.ac.uk"),
    ("https://www.maths.cam.ac.uk/x", "cam.ac.uk"),  # a department is the same university
    ("https://web.mit.edu/x", "mit.edu"),
    ("https://ac.uk/x", None),                   # the bare ending is nobody
    ("https://cam.ac.uk.example.com/x", None),
    ("https://www.fakeac.uk/x", None),
])
def test_organisation_of(url, org) -> None:
    assert organisation_of(url) == org


def test_search_domains_are_unique_and_sorted() -> None:
    domains = search_domains()
    assert domains == sorted(set(domains)) and "ons.gov.uk" in domains
    listed = [d for s in DEFAULT_SOURCES for d in s.domains]
    assert len(listed) == len(set(listed))  # no address belongs to two bodies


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


def test_three_universities_verify_but_three_departments_of_one_do_not() -> None:
    three = [_src(f"https://www.{n}.ac.uk/a") for n in ("ox", "cam", "gla")]
    assert assess_claim(CLAIM, three).status is VerificationStatus.VERIFIED
    one = [_src(f"https://www.{n}.cam.ac.uk/a") for n in ("maths", "arch", "lib")]
    assert assess_claim(CLAIM, one).status is VerificationStatus.PARTIAL


def test_any_site_can_be_a_source_so_local_facts_rest_on_local_sites() -> None:
    r = assess_claim(CLAIM, [_src("https://www.gloucestershirelive.co.uk/a"), _src("https://www.burford.gov.uk/b"),
                             _src("https://www.burfordhistory.org.uk/c")])
    assert r.status is VerificationStatus.VERIFIED and r.clearance is ClearanceStatus.LIKELY_CLEARED
    assert r.supporting == ["burford.gov.uk", "burfordhistory.org.uk", "gloucestershirelive.co.uk"]
    assert "supported by 3 independent sources. No trusted source." in r.flags[0].message and r.no_trusted_source
    assert {e.kind for e in r.evidence} == {"source_supports"}


def test_the_message_says_how_many_are_trusted() -> None:
    r = assess_claim(CLAIM, [_src("https://www.bbc.co.uk/a"), _src("https://example.org/b"),
                             _src("https://example.net/c")])
    assert "3 independent sources, 1 of them on your trusted list" in r.flags[0].message
    assert not r.no_trusted_source and "No trusted source" not in r.flags[0].message
    short = assess_claim(CLAIM, [_src("https://example.org/b")])
    assert short.status is VerificationStatus.PARTIAL and short.flags[0].message.endswith("No trusted source.")
    assert not assess_claim(CLAIM, []).no_trusted_source  # nothing at all is not the same as nothing trusted


def test_one_site_counts_once_however_many_addresses_it_has() -> None:
    r = assess_claim(CLAIM, [_src("https://example.co.uk/1"), _src("https://news.example.co.uk/2"),
                             _src("https://www.example.co.uk/3")])
    assert r.status is VerificationStatus.PARTIAL and r.supporting == ["example.co.uk"]


def test_only_one_tabloid_counts_towards_the_three() -> None:
    three = [_src("https://www.thesun.co.uk/a"), _src("https://www.dailymail.com/b"),
             _src("https://www.mirror.co.uk/c")]
    r = assess_claim(CLAIM, three)
    assert r.status is VerificationStatus.PARTIAL and r.supporting == ["thesun.co.uk"]
    assert len(r.evidence) == 3  # all are still shown to the reviewer
    mixed = assess_claim(CLAIM, [three[0], three[1], _src("https://example.org/d"), _src("https://example.net/e")])
    assert mixed.status is VerificationStatus.VERIFIED and len(mixed.supporting) == 3


@pytest.mark.parametrize("url", ["https://example.org/a", "https://www.ons.gov.uk/a"])
def test_a_source_that_does_not_settle_it_says_so(url: str) -> None:
    r = assess_claim(CLAIM, [_src(url, SourceStance.UNCLEAR)])
    assert r.status is VerificationStatus.UNVERIFIED and not r.outside_against
    assert r.evidence[0].detail.startswith("Does not say either way: ")
    assert "trusted list" not in r.evidence[0].detail


@pytest.mark.parametrize("url", ["http://example.org/a", "https://localhost/a", "https://192.168.0.1/a",
                                 "https://co.uk/a"])
def test_an_address_that_names_no_site_securely_is_not_counted(url: str) -> None:
    r = assess_claim(CLAIM, [_src(url)])
    assert r.status is VerificationStatus.UNVERIFIED and r.clearance is ClearanceStatus.UNCLEARED
    assert [e.kind for e in r.evidence] == ["unapproved_supports"]


@pytest.mark.parametrize(("url", "organisation"), [
    ("https://www.bbc.co.uk/history/a", "BBC"), ("https://www.bbc.com/news/a", "BBC"),
    ("https://www.britannica.com/place/a", "Britannica"), ("https://www.thetimes.com/a", "The Times"),
    ("https://www.theguardian.com/a", "The Guardian"), ("https://www.telegraph.co.uk/a", "The Telegraph"),
    ("https://www.independent.co.uk/a", "The Independent"), ("https://www.ft.com/a", "Financial Times"),
    ("https://www.rbst.org.uk/a", "Rare Breeds Survival Trust"),
    ("https://cotswolds-nl.org.uk/a", "Cotswolds National Landscape"),
    ("https://notbbc.co.uk/a", None), ("https://bbc.co.uk.example.com/a", None),
])
def test_the_owners_added_sources_are_approved(url: str, organisation: str | None) -> None:
    assert organisation_of(url) == organisation


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/wiki/X", "https://www.wikiwand.com/en/X", "https://wikipedia.com/wiki/X",
    "https://www.facebook.com/x", "https://www.reddit.com/r/x", "https://x.fandom.com/wiki/y",
    "https://someone.blogspot.com/x",
])
def test_wikipedia_and_places_anyone_can_post_never_back_a_fact(url: str) -> None:
    r = assess_claim(CLAIM, [_src(url)])
    assert r.status is VerificationStatus.UNVERIFIED and not r.supporting and not r.evidence
    warned = assess_claim(CLAIM, [_src(url, SourceStance.CONTRADICTS)])  # still worth a warning
    assert warned.outside_against and warned.evidence[0].kind == "unapproved_contradicts"


@pytest.mark.parametrize(("approved", "status"), [
    (0, VerificationStatus.UNVERIFIED),
    (3, VerificationStatus.VERIFIED),  # stays verified, but no longer reads as cleared
])
def test_a_disagreement_from_outside_the_list_is_always_shown(approved: int, status: VerificationStatus) -> None:
    ours = ["https://www.ons.gov.uk/1", "https://www.gov.uk/2", "https://www.nhs.uk/3"][:approved]
    r = assess_claim(CLAIM, [_src(u) for u in ours] + [_src("https://www.scarf.scot/", SourceStance.CONTRADICTS)])
    assert r.status is status and r.outside_against == ["scarf.scot"] and not r.contradicting
    assert r.clearance is not ClearanceStatus.LIKELY_CLEARED
    assert "Disagreement from outside your trusted list: scarf.scot." in r.flags[0].message
    assert r.flags[0].severity.value != "info"
    assert r.evidence[-1].kind == "unapproved_contradicts"


def test_the_link_shown_is_the_page_and_the_site_decides_approval() -> None:
    check = SourceCheck(url="https://www.ons.gov.uk/", title="ons.gov.uk", stance=SourceStance.SUPPORTS,
                        page="https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc")
    r = assess_claim(CLAIM, [check])
    assert r.supporting == ["Office for National Statistics"] and r.evidence[0].source_url == check.page


@pytest.mark.parametrize(("text", "found"), [
    ("Corinne and Kieran Slater are members of the archery club.", "Corinne Slater"),
    ("Kieran Slater\u2019s garden is half an acre.", "Kieran Slater"),
    ("KIERAN SLATER, ARCHER", "Kieran Slater"),
    ("Sean O'Brien keeps bees.", "Sean O'Brien"),
    ("Zendaya lives here.", "Zendaya"),
    ("A rose grows on the hill.", None),  # ordinary words that happen to be a name
    ("The Slater family arrived in 1850.", None),  # a surname alone is left to the extraction rules
    ("The bow is 6,000 years old.", None),
])
def test_named_in(text: str, found: str | None) -> None:
    assert named_in(text, ["Corinne Slater", "Kieran Slater", "Sean O'Brien", "Zendaya", "Rose Hill", "Jo"]) == found


def test_a_claim_naming_a_contributor_is_listed_for_the_production() -> None:
    r = not_searched(CLAIM, "Corinne Slater")
    assert r.status is VerificationStatus.UNVERIFIED and r.clearance is ClearanceStatus.NEEDS_REVIEW
    assert not r.evidence and "was not searched online" in r.flags[0].message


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
