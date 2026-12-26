"""Human review: reviewer decisions, per-category sign-off and the audit trail.

The scan only screens. A person decides. This module records those decisions
and refuses to let a category be signed off while anything in it is still
unresolved. Every change is appended to an audit trail that is never edited.

Rules (see docs/REVIEW.md):

* Every finding falls in exactly one of seven categories (``category_of``).
* A finding is *cleared* if the reviewer marked it cleared, or the scan itself
  rated it likely cleared / not required. Anything else is *unresolved*.
* A category can be signed off only when nothing in it is unresolved. An empty
  category is signed too: the reviewer confirms there is nothing to find.
* A decision that overrides the scan's own rating, or clears a finding that
  carries a high-severity rule flag, needs a written note.
* A sign-off is bound to the SHA-256 of the exact ``report.json`` it covers.
* It is also bound to the list of findings shown. If the project's scan settings
  change that list, the category has to be signed again.
* The reviewer's name and account come from the sign-in. Only the initials are typed.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from .listing import ScanLevels, apply_levels
from .merging import apply_merges, combine, is_person
from .models import ClearanceStatus, Finding, FindingType, ReleaseRecord, Report, Severity, utcnow
from .naming import GROUPED, NamedPerson, apply_names, clears, name_finding
from .storage import REVIEW_FILE, JobStore

NOTE_MAX_CHARS = 2000
MAX_DECIDED_TOGETHER = 10_000  # far above any programme's list; only there to refuse nonsense


class Category(str, Enum):
    """The eight sections a reviewer signs off. Order is the order shown."""

    PEOPLE = "people"
    CHILDREN = "children"
    LOGOS = "logos"
    UNIDENTIFIED = "unidentified"
    ARTWORK = "artwork"
    PLACES = "places"
    AUDIO = "audio"
    FACTS = "facts"


CATEGORY_LABELS: dict[Category, str] = {
    Category.PEOPLE: "People",
    Category.CHILDREN: "Children",
    Category.LOGOS: "Logos",
    Category.UNIDENTIFIED: "Unidentified logos",
    Category.ARTWORK: "Artwork",
    Category.PLACES: "Places",
    Category.AUDIO: "Music",
    Category.FACTS: "Facts",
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
    if kind is FindingType.LOGO and (finding.attributes.get("brand_kind") == "unidentified"
                                     or "grouped" in finding.attributes):
        return Category.UNIDENTIFIED
    return {
        FindingType.LOGO: Category.LOGOS,
        FindingType.ARTWORK: Category.ARTWORK,
        FindingType.LOCATION: Category.PLACES,
        FindingType.MUSIC: Category.AUDIO,
        FindingType.FACT: Category.FACTS,
    }[kind]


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


class ReviewerInput(BaseModel):
    """What the page sends. The initials are typed for each sign-off; the name counts only when nobody is signed in
    (development), otherwise it comes from the account."""

    name: str = "Reviewer"
    initials: str

    _name = field_validator("name")(_clean_name)
    _initials = field_validator("initials")(_clean_initials)


class Reviewer(ReviewerInput):
    """Who is acting. ``user_id`` is the signed-in account, set by the server and never taken from the page."""

    name: str
    user_id: str | None = None


class FindingDecision(BaseModel):
    finding_id: str
    decision: Decision
    note: str = Field(default="", max_length=NOTE_MAX_CHARS)
    reviewer: str
    initials: str
    user_id: str | None = None
    decided_at: datetime = Field(default_factory=utcnow)


class CategorySignOff(BaseModel):
    category: Category
    reviewer: str
    initials: str
    user_id: str | None = None
    signed_at: datetime = Field(default_factory=utcnow)
    report_sha256: str
    listed_sha256: str | None = None  # which findings were listed when it was signed
    findings_total: int
    cleared_by_reviewer: int
    cleared_by_scan: int


class AuditEvent(BaseModel):
    at: datetime = Field(default_factory=utcnow)
    action: str  # decision | signoff | reopen | merge | unmerge | name | unname
    reviewer: str
    initials: str
    user_id: str | None = None
    target: str  # a finding id or a category
    detail: str = ""


class Review(BaseModel):
    job_id: str
    decisions: dict[str, FindingDecision] = Field(default_factory=dict)
    signoffs: dict[Category, CategorySignOff] = Field(default_factory=dict)
    audit: list[AuditEvent] = Field(default_factory=list)
    # absorbed finding id -> the finding id that survives (flat; see merging.py)
    merges: dict[str, str] = Field(default_factory=dict)
    names: dict[str, NamedPerson] = Field(default_factory=dict)  # finding id -> who the reviewer said it is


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
    signoff_stale: bool = False  # signed against a different report, or a different list of findings


class ReviewOverview(BaseModel):
    report_sha256: str
    categories: list[CategoryOverview]
    total: int
    action_required: int
    needs_review: int
    cleared: int
    complete: bool  # every category signed against this report


class ReviewState(BaseModel):
    """Everything the report page and PDF need about the review."""

    overview: ReviewOverview
    decisions: dict[str, FindingDecision]
    audit: list[AuditEvent]
    merges: dict[str, str] = Field(default_factory=dict)  # absorbed id -> surviving id
    # Per finding id, so the page never re-implements the rules:
    categories: dict[str, Category]
    buckets: dict[str, Bucket]
    clear_needs_note: list[str]  # ids whose clearing must be explained in a note


class DecisionRequest(BaseModel):
    finding_ids: list[str] = Field(min_length=1, max_length=MAX_DECIDED_TOGETHER)
    decision: Decision
    note: str = ""
    reviewer: ReviewerInput


class SignOffRequest(BaseModel):
    category: Category
    confirm: bool = False
    reviewer: ReviewerInput


class MergeRequest(BaseModel):
    keep_id: str
    absorb_id: str
    reason: str = ""
    reviewer: ReviewerInput


class UnmergeRequest(BaseModel):
    finding_id: str  # the id that was absorbed
    reason: str = ""
    reviewer: ReviewerInput


class NameRequest(BaseModel):
    """These people are one person, and this is who it is."""

    finding_ids: list[str] = Field(min_length=1, max_length=MAX_DECIDED_TOGETHER)
    release_id: str
    reviewer: ReviewerInput


class UnnameRequest(BaseModel):
    finding_id: str
    reviewer: ReviewerInput


class ReopenRequest(BaseModel):
    category: Category
    reason: str = ""
    reviewer: ReviewerInput


def report_digest(report_path: Path) -> str:
    return hashlib.sha256(report_path.read_bytes()).hexdigest()


def _listed_digest(members: list[Finding]) -> str:
    return hashlib.sha256("\n".join(sorted(f.finding_id for f in members)).encode()).hexdigest()


def _is_stale(signoff: CategorySignOff, members: list[Finding], digest: str) -> bool:
    return signoff.report_sha256 != digest or signoff.listed_sha256 not in (None, _listed_digest(members))


def bucket_of(finding: Finding, review: Review) -> Bucket:
    """Only a person can say something needs action. Until then, whatever the scan did not clear is to be checked."""
    decided = review.decisions.get(finding.finding_id)
    if decided is not None:
        return Bucket.CLEARED if decided.decision is Decision.CLEARED else Bucket.ACTION_REQUIRED
    if finding.clearance in (ClearanceStatus.UNCLEARED, ClearanceStatus.NEEDS_REVIEW):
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
            signoff_stale=signoff is not None and _is_stale(signoff, members, digest),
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
        decisions=review.decisions, audit=review.audit, merges=review.merges,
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

    def __init__(self, jobs: JobStore, levels_of: Callable[[str], ScanLevels] = lambda job_id: ScanLevels()) -> None:
        """``levels_of`` gives the scan settings of the project a job belongs to."""
        self._jobs = jobs
        self._levels_of = levels_of
        self._lock = threading.Lock()

    def _path(self, job_id: str) -> Path:
        return self._jobs.job_dir(job_id) / REVIEW_FILE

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

    def _view(self, report: Report, review: Review) -> Report:
        seen = apply_names(apply_merges(report, review.merges), review.names)
        return apply_levels(seen, self._levels_of(report.job_id), {*review.decisions, *review.names})

    def effective(self, report: Report) -> Report:
        """``report`` as the reviewer sees it: with their merges, and listing what the project asks for."""
        return self._view(report, self.load(report.job_id))

    def overview(self, report: Report) -> ReviewOverview:
        digest = report_digest(self._jobs.report_path(report.job_id))
        review = self.load(report.job_id)
        return build_overview(self._view(report, review), review, digest)

    def state(self, report: Report) -> ReviewState:
        digest = report_digest(self._jobs.report_path(report.job_id))
        review = self.load(report.job_id)
        return build_state(self._view(report, review), review, digest)

    # ---- actions
    def decide(self, report: Report, finding_id: str, decision: Decision, note: str,
               reviewer: Reviewer) -> Review:
        return self.decide_together(report, [finding_id], decision, note, reviewer)

    def decide_together(self, report: Report, finding_ids: list[str], decision: Decision, note: str,
                        reviewer: Reviewer) -> Review:
        """One decision, with one note, on several findings. If any of them cannot take it, none is changed."""
        note = note.strip()
        wanted = list(dict.fromkeys(finding_ids))
        if len(note) > NOTE_MAX_CHARS:
            raise ReviewError(f"Notes are limited to {NOTE_MAX_CHARS} characters.", status=422)
        with self._lock:
            review = self.load(report.job_id)
            listed = {f.finding_id: f for f in self._view(report, review).findings}
            for finding_id in wanted:
                finding = listed.get(finding_id)
                if finding is None:
                    raise ReviewError("That finding does not exist in this report.", status=404)
                if note_required(finding, decision) and not note:
                    raise ReviewError("A note is required for this decision.", status=422)
                category = category_of(finding)
                if category in review.signoffs:
                    raise ReviewError(
                        f"{CATEGORY_LABELS[category]} is signed off. Re-open it before changing a decision.")
                review.decisions[finding_id] = FindingDecision(
                    finding_id=finding_id, decision=decision, note=note,
                    reviewer=reviewer.name, initials=reviewer.initials,
                    user_id=reviewer.user_id)
            review.audit.append(AuditEvent(
                action="decision", reviewer=reviewer.name, initials=reviewer.initials,
                user_id=reviewer.user_id,
                target=", ".join(wanted), detail=f"{decision.value}: {note}" if note else decision.value))
            self._write(review)
            return review

    def sign_off(self, report: Report, category: Category, reviewer: Reviewer,
                 confirm: bool) -> Review:
        if not confirm:
            raise ReviewError("Tick the confirmation to sign off this category.", status=422)
        digest = report_digest(self._jobs.report_path(report.job_id))
        with self._lock:
            review = self.load(report.job_id)
            members = [f for f in self._view(report, review).findings if category_of(f) is category]
            if category in review.signoffs:
                raise ReviewError(f"{CATEGORY_LABELS[category]} is already signed off.")
            unresolved = sum(1 for f in members if bucket_of(f, review) is not Bucket.CLEARED)
            if unresolved:
                raise ReviewError(
                    f"{unresolved} finding(s) in {CATEGORY_LABELS[category]} are not yet cleared.")
            by_reviewer = sum(1 for f in members if f.finding_id in review.decisions)
            review.signoffs[category] = CategorySignOff(
                category=category, reviewer=reviewer.name, initials=reviewer.initials,
                user_id=reviewer.user_id,
                report_sha256=digest, listed_sha256=_listed_digest(members), findings_total=len(members),
                cleared_by_reviewer=by_reviewer, cleared_by_scan=len(members) - by_reviewer)
            review.audit.append(AuditEvent(
                action="signoff", reviewer=reviewer.name, initials=reviewer.initials,
                user_id=reviewer.user_id,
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
                user_id=reviewer.user_id,
                target=category.value, detail=reason))
            self._write(review)
            return review

    def merge(self, report: Report, keep_id: str, absorb_id: str, reason: str,
              reviewer: Reviewer) -> Review:
        """Record that two people findings are one person. Reversible; clears both decisions."""
        reason = reason.strip()
        if not reason:
            raise ReviewError("Give a reason for treating these as one person.", status=422)
        if len(reason) > NOTE_MAX_CHARS:
            raise ReviewError(f"Reasons are limited to {NOTE_MAX_CHARS} characters.", status=422)
        if keep_id == absorb_id:
            raise ReviewError("Choose two different findings.", status=422)
        with self._lock:
            review = self.load(report.job_id)
            self._merge(report, review, keep_id, absorb_id, reason, reviewer)
            self._write(review)
            return review

    def _people(self, report: Report, review: Review) -> dict[str, Finding]:
        """Everything found, with merges and names, whatever the scan settings list."""
        return {f.finding_id: f for f in apply_names(apply_merges(report, review.merges), review.names).findings}

    def _merge(self, report: Report, review: Review, keep_id: str, absorb_id: str, reason: str,
               reviewer: Reviewer) -> None:
        """Change ``review`` (not yet saved) so that ``keep_id`` stands for both."""
        current = self._people(report, review)
        keep, absorb = current.get(keep_id), current.get(absorb_id)
        if keep is None or absorb is None:
            raise ReviewError("One of those findings does not exist, or has already been "
                              "merged into another.", status=404)
        if not (is_person(keep) and is_person(absorb)):
            raise ReviewError("Only people can be merged.", status=422)
        kept_name, other_name = review.names.get(keep_id), review.names.get(absorb_id)
        if kept_name and other_name and kept_name.release.release_id != other_name.release.release_id:
            raise ReviewError(f"These have been named as {kept_name.release.full_name} and "
                              f"{other_name.release.full_name}. Take one of the names off first.")
        for category in {category_of(keep), category_of(absorb), category_of(combine(keep, absorb))}:
            if category in review.signoffs:
                raise ReviewError(f"{CATEGORY_LABELS[category]} is signed off. "
                                  "Re-open it before merging.")
        for earlier, target in list(review.merges.items()):
            if target == absorb_id:
                review.merges[earlier] = keep_id  # keep the mapping flat
        review.merges[absorb_id] = keep_id
        name = review.names.pop(absorb_id, None)
        if name is not None:
            review.names.setdefault(keep_id, name)
        for finding_id in (keep_id, absorb_id):
            review.decisions.pop(finding_id, None)  # a new person needs a fresh decision
        review.audit.append(AuditEvent(
            action="merge", reviewer=reviewer.name, initials=reviewer.initials,
            user_id=reviewer.user_id,
            target=keep_id, detail=f"absorbed {absorb_id}: {reason}"))

    def name(self, report: Report, finding_ids: list[str], release: ReleaseRecord, reviewer: Reviewer) -> str:
        """Say who a person is, from the production's own releases. Returns the id that now stands for them.

        Several findings given the same name are one person, so they are joined, and so is anyone the reviewer gave
        this name before. A signed release then clears them, unless their age is still in question.
        """
        wanted = list(dict.fromkeys(finding_ids))
        with self._lock:
            review = self.load(report.job_id)
            current = self._people(report, review)
            for finding_id in wanted:
                finding = current.get(finding_id)
                if finding is None:
                    raise ReviewError("That finding does not exist in this report.", status=404)
                if not is_person(finding) or finding.attributes.get(GROUPED, "1") != "1":
                    raise ReviewError("Only one person at a time can be given a name.", status=422)
            named = NamedPerson(release=release, reviewer=reviewer.name, initials=reviewer.initials,
                                user_id=reviewer.user_id)
            same = [i for i, n in review.names.items() if n.release.release_id == release.release_id]
            keep_id, *others = dict.fromkeys([*same, *wanted])
            for finding_id in (keep_id, *others):
                review.names.pop(finding_id, None)  # the new name replaces an earlier one
            for finding_id in others:
                self._merge(report, review, keep_id, finding_id, f"Both named {release.full_name}", reviewer)
            before = self._people(report, review)[keep_id]
            for category in {category_of(before), category_of(name_finding(before, named)),
                             *(category_of(current[i]) for i in wanted)}:
                if category in review.signoffs:
                    raise ReviewError(f"{CATEGORY_LABELS[category]} is signed off. Re-open it before naming anyone.")
            review.names[keep_id] = named
            review.decisions.pop(keep_id, None)
            review.audit.append(AuditEvent(
                action="name", reviewer=reviewer.name, initials=reviewer.initials, user_id=reviewer.user_id,
                target=keep_id, detail=f"{release.full_name} ({release.release_id})"))
            if clears(before, release):
                note = f"Signed release held for {release.full_name}"
                review.decisions[keep_id] = FindingDecision(
                    finding_id=keep_id, decision=Decision.CLEARED, note=note, reviewer=reviewer.name,
                    initials=reviewer.initials, user_id=reviewer.user_id)
                review.audit.append(AuditEvent(
                    action="decision", reviewer=reviewer.name, initials=reviewer.initials, user_id=reviewer.user_id,
                    target=keep_id, detail=f"{Decision.CLEARED.value}: {note}"))
            self._write(review)
            return keep_id

    def unname(self, report: Report, finding_id: str, reviewer: Reviewer) -> Review:
        """Take a name off again. The person needs a fresh decision."""
        with self._lock:
            review = self.load(report.job_id)
            named = review.names.get(finding_id)
            if named is None:
                raise ReviewError("Nobody has given this person a name.", status=404)
            with_name = self._people(report, review)[finding_id]
            del review.names[finding_id]
            for category in {category_of(with_name), category_of(self._people(report, review)[finding_id])}:
                if category in review.signoffs:
                    raise ReviewError(f"{CATEGORY_LABELS[category]} is signed off. Re-open it before changing a name.")
            review.decisions.pop(finding_id, None)
            review.audit.append(AuditEvent(
                action="unname", reviewer=reviewer.name, initials=reviewer.initials, user_id=reviewer.user_id,
                target=finding_id, detail=f"no longer {named.release.full_name}"))
            self._write(review)
            return review

    def unmerge(self, report: Report, finding_id: str, reason: str, reviewer: Reviewer) -> Review:
        """Undo a merge: the absorbed finding is separate again. Clears both decisions."""
        reason = reason.strip()
        if not reason:
            raise ReviewError("Give a reason for separating these.", status=422)
        if len(reason) > NOTE_MAX_CHARS:
            raise ReviewError(f"Reasons are limited to {NOTE_MAX_CHARS} characters.", status=422)
        with self._lock:
            review = self.load(report.job_id)
            kept_id = review.merges.get(finding_id)
            if kept_id is None:
                raise ReviewError("That finding is not merged into another.", status=404)
            before = self._people(report, review)
            after_merges = {a: k for a, k in review.merges.items() if a != finding_id}
            after = self._people(report, review.model_copy(update={"merges": after_merges}))
            affected = [before.get(kept_id), after.get(kept_id), after.get(finding_id)]
            for finding in affected:
                if finding is not None and category_of(finding) in review.signoffs:
                    raise ReviewError(f"{CATEGORY_LABELS[category_of(finding)]} is signed off. "
                                      "Re-open it before separating.")
            review.merges = after_merges
            for fid in (kept_id, finding_id):
                review.decisions.pop(fid, None)
            review.audit.append(AuditEvent(
                action="unmerge", reviewer=reviewer.name, initials=reviewer.initials,
                user_id=reviewer.user_id,
                target=kept_id, detail=f"separated {finding_id}: {reason}"))
            self._write(review)
            return review
