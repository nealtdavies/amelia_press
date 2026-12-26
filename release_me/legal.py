"""The legal pages, and the agreement each person accepts before using the service.

The documents are templates (``templates/legal_*.html``). What they say follows how the server is set up, so a page
never promises something this server does not do. The agreement is the Terms of Service and the Data Processing
Agreement together. A person accepts that exact text: its fingerprint and a copy are kept with who accepted it and
when, and if the text changes they are asked again.

The documents are drafts until a solicitor has checked them, and say so until ``RELEASE_ME_LEGAL_APPROVED`` is set.

Law they are written around: UK GDPR Articles 13, 28, 32 and 33 and the Electronic Commerce (EC Directive)
Regulations 2002, regulations 6 and 9 (all at legislation.gov.uk).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .accounts import AccountError, AccountStore, User
from .auth import SignedIn, local_path
from .config import Settings
from .db import Database
from .models import FOOTAGE_DAYS, utcnow
from .pages import render_page
from .pdf import PdfUnavailable, render_agreement_pdf
from .report import _env
from .retention import UNSTARTED_HOURS

# Change this date with any change to the wording of the documents.
DATED = date(2026, 12, 26)
_REGION = re.compile(r"/locations/([a-z0-9-]+)/")


@dataclass(frozen=True)
class Document:
    slug: str
    title: str

    @property
    def path(self) -> str:
        return f"/legal/{self.slug}" if self.slug else "/legal"

    @property
    def template(self) -> str:
        return f"legal_{self.slug or 'statement'}.html"


DOCUMENTS = (
    Document("", "Legal statement"),
    Document("terms", "Terms of Service"),
    Document("processing", "Data Processing Agreement"),
    Document("privacy", "Privacy Notice"),
    Document("security", "Security"),
    Document("cookies", "Cookies"),
    Document("suppliers", "Suppliers"),
)
AGREEMENT = ("terms", "processing")


def check(settings: Settings) -> None:
    """A website open to the public must say who runs it (regulation 6): refuse to start one that cannot."""
    missing = [name for name, value in (("RELEASE_ME_LEGAL_NAME", settings.legal_name),
                                        ("RELEASE_ME_LEGAL_ADDRESS", settings.legal_address),
                                        ("RELEASE_ME_LEGAL_EMAIL", settings.legal_email)) if not value]
    if missing and settings.base_url.startswith("https://"):
        raise ValueError(f"A public website must say who runs it. Set {', '.join(missing)}.")


@dataclass(frozen=True)
class Agreement:
    text: str  # the HTML the person was shown
    sha256: str

    @property
    def version(self) -> str:
        return f"{DATED.day} {DATED:%B %Y}, reference {self.sha256[:10]}"


class Legal:
    """The documents as this server is set up."""

    def __init__(self, settings: Settings, *, fact_checking: bool, outside_europe: bool) -> None:
        region = _REGION.search(settings.cloud_run_job)
        self._values: dict[str, Any] = {
            "company": settings.legal_name or "[company name]",
            "address": settings.legal_address or "[company address]",
            "email": settings.legal_email or "[contact email]",
            "company_number": settings.legal_company_number,
            "vat_number": settings.legal_vat_number,
            "ico_number": settings.legal_ico_number,
            "approved": settings.legal_approved,
            "fact_checking": fact_checking,
            "outside_europe": outside_europe,
            "own_computer": bool(settings.cloud_run_job),
            "london": bool(settings.upload_bucket),  # the bucket's place is checked at start (storage_bucket.py)
            "region": region.group(1) if region else "",
            "free_minutes": settings.free_test_minutes,
            "days": FOOTAGE_DAYS,
            "unstarted_hours": UNSTARTED_HOURS,
            "dated": f"{DATED.day} {DATED:%B %Y}",
        }
        text = "\n".join(f'<h2 class="doc">{d.title}</h2>\n{self.body(d.slug)}'
                         for d in DOCUMENTS if d.slug in AGREEMENT)
        self.agreement = Agreement(text, hashlib.sha256(text.encode()).hexdigest())

    @property
    def approved(self) -> bool:
        return bool(self._values["approved"])

    def agreement_pdf(self) -> bytes:
        return render_agreement_pdf(self.agreement.text, version=self.agreement.version, approved=self.approved,
                                    **{name: self._values[name] for name in ("company", "address", "email")})

    def body(self, slug: str) -> str:
        document = next(d for d in DOCUMENTS if d.slug == slug)
        return _env.get_template(document.template).render(**self._values)


def require_tick(agree: str) -> None:
    """The browser asks for the box to be ticked; the server does not take its word for it."""
    if agree != "yes":
        raise AccountError("Tick the box to say you agree, then try again.", 422)


def router(settings: Settings, accounts: AccountStore, legal: Legal, acceptances: AcceptanceStore) -> APIRouter:
    """The public legal pages, and where someone signed in accepts the agreement."""
    routes = APIRouter(default_response_class=HTMLResponse)

    def page(request: Request, current: str, heading: str, body: str) -> str:
        return render_page("legal.html", title=heading, documents=DOCUMENTS, current=current, heading=heading,
                           body=body, approved=legal.approved, agreement=AGREEMENT,
                           signed_in=bool(request.session.get("user_id")))

    @routes.get("/legal/agreement.pdf")  # before /legal/{slug}, which would otherwise take it for a page name
    def agreement_as_pdf() -> Response:
        try:
            pdf = legal.agreement_pdf()
        except PdfUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": 'attachment; filename="release-me-agreement.pdf"', "Cache-Control": "no-store"})

    @routes.get("/legal/accepted")
    def accepted_copy(request: Request, user: SignedIn) -> str:
        latest = acceptances.latest(user)
        if latest is None:
            raise HTTPException(404, "There is no accepted agreement for this account yet.")
        text, when = latest
        day = date.fromisoformat(when[:10])
        note = f"<p class=\"legal-lead\">The version you accepted on {day.day} {day:%B %Y}.</p>"
        return page(request, "accepted", "Your agreement", note + text)

    @routes.get("/legal")
    @routes.get("/legal/{slug}")
    def document(request: Request, slug: str = "") -> str:
        found = next((d for d in DOCUMENTS if d.slug == slug), None)
        if found is None:
            raise HTTPException(404, "There is no page with that name.")
        return page(request, found.slug, found.title, legal.body(found.slug))

    @routes.get("/agreement")
    def agreement(user: SignedIn, next: str = "/") -> Response:  # noqa: A002 - the name the address uses
        if user.company_id is None:
            return RedirectResponse("/welcome", 303)
        if acceptances.accepted(user, legal.agreement):
            return RedirectResponse(local_path(next), 303)
        company = accounts.company(user.company_id)
        owner_of = company.name if company is not None and user.role.value == "owner" else None
        return HTMLResponse(render_page(
            "agreement.html", title="Our agreement", text=legal.agreement.text, sha256=legal.agreement.sha256,
            version=legal.agreement.version, approved=legal.approved, changed=acceptances.latest(user) is not None,
            company_name=owner_of, next=local_path(next), can_sign_out=settings.auth_mode != "dev"))

    @routes.post("/agreement")
    def accept(user: SignedIn, version: Annotated[str, Form(max_length=64)] = "",
               agree: Annotated[str, Form(max_length=3)] = "",
               next: Annotated[str, Form(max_length=2000)] = "/") -> Response:  # noqa: A002
        require_tick(agree)
        if version != legal.agreement.sha256:  # the page was open while the text changed
            return RedirectResponse("/agreement", 303)
        acceptances.record(user, legal.agreement)
        return RedirectResponse(local_path(next), 303)

    return routes


class AcceptanceStore:
    """Who accepted which agreement, and when. Nothing here is ever changed or deleted by the service."""

    def __init__(self, db: Database) -> None:
        self._db = db
        with db.write() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS agreements (sha256 TEXT PRIMARY KEY, body TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS acceptances (user_id TEXT NOT NULL, sha256 TEXT NOT NULL, "
                         "company_id TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, "
                         "accepted_at TEXT NOT NULL, PRIMARY KEY (user_id, sha256, company_id))")

    def record(self, user: User, agreement: Agreement) -> None:
        """For the company the person is in now: joining another one means accepting again."""
        if user.company_id is None:
            raise ValueError("An agreement is accepted for a company")
        with self._db.write() as conn:
            conn.execute("INSERT OR IGNORE INTO agreements VALUES (?, ?)", (agreement.sha256, agreement.text))
            conn.execute("INSERT OR IGNORE INTO acceptances VALUES (?, ?, ?, ?, ?, ?)",
                         (user.user_id, agreement.sha256, user.company_id, user.name, user.email,
                          utcnow().isoformat()))

    def accepted(self, user: User, agreement: Agreement) -> bool:
        with self._db.read() as conn:
            return conn.execute("SELECT 1 FROM acceptances WHERE user_id = ? AND sha256 = ? AND company_id = ?",
                                (user.user_id, agreement.sha256, user.company_id)).fetchone() is not None

    def latest(self, user: User) -> tuple[str, str] | None:
        """The text this person last accepted, and when."""
        with self._db.read() as conn:
            row = conn.execute("SELECT g.body, a.accepted_at FROM acceptances a JOIN agreements g USING (sha256) "
                               "WHERE a.user_id = ? AND a.company_id = ? ORDER BY a.accepted_at DESC LIMIT 1",
                               (user.user_id, user.company_id)).fetchone()
        return (str(row[0]), str(row[1])) if row else None
