"""Signing in against a small stand-in for Google and Microsoft that issues real signed tokens, and what is refused."""

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey

from release_me import api, auth
from release_me.accounts import AccountError, AccountStore, Identity
from release_me.api import create_app
from release_me.auth import MICROSOFT_ISSUER, identity_from, local_path
from release_me.billing import may_start_a_company
from release_me.config import Settings
from release_me.db import SqliteDatabase
from release_me.models import utcnow
from release_me.providers import OUTSIDE_EUROPE_NOTICE
from release_me.providers.mock import build_mock_set

KEY = RSAKey.generate_key(2048, {"kid": "k1", "use": "sig", "alg": "RS256"})
OTHER_KEY = RSAKey.generate_key(2048, {"kid": "k1", "use": "sig", "alg": "RS256"})
TENANT = "72f988bf-86f1-41af-91ab-2d7cd011db47"


class Provider:
    """Serves the discovery document, the keys and the token endpoint, as OpenID Connect describes them."""

    def __init__(self) -> None:
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, body: dict) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self) -> None:
                self._send({"keys": [KEY.as_dict(private=False)]} if self.path == "/keys" else {
                    "issuer": provider.published_issuer, "authorization_endpoint": f"{provider.url}/authorize",
                    "token_endpoint": f"{provider.url}/token", "jwks_uri": f"{provider.url}/keys",
                    "id_token_signing_alg_values_supported": ["RS256"]})

            def do_POST(self) -> None:
                sent = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                provider.token_requests.append(sent)
                token = jwt.encode({"alg": "RS256", "kid": "k1"}, provider.claims, provider.key)
                self._send({"access_token": "a", "token_type": "Bearer", "expires_in": 3600, "id_token": token})

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.published_issuer = self.url
        self.key, self.claims, self.token_requests = KEY, {}, []
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


@pytest.fixture()
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[Provider]:
    p = Provider()
    monkeypatch.setattr(auth, "PROVIDERS", {"google": ("Google", f"{p.url}/.well-known"),
                                            "microsoft": ("Microsoft", f"{p.url}/.well-known")})
    yield p
    p.server.shutdown()
    p.server.server_close()


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    return Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path, "auth_mode": "oidc",
                       "base_url": "http://testserver", "session_secret": "s" * 40,
                       "google_client_id": "gid", "google_client_secret": "gs",
                       "microsoft_client_id": "mid", "microsoft_client_secret": "ms", **overrides})


@pytest.fixture()
def client(tmp_path: Path, provider: Provider) -> TestClient:
    return TestClient(create_app(_settings(tmp_path)))


def _sign_in(client: TestClient, provider: Provider, which: str = "google", start: str = "", **claims: object):
    """Follow the browser's part: start, then come back with the state the start handed out."""
    sent = client.get(f"/auth/{which}{start}", follow_redirects=False)
    asked = {k: v[0] for k, v in parse_qs(urlsplit(sent.headers["location"]).query).items()}
    now = int(time.time())
    provider.claims = {"iss": provider.published_issuer, "aud": asked["client_id"], "iat": now, "exp": now + 600,
                       "nonce": asked["nonce"], "sub": "user-1", "name": "Sam Producer", "email": "sam@example.com",
                       **claims}
    provider.claims = {k: v for k, v in provider.claims.items() if v is not None}
    back = client.get(f"/auth/{which}/callback", params={"code": "c", "state": asked["state"]}, follow_redirects=False)
    return asked, back


def test_signing_in_with_google_uses_pkce_a_nonce_and_then_asks_for_the_company(client, provider) -> None:
    asked, back = _sign_in(client, provider, start="?next=/team")
    assert asked["code_challenge_method"] == "S256" and asked["scope"] == "openid email profile"
    assert provider.token_requests[0]["code_verifier"] and back.headers["location"] == "/team"
    welcome = client.get("/team")  # not in a company yet
    assert welcome.url.path == "/welcome" and "Sam Producer" in welcome.text
    client.post("/welcome", data={"company": "Acme Television", "agree": "yes"})
    assert "Acme Television" in client.get("/team").text


