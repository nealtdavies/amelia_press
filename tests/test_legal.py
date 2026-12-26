"""The legal pages, and the agreement people accept before they can use the service."""

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_projects import SESSION_SECRET, Person, Site

from release_me.api import create_app
from release_me.config import Settings
from release_me.legal import DOCUMENTS, Legal

WHO = {"legal_name": "Example Productions Tools Ltd", "legal_address": "1 Example Street, London",
       "legal_email": "legal@example.com"}


@pytest.fixture()
def site(tmp_path: Path) -> Site:
    return Site(tmp_path, **WHO)


def _newcomer(site: Site, name: str = "Sam") -> Person:
    return site.person(name)


def _company_of(site: Site, person: Person) -> str | None:
    user = site.accounts.user(person.user_id)
    assert user is not None
    return user.company_id


def test_anyone_can_read_every_document(site) -> None:
    visitor = TestClient(site.app)
    for document in DOCUMENTS:
        reply = visitor.get(document.path)
        assert reply.status_code == 200, document.path
        assert document.title in reply.text and "not yet been checked by a solicitor" in reply.text
    assert visitor.get("/legal/nothing").status_code == 404
    front = visitor.get("/").text
    assert 'href="/legal"' in front and 'href="/legal/terms"' in front
    statement = visitor.get("/legal").text
    assert "Example Productions Tools Ltd" in statement and "legal@example.com" in statement
    assert "can be wrong" in statement
    assert "Responsibility for what is broadcast or published stays with you" in statement


def test_the_draft_warning_goes_once_a_solicitor_has_approved(tmp_path: Path) -> None:
    visitor = TestClient(Site(tmp_path, legal_approved=True, **WHO).app)
    assert "solicitor" not in visitor.get("/legal/terms").text


def test_the_documents_only_promise_what_this_server_does(tmp_path: Path) -> None:
    settings = replace(Settings.from_env(), data_dir=tmp_path, **WHO)

    def words(*, fact_checking: bool, outside_europe: bool, job: str = "") -> str:
        documents = Legal(replace(settings, cloud_run_job=job), fact_checking=fact_checking,
                          outside_europe=outside_europe)
        return " ".join(documents.body(d.slug) for d in DOCUMENTS)

    plain = words(fact_checking=False, outside_europe=False)
    assert "Worldwide" not in plain and "outside the United Kingdom and Europe.</strong>" not in plain
    assert "fact check" not in plain.lower() and "computer started for that programme alone" not in plain
    full = words(fact_checking=True, outside_europe=True,
                 job="projects/demo/locations/europe-west2/jobs/release-me-scan")
    for said in ("Still pictures may be processed outside the United Kingdom and Europe",
                 "Adults' faces can be visible", "You instruct us to send still pictures",
                 "computer started for that programme alone", "europe-west2", "If you choose fact checking"):
        assert said in full, said


def test_the_agreement_downloads_as_a_pdf_of_the_same_text(site) -> None:
    visitor = TestClient(site.app)
    assert 'href="/legal/agreement.pdf"' in visitor.get("/legal/terms").text
    assert 'href="/legal/agreement.pdf"' not in visitor.get("/legal/cookies").text
    reply = visitor.get("/legal/agreement.pdf")
    assert reply.status_code == 200 and reply.headers["content-type"] == "application/pdf"
    assert reply.content.startswith(b"%PDF") and "attachment" in reply.headers["content-disposition"]


def test_london_is_only_promised_when_uploads_go_to_the_checked_bucket(tmp_path: Path) -> None:
    settings = replace(Settings.from_env(), data_dir=tmp_path, **WHO)
    for bucket, expected in (("", False), ("release-me-footage", True)):
        documents = Legal(replace(settings, upload_bucket=bucket), fact_checking=False, outside_europe=False)
        assert all(("London, United Kingdom" in documents.body(slug)) is expected
                   for slug in ("", "processing", "suppliers"))


