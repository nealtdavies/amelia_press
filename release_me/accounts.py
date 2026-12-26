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
import uuid
from datetime import datetime, timedelta
from enum import Enum

from pydantic import BaseModel, Field

from .db import Database, Exists, Transaction, key_of
from .models import utcnow

INVITE_DAYS = 7
USERS, IDENTITIES, COMPANIES, INVITES, FREE_TESTS = "users", "identities", "companies", "invites", "free_tests"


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
    email: str = ""  # shown; decides only who may test a site with no payments, and only when verified
    email_verified: bool = False  # true only where the provider vouches for the address itself
    organisation: str | None = None  # Google's hosted domain or Microsoft's tenant, when it is a work account


class User(BaseModel):
    user_id: str
    provider: str
    name: str
    email: str = ""
    email_verified: bool = False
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


class Invite(BaseModel):
    token_sha256: str
    company_id: str
    expires_at: datetime


class AccountStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    # ---- people
    @staticmethod
    def _save_user(t: Transaction, user: User) -> User:
        t.put(USERS, user.user_id, user.model_dump_json(), company_id=user.company_id or "")
        return user

    @staticmethod
    def _user(t: Transaction, user_id: str) -> User | None:
        body = t.get(USERS, user_id)
        return User.model_validate_json(body) if body else None

    def sign_in(self, identity: Identity) -> User:
        """The account for this identity, created the first time. The name and address follow the provider's."""
        key = key_of(identity.provider, identity.subject)

        def work(t: Transaction) -> User:
            known = t.get(IDENTITIES, key)
            user = self._user(t, known) if known else None
            if user is None:
                user = User(user_id=str(uuid.uuid4()), provider=identity.provider, name=identity.name,
                            email=identity.email, email_verified=identity.email_verified,
                            organisation=identity.organisation)
                t.create(IDENTITIES, key, user.user_id)
                return self._save_user(t, user)
            return self._save_user(t, user.model_copy(update={
                "name": identity.name, "email": identity.email, "email_verified": identity.email_verified,
                "organisation": identity.organisation}))

        try:
            return self._db.transaction(work)
        except Exists:  # the same person signed in twice at once, for the first time: the other made the account
            return self._db.transaction(work)

    def user(self, user_id: str) -> User | None:
        body = self._db.get(USERS, user_id)
        return User.model_validate_json(body) if body else None

    def members(self, company_id: str) -> list[User]:
        found = [User.model_validate_json(body) for body in self._db.find(USERS, company_id=company_id)]
        return sorted(found, key=lambda u: (u.role is not Role.OWNER, u.name))

    # ---- companies
    def company(self, company_id: str) -> Company | None:
        body = self._db.get(COMPANIES, company_id)
        return Company.model_validate_json(body) if body else None

    def create_company(self, user_id: str, name: str) -> Company:
        company = Company(company_id=str(uuid.uuid4()), name=clean_text(name, "your company's name"))

        def work(t: Transaction) -> None:
            user = self._free_user(t, user_id)
            t.put(COMPANIES, company.company_id, company.model_dump_json())
            self._save_user(t, user.model_copy(update={"company_id": company.company_id, "role": Role.OWNER}))

        self._db.transaction(work)
        return company

    def _free_user(self, t: Transaction, user_id: str) -> User:
        user = self._user(t, user_id)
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

        def work(t: Transaction) -> None:
            user = self._user(t, user_id)
            if user is None or user.company_id != owner.company_id:
                raise AccountError("That person is not in your company.", 404)
            self._save_user(t, user.model_copy(update={"company_id": None, "role": Role.MEMBER}))

        self._db.transaction(work)

    # ---- invitations
    def invite(self, owner: User) -> str:
        """A single-use token. Only its fingerprint is stored, so the database cannot be used to join."""
        if owner.role is not Role.OWNER or owner.company_id is None:
            raise AccountError("Only the owner can invite people.", 403)
        token = secrets.token_urlsafe(32)
        for expired in self._db.older(INVITES, "expires_at", utcnow().isoformat()):
            self._db.delete(INVITES, Invite.model_validate_json(expired).token_sha256)
        invite = Invite(token_sha256=_digest(token), company_id=owner.company_id,
                        expires_at=utcnow() + timedelta(days=INVITE_DAYS))
        self._db.put(INVITES, invite.token_sha256, invite.model_dump_json(), expires_at=invite.expires_at.isoformat())
        return token

    @staticmethod
    def _invited_to(body: str | None) -> str:
        invite = Invite.model_validate_json(body) if body else None
        if invite is None or invite.expires_at < utcnow():
            raise AccountError("This invitation has expired or was already used. Ask for a new one.", 404)
        return invite.company_id

    def invited_company(self, token: str) -> Company:
        company = self.company(self._invited_to(self._db.get(INVITES, _digest(token))))
        if company is None:
            raise AccountError("This invitation is no longer valid.", 404)
        return company

    def accept_invite(self, user_id: str, token: str) -> User:
        def work(t: Transaction) -> User:
            company_id = self._invited_to(t.get(INVITES, _digest(token)))
            user = self._free_user(t, user_id)
            t.delete(INVITES, _digest(token))
            return self._save_user(t, user.model_copy(update={"company_id": company_id, "role": Role.MEMBER}))

        return self._db.transaction(work)

    # ---- the free test: once per company, per person and per employer's sign-in domain
    @staticmethod
    def _claimants(user: User) -> list[str]:
        claimants = [f"company:{user.company_id}", f"user:{user.user_id}",
                     *([f"organisation:{user.provider}:{user.organisation}"] if user.organisation else [])]
        return [key_of(claimant) for claimant in claimants]

    def free_test_available(self, user: User) -> bool:
        return all(self._db.get(FREE_TESTS, claimant) is None for claimant in self._claimants(user))

    def claim_free_test(self, user: User, job_id: str) -> None:
        """All or nothing, so two uploads at once cannot both be free."""
        def work(t: Transaction) -> None:
            for claimant in self._claimants(user):
                t.create(FREE_TESTS, claimant, claimant, job_id=job_id)

        try:
            self._db.transaction(work)
        except Exists:
            raise AccountError("The free test has already been used.") from None

    def return_free_test(self, job_id: str) -> None:
        """A scan that failed on our side does not use it up."""
        for claimant in self._db.find(FREE_TESTS, job_id=job_id):
            self._db.delete(FREE_TESTS, claimant)
