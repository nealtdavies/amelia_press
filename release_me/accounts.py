"""People, the companies they work for, invitations and the free test.

A person is recognised only by the permanent id their sign-in provider gives them, never by email address: Google says
an address can change and may not be unique, and Microsoft says an address must never decide what someone can see. The
address is kept only to show it.

Everything a customer uploads belongs to a company. Someone new either names a company or joins one through a
single-use invitation link.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta
from enum import Enum

from pydantic import BaseModel, Field

from .db import Database
from .models import utcnow

INVITE_DAYS = 7


class AccountError(ValueError):
    """An account action was refused. The message is safe to show, and ``status`` is the HTTP status."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class Role(str, Enum):
    OWNER = "owner"
    MEMBER = "member"


class Identity(BaseModel):
    """What a sign-in provider vouches for."""

    provider: str  # google | microsoft | dev
    subject: str  # the provider's permanent id for the person
    name: str
    email: str = ""  # shown, never used to decide anything
    organisation: str | None = None  # Google's hosted domain or Microsoft's tenant, when it is a work account


class User(BaseModel):
    user_id: str
    provider: str
    name: str
    email: str = ""
    organisation: str | None = None
    company_id: str | None = None
    role: Role = Role.MEMBER
    created_at: datetime = Field(default_factory=utcnow)


class Company(BaseModel):
    company_id: str
    name: str
    created_at: datetime = Field(default_factory=utcnow)