def test_a_microsoft_token_must_come_from_the_tenant_it_names(client, provider) -> None:
    provider.published_issuer = "https://login.microsoftonline.com/{tenantid}/v2.0"
    genuine = {"iss": MICROSOFT_ISSUER.format(tid=TENANT), "tid": TENANT, "oid": "object-1"}
    _, refused = _sign_in(client, provider, "microsoft", **{**genuine, "iss": MICROSOFT_ISSUER.format(tid="other")})
    assert "problem" in refused.headers["location"]
    _, refused = _sign_in(client, provider, "microsoft", **{**genuine, "tid": None})
    assert "problem" in refused.headers["location"]
    _, accepted = _sign_in(client, provider, "microsoft", **genuine)
    assert accepted.headers["location"] == "/"


@pytest.mark.parametrize("wrong", [
    {"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": 1_000_000_000}, {"nonce": "replayed"},
    {"nonce": None}, {"sub": None}])
def test_a_token_that_is_not_for_us_or_not_for_now_is_refused(client, provider, wrong) -> None:
    _, back = _sign_in(client, provider, **wrong)
    assert back.headers["location"] == "/sign-in?problem=1"
    assert client.get("/api/jobs/x").status_code == 401


def test_a_token_signed_with_another_key_is_refused(client, provider) -> None:
    provider.key = OTHER_KEY
    _, back = _sign_in(client, provider)
    assert back.headers["location"] == "/sign-in?problem=1" and client.get("/api/jobs/x").status_code == 401


def test_a_reply_nobody_asked_for_is_refused(client, provider) -> None:
    back = client.get("/auth/google/callback?code=c&state=made-up", follow_redirects=False)
    assert back.headers["location"] == "/sign-in?problem=1" and provider.token_requests == []


def test_signing_out_and_being_removed_both_end_access_at_once(client, provider, tmp_path: Path) -> None:
    _sign_in(client, provider)
    client.post("/welcome", data={"company": "Acme", "agree": "yes"})
    assert client.get("/", follow_redirects=False).status_code == 200
    client.post("/sign-out")
    assert client.get("/team", follow_redirects=False).headers["location"] == "/sign-in?next=%2Fteam"
    front = client.get("/")
    assert front.status_code == 200 and "Acme" not in front.text
    assert all(words in front.text for words in ("50p a minute", "£22.50", "75p a minute", "£33.75"))