def test_a_public_website_must_say_who_runs_it(tmp_path: Path) -> None:
    public = {"base_url": "https://releaseme.example", "auth_mode": "oidc", "session_secret": SESSION_SECRET,
              "data_dir": tmp_path}
    nobody = replace(Settings.from_env(), **public)
    with pytest.raises(ValueError, match="RELEASE_ME_LEGAL_NAME, RELEASE_ME_LEGAL_ADDRESS, RELEASE_ME_LEGAL_EMAIL"):
        create_app(nobody)
    create_app(replace(nobody, **WHO))


def test_a_company_cannot_be_made_without_the_tick(site) -> None:
    sam = _newcomer(site)
    assert 'name="agree" value="yes" required' in sam.get("/welcome").text
    for data in ({"company": "Acme"}, {"company": "Acme", "agree": "no"}):
        assert sam.post("/welcome", data=data).status_code == 422
    assert _company_of(site, sam) is None
    assert sam.post("/welcome", data={"company": "Acme", "agree": "yes"}).url.path == "/"
    user = site.accounts.user(sam.user_id)
    assert user is not None and site.app.state.acceptances.accepted(user, site.app.state.legal.agreement)
    copy = sam.get("/legal/accepted").text
    assert "The version you accepted on" in copy and "Data Processing Agreement" in copy


def test_an_invitation_cannot_be_taken_up_without_the_tick(site) -> None:
    sam, mo = _newcomer(site), _newcomer(site, "Mo")
    sam.post("/welcome", data={"company": "Acme", "agree": "yes"})
    owner = site.accounts.user(sam.user_id)
    token = site.accounts.invite(owner)
    page = mo.get(f"/join/{token}").text
    assert 'name="agree"' in page and "authority to do so" not in page  # only the first person binds the company
    assert mo.post(f"/join/{token}").status_code == 422 and _company_of(site, mo) is None
    assert mo.post(f"/join/{token}", data={"agree": "yes"}).url.path == "/"
    assert _company_of(site, mo) == owner.company_id


def test_nothing_of_a_companys_is_open_until_the_agreement_is_accepted(site, sample_video) -> None:
    sam = _newcomer(site)
    site.accounts.create_company(sam.user_id, "Acme")  # as for an account made before there was an agreement
    asked = sam.get("/team")
    assert asked.url.path == "/agreement" and str(asked.url.query.decode()) == "next=%2Fteam"
    assert "on behalf of Acme" in asked.text and "Terms of Service" in asked.text
    assert sam.get("/api/jobs/x").status_code == 403
    assert sam.post("/projects", data={"name": "x"}).url.path == "/agreement"
    assert sam.get("/legal/accepted").status_code == 404  # nothing accepted yet

    version = site.app.state.legal.agreement.sha256
    assert sam.post("/agreement", data={"version": version}).status_code == 422
    stale = sam.post("/agreement", data={"version": "0" * 64, "agree": "yes"})
    assert stale.url.path == "/agreement" and sam.get("/api/jobs/x").status_code == 403
    done = sam.post("/agreement", data={"version": version, "agree": "yes", "next": "/team"})
    assert done.url.path == "/team" and sam.get("/api/jobs/x").status_code == 404
    assert sam.get("/agreement?next=https://evil.example").url.path == "/"  # already accepted: only ever to our pages


def test_a_changed_agreement_is_asked_again_and_the_old_copy_is_kept(tmp_path: Path) -> None:
    before = Site(tmp_path, **WHO)
    sam = before.person("Sam", "Acme")
    assert sam.get("/team").url.path == "/team"
    after = Site(tmp_path, **{**WHO, "legal_name": "Another Name Ltd"})
    again = Person(after, sam.user_id)
    asked = again.get("/team")
    assert asked.url.path == "/agreement" and "It has changed since you last accepted it" in asked.text
    copy = again.get("/legal/accepted").text
    assert "Example Productions Tools Ltd" in copy and "Another Name Ltd" not in copy


def test_accepting_for_one_company_does_not_bind_another(site) -> None:
    sam, mo = site.person("Sam", "Acme"), site.person("Mo")
    site.accounts.accept_invite(mo.user_id, site.accounts.invite(site.accounts.user(sam.user_id)))
    site.agree(mo.user_id)
    site.accounts.remove_member(site.accounts.user(sam.user_id), mo.user_id)
    site.accounts.create_company(mo.user_id, "Mo's own")
    assert mo.get("/team").url.path == "/agreement"
