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

The registry below is a starting default of official and primary bodies. Each
customer should replace it with their own approved list (``sources`` argument).
"""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True)
class ApprovedSource:
    organisation: str
    domains: tuple[str, ...]  # a host matches a domain exactly or as a subdomain of it


DEFAULT_SOURCES: tuple[ApprovedSource, ...] = (
    ApprovedSource("Office for National Statistics", ("ons.gov.uk",)),
    ApprovedSource("GOV.UK", ("www.gov.uk",)),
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
)


class VerificationStatus(str, Enum):
    VERIFIED = "verified"
    PARTIAL = "partially_verified"
    DISPUTED = "disputed"
    UNVERIFIED = "unverified"
    NOT_CHECKED = "not_checked"


def search_domains(sources: tuple[ApprovedSource, ...] = DEFAULT_SOURCES) -> list[str]:
    """Domains to restrict web searches to."""
    return sorted({d for s in sources for d in s.domains})


def organisation_of(url: str, sources: tuple[ApprovedSource, ...] = DEFAULT_SOURCES) -> str | None:
    """The approved organisation that publishes ``url``, or ``None``.

    The most specific matching domain wins, so a registry can list both a parent
    domain and a separately run body beneath it.
    """
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host or urlsplit(url).scheme != "https":
        return None
    best: tuple[int, str] | None = None
    for source in sources:
        for domain in source.domains:
            if host == domain or host.endswith("." + domain):
                if best is None or len(domain) > best[0]:
                    best = (len(domain), source.organisation)
    return best[1] if best else None


@dataclass(frozen=True)
class ClaimAssessment:
    status: VerificationStatus
    clearance: ClearanceStatus
    supporting: list[str]  # distinct approved organisations
    contradicting: list[str]
    flags: list[RuleFlag]
    evidence: list[Evidence]


def not_checked(claim: Claim) -> ClaimAssessment:
    """HSE-03 for a claim found but not checked because the job budget was spent.

    The claim is still reported, so nothing is dropped without the reviewer knowing.
    """
    said = "said" if claim.origin is ClaimOrigin.SPEECH else "shown on screen"
    return ClaimAssessment(
        status=VerificationStatus.NOT_CHECKED, clearance=ClearanceStatus.UNCLEARED,
        supporting=[], contradicting=[], evidence=[],
        flags=[flag("HSE-03", Severity.HIGH,
                    f"Fact {said} was not checked: the job budget was reached. Verify manually.")],
    )


def assess_claim(
    claim: Claim,
    checks: list[SourceCheck],
    sources: tuple[ApprovedSource, ...] = DEFAULT_SOURCES,
    required: int = REQUIRED_SOURCES,
) -> ClaimAssessment:
    """Apply HSE-03 to the sources found for one claim."""
    supporting: dict[str, SourceCheck] = {}
    contradicting: dict[str, SourceCheck] = {}
    evidence: list[Evidence] = []
    for check in checks:
        org = organisation_of(check.url, sources)
        if org is None:
            evidence.append(Evidence(kind="unapproved_source",
                                     detail=f"Not counted (not an approved source): {check.title}",
                                     source_url=check.url))
            continue
        if check.stance is SourceStance.SUPPORTS:
            supporting.setdefault(org, check)
        elif check.stance is SourceStance.CONTRADICTS:
            contradicting.setdefault(org, check)
        evidence.append(Evidence(
            kind=f"source_{check.stance.value}",
            detail=f"{org}: {check.title}" + (f' ("{check.excerpt}")' if check.excerpt else ""),
            source_url=check.url,
        ))

    said = "said" if claim.origin is ClaimOrigin.SPEECH else "shown on screen"
    n = len(supporting)
    if contradicting:
        status, clearance = VerificationStatus.DISPUTED, ClearanceStatus.UNCLEARED
        msg = (f"Fact {said} is contradicted by {', '.join(sorted(contradicting))}"
               f" ({n} approved source(s) support it). Correct or remove before broadcast.")
        severity = Severity.HIGH
    elif n >= required:
        status, clearance = VerificationStatus.VERIFIED, ClearanceStatus.LIKELY_CLEARED
        msg = f"Fact {said} is supported by {n} independent approved sources."
        severity = Severity.INFO
    elif n:
        status, clearance = VerificationStatus.PARTIAL, ClearanceStatus.NEEDS_REVIEW
        msg = (f"Fact {said} is supported by only {n} of the {required} independent approved "
               "sources required. Find further sources, or record why that is not possible.")
        severity = Severity.WARN
    else:
        status, clearance = VerificationStatus.UNVERIFIED, ClearanceStatus.UNCLEARED
        msg = f"No approved source found for this fact {said}. Verify before broadcast."
        severity = Severity.HIGH
    return ClaimAssessment(status=status, clearance=clearance, supporting=sorted(supporting),
                           contradicting=sorted(contradicting),
                           flags=[flag("HSE-03", severity, msg)], evidence=evidence)