def clean_text(value: str, what: str, limit: int = 100) -> str:
    """A name people type: one line, printable, not empty."""
    value = " ".join(value.split())
    if not value or len(value) > limit or not value.isprintable():
        raise AccountError(f"Enter {what} (up to {limit} characters).", 422)
    return value


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AccountStore:
    def __init__(self, db: Database) -> None:
        self._db = db
        with db.write() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS companies (company_id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS users (user_id TEXT PRIMARY KEY, identity TEXT NOT NULL UNIQUE, "
                         "company_id TEXT, body TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS invites (token_sha256 TEXT PRIMARY KEY, company_id TEXT NOT NULL, "
                         "expires_at TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS free_tests (claimant TEXT PRIMARY KEY, job_id TEXT NOT NULL)")

    # ---- people
    @staticmethod
    def _save_user(conn: sqlite3.Connection, user: User, identity: str | None = None) -> User:
        if identity is not None:
            conn.execute("INSERT INTO users (user_id, identity, company_id, body) VALUES (?, ?, ?, ?)",
                         (user.user_id, identity, user.company_id, user.model_dump_json()))
        else:
            conn.execute("UPDATE users SET company_id = ?, body = ? WHERE user_id = ?",
                         (user.company_id, user.model_dump_json(), user.user_id))
        return user

    @staticmethod
    def _user(conn: sqlite3.Connection, user_id: str) -> User | None:
        row = conn.execute("SELECT body FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return User.model_validate_json(row[0]) if row else None

    def sign_in(self, identity: Identity) -> User:
        """The account for this identity, created the first time. The name and address follow the provider's."""
        key = f"{identity.provider}:{identity.subject}"
        with self._db.write() as conn:
            row = conn.execute("SELECT body FROM users WHERE identity = ?", (key,)).fetchone()
            if row is None:
                return self._save_user(conn, User(
                    user_id=str(uuid.uuid4()), provider=identity.provider, name=identity.name, email=identity.email,
                    organisation=identity.organisation), key)
            return self._save_user(conn, User.model_validate_json(row[0]).model_copy(update={
                "name": identity.name, "email": identity.email, "organisation": identity.organisation}))

    def user(self, user_id: str) -> User | None:
        with self._db.read() as conn:
            return self._user(conn, user_id)

    def members(self, company_id: str) -> list[User]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT body FROM users WHERE company_id = ?", (company_id,)).fetchall()
        return sorted((User.model_validate_json(r[0]) for r in rows), key=lambda u: (u.role is not Role.OWNER, u.name))

    # ---- companies
    def company(self, company_id: str) -> Company | None:
        with self._db.read() as conn:
            row = conn.execute("SELECT body FROM companies WHERE company_id = ?", (company_id,)).fetchone()
        return Company.model_validate_json(row[0]) if row else None

    def create_company(self, user_id: str, name: str) -> Company:
        company = Company(company_id=str(uuid.uuid4()), name=clean_text(name, "your company's name"))
        with self._db.write() as conn:
            user = self._free_user(conn, user_id)
            conn.execute("INSERT INTO companies (company_id, body) VALUES (?, ?)",
                         (company.company_id, company.model_dump_json()))
            self._save_user(conn, user.model_copy(update={"company_id": company.company_id, "role": Role.OWNER}))
        return company

    def _free_user(self, conn: sqlite3.Connection, user_id: str) -> User:
        user = self._user(conn, user_id)
        if user is None:
            raise AccountError("Sign in first.", 401)
        if user.company_id is not None:
            raise AccountError("You already belong to a company.")
        return user

    def remove_member(self, owner: User, user_id: str) -> None:
        if owner.role is not Role.OWNER:
            raise AccountError("Only the owner can remove someone.", 403)
        if user_id == owner.user_id:
            raise AccountError("The owner cannot be removed.")
        with self._db.write() as conn:
            user = self._user(conn, user_id)
            if user is None or user.company_id != owner.company_id:
                raise AccountError("That person is not in your company.", 404)
            self._save_user(conn, user.model_copy(update={"company_id": None, "role": Role.MEMBER}))

    # ---- invitations
    def invite(self, owner: User) -> str:
        """A single-use token. Only its fingerprint is stored, so the database cannot be used to join."""
        if owner.role is not Role.OWNER or owner.company_id is None:
            raise AccountError("Only the owner can invite people.", 403)
        token = secrets.token_urlsafe(32)
        with self._db.write() as conn:
            conn.execute("DELETE FROM invites WHERE expires_at < ?", (utcnow().isoformat(),))
            conn.execute("INSERT INTO invites VALUES (?, ?, ?)",
                         (_digest(token), owner.company_id, (utcnow() + timedelta(days=INVITE_DAYS)).isoformat()))
        return token

    @staticmethod
    def _invited_to(conn: sqlite3.Connection, token: str) -> str:
        row = conn.execute("SELECT company_id FROM invites WHERE token_sha256 = ? AND expires_at >= ?",
                           (_digest(token), utcnow().isoformat())).fetchone()
        if row is None:
            raise AccountError("This invitation has expired or was already used. Ask for a new one.", 404)
        return str(row[0])

    def invited_company(self, token: str) -> Company:
        with self._db.read() as conn:
            company = self.company(self._invited_to(conn, token))
        if company is None:
            raise AccountError("This invitation is no longer valid.", 404)
        return company

    def accept_invite(self, user_id: str, token: str) -> User:
        with self._db.write() as conn:
            company_id = self._invited_to(conn, token)
            user = self._free_user(conn, user_id)
            conn.execute("DELETE FROM invites WHERE token_sha256 = ?", (_digest(token),))
            return self._save_user(conn, user.model_copy(update={"company_id": company_id, "role": Role.MEMBER}))

    # ---- the free test: once per company, per person and per employer's sign-in domain
    @staticmethod
    def _claimants(user: User) -> list[str]:
        return [f"company:{user.company_id}", f"user:{user.user_id}",
                *([f"organisation:{user.provider}:{user.organisation}"] if user.organisation else [])]

    def free_test_available(self, user: User) -> bool:
        claimants = self._claimants(user)
        with self._db.read() as conn:
            marks = ",".join("?" * len(claimants))
            row = conn.execute(f"SELECT 1 FROM free_tests WHERE claimant IN ({marks})", claimants).fetchone()
        return row is None

    def claim_free_test(self, user: User, job_id: str) -> None:
        """All or nothing, so two uploads at once cannot both be free."""
        try:
            with self._db.write() as conn:
                conn.executemany("INSERT INTO free_tests VALUES (?, ?)", [(c, job_id) for c in self._claimants(user)])
        except sqlite3.IntegrityError:
            raise AccountError("The free test has already been used.") from None

    def return_free_test(self, job_id: str) -> None:
        """A scan that failed on our side does not use it up."""
        with self._db.write() as conn:
            conn.execute("DELETE FROM free_tests WHERE job_id = ?", (job_id,))
