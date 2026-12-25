"""Fact verification: who counts as an approved source, and when a claim is verified.

House policy HSE-03: "Anything that isa verbal fact said by someone or written
fact shown, needs triple verification from authorised sources where possible."

* A claim is **verified** when at least three *independent* approved sources
  support it and none contradicts it.
* Independence is counted by **organisation**, not web address: two pages of the
  same body (``www.nhs.uk`` and ``digital.nhs.uk``) are one source.
* Any approved source that contradicts the claim makes it **disputed**,
  whatever the others say.
* Sources outside the approved list are kept as context for the reviewer but
  never counted.

The registry below is a starting default: official and primary bodies, heritage
bodies, museums, universities, and the broadcaster, reference work and national
newspapers the product owner added. Wikipedia is never used as support. Each customer should replace it with their own
approved list (``sources`` argument). Every named address was checked against the
body's own site or a search listing (December 2026). Under ``ac.uk`` registration
is restricted by Jisc (https://www.jisc.ac.uk/domain-registry) and under ``edu``
by EDUCAUSE (https://www.educause.edu/edu-domain-administration). ``service.gov.uk``
is kept for government services
(https://www.gov.uk/service-manual/technology/get-a-domain-name).

A source outside the list never counts towards verification, but when one disagrees
the reviewer is told.

A claim that names a contributor is not searched for at all (``named_in``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from urllib.parse import urlsplit

from .compliance import flag
from .models import (
    Claim,
    ClaimOrigin,
    ClearanceStatus,
    Evidence,
    RuleFlag,
    Severity,
    SourceCheck,
    SourceStance,
)

REQUIRED_SOURCES = 3  # HSE-03 "triple verification"
# The owner's choice: Wikipedia, and sites that copy it, never back a fact, even as an indication.
BARRED_DOMAINS = ("wikipedia.org", "wikipedia.com", "wikiwand.com")


@dataclass(frozen=True)
class ApprovedSource:
    organisation: str
    domains: tuple[str, ...]  # a host matches a domain exactly or as a subdomain of it
    # For a shared ending such as ``ac.uk``: each name under it is a body of its own, so that three
    # universities are three sources and two departments of one are one.
    each_member: bool = False


DEFAULT_SOURCES: tuple[ApprovedSource, ...] = (
    ApprovedSource("Office for National Statistics", ("ons.gov.uk",)),
    ApprovedSource("GOV.UK", ("www.gov.uk", "service.gov.uk")),
    ApprovedSource("legislation.gov.uk (The National Archives)", ("legislation.gov.uk",)),
    ApprovedSource("The National Archives", ("nationalarchives.gov.uk",)),
    ApprovedSource("UK Parliament", ("parliament.uk",)),
    ApprovedSource("NHS", ("nhs.uk",)),
    ApprovedSource("Met Office", ("metoffice.gov.uk",)),
    ApprovedSource("Bank of England", ("bankofengland.co.uk",)),
    ApprovedSource("Historic England", ("historicengland.org.uk",)),
    ApprovedSource("Companies House", ("company-information.service.gov.uk",)),
    ApprovedSource("Electoral Commission", ("electoralcommission.org.uk",)),
    ApprovedSource("World Health Organization", ("who.int",)),
    ApprovedSource("United Nations", ("un.org",)),
    ApprovedSource("European Union", ("europa.eu",)),
    ApprovedSource("OECD", ("oecd.org",)),
    ApprovedSource("World Bank", ("worldbank.org",)),
    # Heritage bodies
    ApprovedSource("English Heritage", ("english-heritage.org.uk",)),
    ApprovedSource("National Trust", ("nationaltrust.org.uk",)),
    ApprovedSource("National Trust for Scotland", ("nts.org.uk",)),
    ApprovedSource("Historic Environment Scotland", ("historicenvironment.scot",)),
    ApprovedSource("Cadw", ("cadw.gov.wales",)),
    ApprovedSource("Department for Communities (Northern Ireland)", ("communities-ni.gov.uk",)),
    # Museums
    ApprovedSource("British Museum", ("britishmuseum.org",)),
    ApprovedSource("Science Museum Group", ("sciencemuseumgroup.org.uk",)),
    ApprovedSource("Imperial War Museums", ("iwm.org.uk",)),
    ApprovedSource("Royal Museums Greenwich", ("rmg.co.uk",)),
    ApprovedSource("Tate", ("tate.org.uk",)),
    ApprovedSource("National Gallery", ("nationalgallery.org.uk",)),
    ApprovedSource("National Portrait Gallery", ("npg.org.uk",)),
    ApprovedSource("National Museums Liverpool", ("liverpoolmuseums.org.uk",)),
    ApprovedSource("Amgueddfa Cymru - Museum Wales", ("museum.wales",)),
    ApprovedSource("National Museums NI", ("nationalmuseumsni.org", "nmni.com")),
    ApprovedSource("National Museums Scotland", ("nms.ac.uk",)),
    ApprovedSource("Natural History Museum", ("nhm.ac.uk",)),
    ApprovedSource("Victoria and Albert Museum", ("vam.ac.uk",)),
    ApprovedSource("Yorkshire Museum", ("yorkshiremuseum.org.uk",)),
    # Specialist bodies, broadcasters, reference and national newspapers, added by the owner
    ApprovedSource("Cotswolds National Landscape", ("cotswolds-nl.org.uk",)),
    ApprovedSource("Rare Breeds Survival Trust", ("rbst.org.uk",)),
    ApprovedSource("BBC", ("bbc.co.uk", "bbc.com")),
    ApprovedSource("Britannica", ("britannica.com",)),
    ApprovedSource("The Times", ("thetimes.com", "thetimes.co.uk")),
    ApprovedSource("The Guardian", ("theguardian.com",)),
    ApprovedSource("The Telegraph", ("telegraph.co.uk",)),
    ApprovedSource("The Independent", ("independent.co.uk",)),
    ApprovedSource("Financial Times", ("ft.com",)),
    # Universities and research bodies
    ApprovedSource("University or research body", ("ac.uk", "edu"), each_member=True),
)


class VerificationStatus(str, Enum):
    VERIFIED = "verified"
    PARTIAL = "partially_verified"
    DISPUTED = "disputed"
    UNVERIFIED = "unverified"


def search_domains(sources: tuple[ApprovedSource, ...] = DEFAULT_SOURCES) -> list[str]:
    """Domains to restrict web searches to."""
    return sorted({d for s in sources for d in s.domains})


def organisation_of(url: str, sources: tuple[ApprovedSource, ...] = DEFAULT_SOURCES) -> str | None:
    """The approved organisation that publishes ``url``, or ``None``.

    The most specific matching domain wins, so a registry can list both a parent
    domain and a separately run body beneath it. Under an ``each_member`` domain
    the organisation is the name directly beneath it (``cam.ac.uk``).
    """
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host or urlsplit(url).scheme != "https":
        return None
    best: tuple[int, str] | None = None
    for source in sources:
        for domain in source.domains:
            below = host.endswith("." + domain)
            if not below and (host != domain or source.each_member):  # the bare ending is nobody
                continue
            if best is None or len(domain) > best[0]:
                name = f"{host[:-len(domain) - 1].rsplit('.', 1)[-1]}.{domain}" if source.each_member else None
                best = (len(domain), name or source.organisation)
    return best[1] if best else None


def named_in(text: str, names: Iterable[str]) -> str | None:
    """The first of ``names`` that ``text`` mentions, or ``None``.

    A name counts when its first and last words both appear with capitals, so "Ann and Ben Cole" mentions
    "Ann Cole" but "a rose on the hill" does not mention "Rose Hill". A one-word name needs three letters.
    """
    capitals = {w.casefold() for w in re.findall(r"[\w-]+", text) if w[0].isupper()}
    for name in names:
        parts = [p.casefold() for p in re.findall(r"[\w-]+", name)]
        if parts and len(max(parts, key=len)) > 2 and {parts[0], parts[-1]} <= capitals:
            return name
    return None


@dataclass(frozen=True)
class ClaimAssessment:
    status: VerificationStatus
    clearance: ClearanceStatus
    supporting: list[str]  # distinct approved organisations
    contradicting: list[str]
    flags: list[RuleFlag]
    evidence: list[Evidence]
    outside_against: list[str] = field(default_factory=list)  # sites off the approved list that disagree
    outside_for: list[str] = field(default_factory=list)  # and that agree: indicative only, never counted


def _barred(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in BARRED_DOMAINS)


def not_searched(claim: Claim, name: str) -> ClaimAssessment:
    """A claim that names a contributor: it stays on the report, but their name is never put into a search."""
    kind = "spoken" if claim.origin is ClaimOrigin.SPEECH else "on-screen"
    return ClaimAssessment(
        status=VerificationStatus.UNVERIFIED, clearance=ClearanceStatus.NEEDS_REVIEW, supporting=[],
        contradicting=[], evidence=[],
        flags=[flag("HSE-03", Severity.WARN,
                    f"This {kind} fact names a contributor ({name}), so it was not searched online. "
                    "The production should confirm it.")])


def assess_claim(
    claim: Claim,
    checks: list[SourceCheck],
    sources: tuple[ApprovedSource, ...] = DEFAULT_SOURCES,
    required: int = REQUIRED_SOURCES,
) -> ClaimAssessment:
    """Apply HSE-03 to the sources found for one claim."""
    supporting: dict[str, SourceCheck] = {}
    contradicting: dict[str, SourceCheck] = {}
    outside: set[str] = set()
    agreeing: set[str] = set()
    evidence: list[Evidence] = []
    for check in checks:
        if check.stance is not SourceStance.CONTRADICTS and _barred(check.url):
            continue  # a disagreement is still shown: it is a warning, not support
        org = organisation_of(check.url, sources)
        said_there = f' ("{check.excerpt}")' if check.excerpt else ""
        link = check.page or check.url
        if org is None:
            site = (urlsplit(check.url).hostname or check.url).removeprefix("www.")
            if check.stance is SourceStance.CONTRADICTS:
                outside.add(site)
            elif check.stance is SourceStance.SUPPORTS:
                agreeing.add(site)
            evidence.append(Evidence(kind=f"unapproved_{check.stance.value}",
                                     detail=f"Not on your approved list, so not counted: {check.title}{said_there}",
                                     source_url=link))
            continue
        if check.stance is SourceStance.SUPPORTS:
            supporting.setdefault(org, check)
        elif check.stance is SourceStance.CONTRADICTS:
            contradicting.setdefault(org, check)
        evidence.append(Evidence(
            kind=f"source_{check.stance.value}",
            detail=f"{org}: {check.title}{said_there}",
            source_url=link,
        ))

    kind = "spoken" if claim.origin is ClaimOrigin.SPEECH else "on-screen"
    n = len(supporting)
    if contradicting:
        status, clearance = VerificationStatus.DISPUTED, ClearanceStatus.UNCLEARED
        msg = (f"This {kind} fact is contradicted by {', '.join(sorted(contradicting))}"
               f" ({n} approved source(s) support it). Correct or remove before broadcast.")
        severity = Severity.HIGH
    elif n >= required:
        status, clearance = VerificationStatus.VERIFIED, ClearanceStatus.LIKELY_CLEARED
        msg = f"This {kind} fact is supported by {n} independent approved sources."
        severity = Severity.INFO
    elif n:
        status, clearance = VerificationStatus.PARTIAL, ClearanceStatus.NEEDS_REVIEW
        msg = (f"This {kind} fact is supported by only {n} of the {required} independent approved "
               "sources required. Find further sources, or record why that is not possible.")
        severity = Severity.WARN
    else:
        status, clearance = VerificationStatus.UNVERIFIED, ClearanceStatus.UNCLEARED
        msg = f"No approved source found for this {kind} fact. Verify before broadcast."
        if agreeing:
            msg += f" Indicative only: agreement from outside your approved list ({', '.join(sorted(agreeing))})."
        severity = Severity.HIGH
    if outside:
        msg += f" Disagreement from outside your approved list: {', '.join(sorted(outside))}. Check it."
        if status is VerificationStatus.VERIFIED:  # still verified, but a person should look
            clearance, severity = ClearanceStatus.NEEDS_REVIEW, Severity.WARN
    return ClaimAssessment(status=status, clearance=clearance, supporting=sorted(supporting),
                           contradicting=sorted(contradicting),
                           flags=[flag("HSE-03", severity, msg)], evidence=evidence,
                           outside_against=sorted(outside), outside_for=sorted(agreeing))