def test_the_front_page_says_when_still_pictures_leave_europe(tmp_path: Path, provider: Provider,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    words = "may be processed outside Europe"
    assert words not in TestClient(create_app(_settings(tmp_path / "in"))).get("/").text

    providers = build_mock_set()
    providers.notices = [OUTSIDE_EUROPE_NOTICE]
    monkeypatch.setattr(api, "get_provider_set", lambda *args, **kwargs: providers)
    assert words in TestClient(create_app(_settings(tmp_path / "out"))).get("/").text


def test_the_session_cookie_is_hidden_from_scripts_and_cannot_be_edited(client, provider) -> None:
    _, back = _sign_in(client, provider)
    cookie = back.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    value = client.cookies[auth.SESSION_COOKIE]
    client.cookies.set(auth.SESSION_COOKIE, ("A" if value[0] != "A" else "B") + value[1:], domain="testserver.local")
    client.cookies.delete(auth.SESSION_COOKIE, domain="testserver.local")
    fresh = TestClient(client.app, cookies={auth.SESSION_COOKIE: ("A" if value[0] != "A" else "B") + value[1:]})
    assert fresh.get("/api/jobs/x").status_code == 401


def test_a_secure_site_marks_its_cookie_secure_and_insists_on_https(tmp_path: Path, provider: Provider) -> None:
    app = create_app(_settings(tmp_path, base_url="https://releaseme.example", legal_name="Example Ltd",
                               legal_address="1 Example Street", legal_email="legal@example.com"))
    reply = TestClient(app, base_url="https://releaseme.example").get("/auth/google", follow_redirects=False)
    assert "; secure" in reply.headers["set-cookie"].lower() and "max-age" in reply.headers["strict-transport-security"]


def test_every_route_needs_a_sign_in_except_the_ones_listed_here(client) -> None:
    # A visitor sees the front page at "/", with nothing of anyone's on it (checked above).
    open_to_all = {"/", "/healthz", "/assets/{name}", "/sign-in", "/sign-out", "/auth/{provider}",
                   "/auth/{provider}/callback", "/favicon.ico", "/legal", "/legal/{slug}",
                   "/legal/agreement.pdf"}

    def flatten(routes, prefix=""):
        for r in routes:
            inner = getattr(r, "original_router", None) or getattr(r, "app", None)
            if hasattr(r, "methods"):
                yield r.path, r.methods
            elif inner is not None and hasattr(inner, "routes"):
                yield from flatten(inner.routes)

    checked = 0
    for path, methods in flatten(client.app.routes):
        if path in open_to_all:
            continue
        url = path.replace("{index}", "0")
        for method in methods - {"HEAD", "OPTIONS"}:
            reply = client.request(method, url, follow_redirects=False)
            assert reply.status_code == 401 or reply.headers.get("location", "").startswith("/sign-in"), (method, path)
            checked += 1
    assert checked >= 35


def test_the_developer_pages_that_list_every_route_are_off(client) -> None:
    assert client.get("/docs").status_code == client.get("/openapi.json").status_code == 404


@pytest.mark.parametrize("headers", [{"origin": "https://evil.example"}, {"origin": "null"},
                                     {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"}])
def test_another_site_cannot_press_our_buttons(client, provider, headers) -> None:
    _sign_in(client, provider)
    named = {"company": "Acme", "agree": "yes"}
    assert client.post("/welcome", data=named, headers=headers).status_code == 403
    assert client.post("/welcome", data=named, headers={
        "origin": "http://testserver", "sec-fetch-site": "same-origin"}).status_code == 200


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example", "javascript:x", None,
                                    "/a\nb"])
def test_signing_in_never_sends_anyone_to_another_site(target) -> None:
    assert local_path(target) == "/"


def test_people_are_known_by_the_providers_permanent_id_not_by_email(tmp_path: Path) -> None:
    accounts = AccountStore(SqliteDatabase(tmp_path))
    first = accounts.sign_in(Identity(provider="google", subject="1", name="Sam", email="sam@example.com"))
    renamed = accounts.sign_in(Identity(provider="google", subject="1", name="Sam Lee", email="lee@example.com"))
    impostor = accounts.sign_in(Identity(provider="microsoft", subject="1", name="Sam", email="sam@example.com"))
    assert renamed.user_id == first.user_id and renamed.name == "Sam Lee" and impostor.user_id != first.user_id


def test_only_a_work_account_says_anything_about_an_employer() -> None:
    work = {"tid": TENANT, "oid": "o", "sub": "s", "name": "A\u200b B"}
    assert identity_from("microsoft", work).organisation == TENANT and identity_from("microsoft", work).name == "A B"
    personal = identity_from("microsoft", {**work, "tid": auth.MICROSOFT_PERSONAL_TENANT, "name": ""})
    assert personal.organisation is None and personal.name == "Unnamed user"
    assert identity_from("google", {"sub": "1", "hd": "acme.tv", "name": "X Y"}).organisation == "acme.tv"


@pytest.mark.parametrize(("overrides", "message"), [
    ({"session_secret": "short"}, "SESSION_SECRET"), ({"auth_mode": "off"}, "AUTH_MODE"),
    ({"auth_mode": "dev", "base_url": "https://releaseme.example"}, "one computer only")])
def test_unsafe_settings_stop_the_server_from_starting(tmp_path: Path, overrides, message) -> None:
    with pytest.raises(ValueError, match=message):
        create_app(_settings(tmp_path, **overrides))


def test_secrets_are_not_shown_when_the_settings_are_printed(tmp_path: Path) -> None:
    shown = repr(_settings(tmp_path, google_client_secret="hush1", microsoft_client_secret="hush2"))
    assert "hush" not in shown and "s" * 40 not in shown


def test_without_client_ids_the_page_says_so_and_nobody_gets_in(tmp_path: Path) -> None:
    client = TestClient(create_app(_settings(tmp_path, google_client_id="", microsoft_client_id="")))
    assert "not been set up" in client.get("/sign-in").text and client.get("/auth/google").status_code == 404


# ---- while there are no card payments, a public site is for its testers

@pytest.mark.parametrize(("base_url", "testers", "claims", "may"), [
    ("https://releaseme.example", "", {"email": "me@example.com", "email_verified": True}, False),
    ("https://releaseme.example", "Me@Example.com", {"email": "me@example.com", "email_verified": True}, True),
    ("https://releaseme.example", "me@example.com", {"email": "you@example.com", "email_verified": True}, False),
    ("https://releaseme.example", "me@example.com", {"email": "me@example.com", "email_verified": False}, False),
    ("https://releaseme.example", "me@example.com", {"email": "me@example.com", "email_verified": "true"}, False),
    ("https://releaseme.example", "me@example.com", {"email": "me@example.com"}, False),
    ("http://localhost:8000", "", {"email": "anyone@example.com"}, True),
])
def test_only_a_tester_can_start_a_company_on_a_public_site_without_payments(base_url: str, testers: str,
                                                                             claims: dict, may: bool,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELEASE_ME_TESTERS", testers)
    monkeypatch.setenv("RELEASE_ME_BASE_URL", base_url)
    identity = identity_from("google", {"sub": "1", "name": "A Person", **claims})
    assert may_start_a_company(Settings.from_env(), identity.email, identity.email_verified) is may


def test_a_stranger_cannot_get_past_sign_up_on_a_public_site_without_payments(tmp_path: Path,
                                                                             provider: Provider) -> None:
    site = create_app(_settings(tmp_path, base_url="https://testserver", testers=frozenset({"sam@example.com"}),
                                legal_name="Release Me Ltd", legal_address="1 Example Street",
                                legal_email="legal@releaseme.example"))
    named = {"company": "Acme", "agree": "yes"}
    stranger = TestClient(site, base_url="https://testserver")
    _sign_in(stranger, provider, sub="2", email="other@example.com", email_verified=True)
    for reply in (stranger.get("/welcome"), stranger.post("/welcome", data=named)):
        assert reply.status_code == 403 and "not open to new companies" in reply.text
    assert stranger.get("/api/jobs/x").status_code == 403  # in no company, so nothing that costs money is reachable

    tester = TestClient(site, base_url="https://testserver")
    _sign_in(tester, provider, sub="1", email_verified=True)
    assert tester.post("/welcome", data=named).status_code == 200 and "Acme" in tester.get("/team").text


def test_a_microsoft_address_is_never_taken_as_proven() -> None:
    claims = {"tid": TENANT, "oid": "o", "email": "me@example.com", "email_verified": True}
    assert identity_from("microsoft", claims).email_verified is False


# ---- companies and invitations

def _person(accounts: AccountStore, n: int, organisation: str | None = None):
    return accounts.sign_in(Identity(provider="google", subject=str(n), name=f"Person {n}", organisation=organisation))


def test_an_invitation_works_once_and_only_for_someone_without_a_company(tmp_path: Path) -> None:
    accounts = AccountStore(SqliteDatabase(tmp_path))
    accounts.create_company(_person(accounts, 1).user_id, "Acme")
    owner = _person(accounts, 1)
    token = accounts.invite(owner)
    member = accounts.accept_invite(_person(accounts, 2).user_id, token)
    assert member.company_id == owner.company_id and [m.name for m in accounts.members(owner.company_id)] == [
        "Person 1", "Person 2"]
    with pytest.raises(AccountError, match="already used"):
        accounts.accept_invite(_person(accounts, 3).user_id, token)
    with pytest.raises(AccountError, match="Only the owner"):
        accounts.invite(member)
    with pytest.raises(AccountError, match="already belong"):
        accounts.accept_invite(member.user_id, accounts.invite(owner))
    accounts.remove_member(owner, member.user_id)
    assert accounts.user(member.user_id).company_id is None


def test_an_old_invitation_has_expired_and_the_link_itself_is_never_stored(tmp_path: Path, monkeypatch) -> None:
    db = SqliteDatabase(tmp_path)
    accounts = AccountStore(db)
    accounts.create_company(_person(accounts, 1).user_id, "Acme")
    monkeypatch.setattr("release_me.accounts.INVITE_DAYS", -1)
    token = accounts.invite(_person(accounts, 1))
    [stored] = db.older("invites", "expires_at", utcnow().isoformat())
    assert token not in stored
    with pytest.raises(AccountError, match="expired"):
        accounts.invited_company(token)


def test_the_free_test_is_once_per_company_person_and_employer(tmp_path: Path) -> None:
    accounts = AccountStore(SqliteDatabase(tmp_path))
    for n, name in ((1, "Acme"), (2, "Acme Again"), (3, "Elsewhere")):
        accounts.create_company(_person(accounts, n).user_id, name)
    first, colleague = _person(accounts, 1, "acme.tv"), _person(accounts, 2, "acme.tv")
    stranger = _person(accounts, 3)
    accounts.claim_free_test(first, "job-1")
    assert not accounts.free_test_available(first) and not accounts.free_test_available(colleague)
    assert accounts.free_test_available(stranger)
    with pytest.raises(AccountError, match="already been used"):
        accounts.claim_free_test(colleague, "job-2")
    accounts.return_free_test("job-1")  # the scan failed on our side
    assert accounts.free_test_available(colleague)
