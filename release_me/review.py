"""Human review: reviewer decisions, per-category sign-off and the audit trail.

The scan only screens. A person decides. This module records those decisions
and refuses to let a category be signed off while anything in it is still
unresolved. Every change is appended to an audit trail that is never edited.

Rules (see docs/REVIEW.md):

* Every finding falls in exactly one of six categories (``category_of``).
* A finding is *cleared* if the reviewer marked it cleared, or the scan itself
  rated it likely cleared / not required. Anything else is *unresolved*.
* A category can be signed off only when nothing in it is unresolved. An empty
  category is signed too: the reviewer confirms there is nothing to find.
* A decision that overrides the scan's own rating, or clears a finding that
  carries a high-severity rule flag, needs a written note.
* A sign-off is bound to the SHA-256 of the exact ``report.json`` it covers.
* No accounts exist yet (roadmap Phase 1), so the reviewer is a typed name and
  initials. That is recorded as such and is not proof of identity.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from datetime import datetime
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from .models import ClearanceStatus, Finding, FindingType, Report, Severity, utcnow
from .storage import JobStore

NOTE_MAX_CHARS = 2000


class Category(str, Enum):
    """The six sections a reviewer signs off. Order is the order shown."""

    LOGOS = "logos"
    PEOPLE = "people"
    CHILDREN = "children"
    ARTWORK = "artwork"
    AUDIO = "audio"
    OTHER = "other"


CATEGORY_LABELS: dict[Category, str] = {
    Category.LOGOS: "Logos",
    Category.PEOPLE: "People",
    Category.CHILDREN: "Children",
    Category.ARTWORK: "Artwork",
    Category.AUDIO: "Audio",
    Category.OTHER: "Other",
}

# Rule ids that mean "the face alone suggests an under-18" (HSE-01, CHD-01).
_CHILD_RULES = frozenset({"HSE-01", "CHD-01"})


def category_of(finding: Finding) -> Category:
    """Place a finding in exactly one category.

    A person with a possible-minor flag goes to Children, not People, so that
    nothing about a child can be signed off as part of the adult list.
    """
    kind = finding.finding_type
    if kind is FindingType.PERSON:
        if any(flag.rule_id in _CHILD_RULES for flag in finding.flags):
            return Category.CHILDREN
        return Category.PEOPLE
    return {
        FindingType.LOGO: Category.LOGOS,
        FindingType.ARTWORK: Category.ARTWORK,
        FindingType.MUSIC: Category.AUDIO,
    }.get(kind, Category.OTHER)


class Decision(str, Enum):
    CLEARED = "cleared"
    ACTION_REQUIRED = "action_required"


class Bucket(str, Enum):
    """Where a finding stands once reviewer decisions are applied."""

    ACTION_REQUIRED = "action_required"
    NEEDS_REVIEW = "needs_review"
    CLEARED = "cleared"


class ReviewError(ValueError):
    """A review action was refused. The message is safe to show the reviewer.

    ``status`` is the HTTP status the API answers with: 404 unknown finding,
    422 the request itself is incomplete, 409 it conflicts with the review's state.
    """

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def _clean_name(value: str) -> str:
    if any(not ch.isprintable() for ch in value):  # newlines, tabs, control characters
        raise ValueError("The reviewer's name contains characters that are not allowed.")
    value = " ".join(value.split())
    if not 2 <= len(value) <= 80:
        raise ValueError("Enter the reviewer's full name (2-80 characters).")
    return value


def _clean_initials(value: str) -> str:
    value = value.strip()
    if not 2 <= len(value) <= 5 or not value.isalpha():
        raise ValueError("Initials must be 2-5 letters.")
    return value.upper()


class Reviewer(BaseModel):
    """Who is acting. Typed, not authenticated, until accounts exist."""

    name: str
    initials: str

    _name = field_validator("name")(_clean_name)
    _initials = field_validator("initials")(_clean_initials)


class FindingDecision(BaseModel):
    finding_id: str
    decision: Decision
    note: str = Field(default="", max_length=NOTE_MAX_CHARS)
    reviewer: str
    initials: str
    decided_at: datetime = Field(default_factory=utcnow)


class CategorySignOff(BaseModel):
    category: Category
    reviewer: str
    initials: str
    signed_at: datetime = Field(default_factory=utcnow)
    report_sha256: str
    findings_total: int
    cleared_by_reviewer: int
    cleared_by_scan: int


class AuditEvent(BaseModel):
    at: datetime = Field(default_factory=utcnow)
    action: str  # decision | signoff | reopen
    reviewer: str
    initials: str
    target: str  # a finding id or a category
    detail: str = ""


class Review(BaseModel):
    job_id: str
    decisions: dict[str, FindingDecision] = Field(default_factory=dict)
    signoffs: dict[Category, CategorySignOff] = Field(default_factory=dict)
    audit: list[AuditEvent] = Field(default_factory=list)


class CategoryOverview(BaseModel):
    category: Category
    label: str
    total: int
    action_required: int
    needs_review: int
    cleared: int
    cleared_by_reviewer: int
    signable: bool
    signoff: CategorySignOff | None = None
    signoff_stale: bool = False  # signed against a different report.json


class ReviewOverview(BaseModel):
    report_sha256: str
    categories: list[CategoryOverview]
    total: int
    action_required: int
    needs_review: int
    cleared: int
    complete: bool  # all six categories signed against this report


class ReviewState(BaseModel):
    """Everything the report page and PDF need about the review."""

    overview: ReviewOverview
    decisions: dict[str, FindingDecision]
    audit: list[AuditEvent]
    # Per finding id, so the page never re-implements the rules:
    categories: dict[str, Category]
    buckets: dict[str, Bucket]
    clear_needs_note: list[str]  # ids whose clearing must be explained in a note


class DecisionRequest(BaseModel):
    finding_id: str
    decision: Decision
    note: str = ""
    reviewer: Reviewer


class SignOffRequest(BaseModel):
    category: Category
    confirm: bool = False
    reviewer: Reviewer


class ReopenRequest(BaseModel):
    category: Category
    reason: str = ""
    reviewer: Reviewer


def report_digest(report_path: Path) -> str:
    return hashlib.sha256(report_path.read_bytes()).hexdigest()


def bucket_of(finding: Finding, review: Review) -> Bucket:
    decided = review.decisions.get(finding.finding_id)
    if decided is not None:
        return Bucket.CLEARED if decided.decision is Decision.CLEARED else Bucket.ACTION_REQUIRED
    if finding.clearance is ClearanceStatus.UNCLEARED:
        return Bucket.ACTION_REQUIRED
    if finding.clearance is ClearanceStatus.NEEDS_REVIEW:
        return Bucket.NEEDS_REVIEW
    return Bucket.CLEARED  # likely_cleared / not_required, confirmed by the sign-off


def note_required(finding: Finding, decision: Decision) -> bool:
    if decision is Decision.ACTION_REQUIRED:
        return True
    overrides_scan = finding.clearance not in (
        ClearanceStatus.LIKELY_CLEARED, ClearanceStatus.NOT_REQUIRED)
    has_high_flag = any(flag.severity is Severity.HIGH for flag in finding.flags)
    return overrides_scan or has_high_flag


def build_overview(report: Report, review: Review, digest: str) -> ReviewOverview:
    rows: list[CategoryOverview] = []
    for category in Category:
        members = [f for f in report.findings if category_of(f) is category]
        buckets = [bucket_of(f, review) for f in members]
        action = buckets.count(Bucket.ACTION_REQUIRED)
        needs = buckets.count(Bucket.NEEDS_REVIEW)
        signoff = review.signoffs.get(category)
        rows.append(CategoryOverview(
            category=category, label=CATEGORY_LABELS[category], total=len(members),
            action_required=action, needs_review=needs, cleared=buckets.count(Bucket.CLEARED),
            cleared_by_reviewer=sum(1 for f in members if f.finding_id in review.decisions
                                    and review.decisions[f.finding_id].decision is Decision.CLEARED),
            signable=(action + needs == 0 and signoff is None),
            signoff=signoff,
            signoff_stale=bool(signoff and signoff.report_sha256 != digest),
        ))
    return ReviewOverview(
        report_sha256=digest, categories=rows,
        total=sum(r.total for r in rows),
        action_required=sum(r.action_required for r in rows),
        needs_review=sum(r.needs_review for r in rows),
        cleared=sum(r.cleared for r in rows),
        complete=all(r.signoff is not None and not r.signoff_stale for r in rows),
    )


def build_state(report: Report, review: Review, digest: str) -> ReviewState:
    return ReviewState(
        overview=build_overview(report, review, digest),
        decisions=review.decisions, audit=review.audit,
        categories={f.finding_id: category_of(f) for f in report.findings},
        buckets={f.finding_id: bucket_of(f, review) for f in report.findings},
        clear_needs_note=[f.finding_id for f in report.findings
                          if note_required(f, Decision.CLEARED)],
    )


def static_state(report: Report) -> ReviewState:
    """An empty review, for a report rendered with no store behind it (read-only)."""
    digest = hashlib.sha256(report.model_dump_json().encode("utf-8")).hexdigest()
    return build_state(report, Review(job_id=report.job_id), digest)


class ReviewStore:
    """``review.json`` per job, written atomically, changed only under a lock."""

    def __init__(self, jobs: JobStore) -> None:
        self._jobs = jobs
        self._lock = threading.Lock()

    def _path(self, job_id: str) -> Path:
        return self._jobs.job_dir(job_id) / "review.json"

    def load(self, job_id: str) -> Review:
        path = self._path(job_id)
        if not path.exists():
            return Review(job_id=job_id)
        return Review.model_validate_json(path.read_text("utf-8"))

    def _write(self, review: Review) -> None:
        path = self._path(review.job_id)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".review-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(review.model_dump_json(indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def overview(self, report: Report) -> ReviewOverview:
        digest = report_digest(self._jobs.report_path(report.job_id))
        return build_overview(report, self.load(report.job_id), digest)

    def state(self, report: Report) -> ReviewState:
        digest = report_digest(self._jobs.report_path(report.job_id))
        return build_state(report, self.load(report.job_id), digest)

    # ---- actions
    def decide(self, report: Report, finding_id: str, decision: Decision, note: str,
               reviewer: Reviewer) -> Review:
        finding = next((f for f in report.findings if f.finding_id == finding_id), None)
        if finding is None:
            raise ReviewError("That finding does not exist in this report.", status=404)
        note = note.strip()
        if len(note) > NOTE_MAX_CHARS:
            raise ReviewError(f"Notes are limited to {NOTE_MAX_CHARS} characters.", status=422)
        if note_required(finding, decision) and not note:
            raise ReviewError("A note is required for this decision.", status=422)
        category = category_of(finding)
        with self._lock:
            review = self.load(report.job_id)
            if category in review.signoffs:
                raise ReviewError(
                    f"{CATEGORY_LABELS[category]} is signed off. Re-open it before changing a decision.")
            review.decisions[finding_id] = FindingDecision(
                finding_id=finding_id, decision=decision, note=note,
                reviewer=reviewer.name, initials=reviewer.initials)
            review.audit.append(AuditEvent(
                action="decision", reviewer=reviewer.name, initials=reviewer.initials,
                target=finding_id, detail=f"{decision.value}: {note}" if note else decision.value))
            self._write(review)
            return review

    def sign_off(self, report: Report, category: Category, reviewer: Reviewer,
                 confirm: bool) -> Review:
        if not confirm:
            raise ReviewError("Tick the confirmation to sign off this category.", status=422)
        digest = report_digest(self._jobs.report_path(report.job_id))
        members = [f for f in report.findings if category_of(f) is category]
        with self._lock:
            review = self.load(report.job_id)
            if category in review.signoffs:
                raise ReviewError(f"{CATEGORY_LABELS[category]} is already signed off.")
            unresolved = sum(1 for f in members if bucket_of(f, review) is not Bucket.CLEARED)
            if unresolved:
                raise ReviewError(
                    f"{unresolved} finding(s) in {CATEGORY_LABELS[category]} are not yet cleared.")
            by_reviewer = sum(1 for f in members if f.finding_id in review.decisions)
            review.signoffs[category] = CategorySignOff(
                category=category, reviewer=reviewer.name, initials=reviewer.initials,
                report_sha256=digest, findings_total=len(members),
                cleared_by_reviewer=by_reviewer, cleared_by_scan=len(members) - by_reviewer)
            review.audit.append(AuditEvent(
                action="signoff", reviewer=reviewer.name, initials=reviewer.initials,
                target=category.value, detail=f"{len(members)} finding(s)"))
            self._write(review)
            return review

    def reopen(self, report: Report, category: Category, reason: str, reviewer: Reviewer) -> Review:
        reason = reason.strip()
        if not reason:
            raise ReviewError("Give a reason for re-opening.", status=422)
        with self._lock:
            review = self.load(report.job_id)
            if category not in review.signoffs:
                raise ReviewError(f"{CATEGORY_LABELS[category]} is not signed off.")
            del review.signoffs[category]
            review.audit.append(AuditEvent(
                action="reopen", reviewer=reviewer.name, initials=reviewer.initials,
                target=category.value, detail=reason))
            self._write(review)
            return review
