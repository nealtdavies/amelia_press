"""Projects, episodes, forms, scan settings and the free test through the site, and the wall between companies."""

import base64
import io
import json
import time
from pathlib import Path

import itsdangerous
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from release_me import auth
from release_me.accounts import Identity
from release_me.api import create_app
from release_me.config import Settings
from release_me.models import Report


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(out, "PNG")
    return out.getvalue()


PNG = _png()


SESSION_SECRET = "a-test-only-session-secret-of-enough-length"


def _session_cookie(user_id: str) -> str:
    """The cookie the server would have set after sign-in (Starlette's signed session format)."""
    data = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    return itsdangerous.TimestampSigner(SESSION_SECRET).sign(data).decode()


class Site:
    """One server and any number of people, each with their own session. Sign-in itself is covered in test_auth.py."""

    def __init__(self, tmp_path: Path, **overrides: object) -> None:
        self.data_dir = tmp_path
        self.app = create_app(Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path, "auth_mode": "oidc",
                                          "free_test_minutes": 10,
                                          "session_secret": SESSION_SECRET, **overrides}))
        self.accounts = self.app.state.accounts

    def person(self, name: str, company: str | None = None) -> "Person":
        user = self.accounts.sign_in(Identity(provider="google", subject=name, name=name))
        if company:
            self.accounts.create_company(user.user_id, company)
            self.agree(user.user_id)
        return Person(self, user.user_id)

    def agree(self, user_id: str) -> None:
        """What ticking the box at sign-up records. The box itself is covered in test_legal.py."""
        user = self.accounts.user(user_id)
        assert user is not None
        self.app.state.acceptances.record(user, self.app.state.legal.agreement)


class Person:
    def __init__(self, site: Site, user_id: str) -> None:
        self.site, self.user_id = site, user_id
        self.http = TestClient(site.app, cookies={auth.SESSION_COOKIE: _session_cookie(user_id)})

    def get(self, url: str, **kw):
        return self.http.get(url, **kw)

    def post(self, url: str, **kw):
        return self.http.post(url, **kw)

    def project(self, name: str = "Series 11", **data: str) -> str:
        return self.post("/projects", data={"name": name, **data}).url.path

    def episode(self, project: str, title: str = "Episode 1", **data: str) -> str:
        return self.post(f"{project}/episodes", data={"title": title, **data}).url.path

    def upload(self, episode: str, video: Path):
        with video.open("rb") as fh:
            return self.post("/api/jobs", data={"episode_id": episode.rsplit("/", 1)[1]},
                             files={"video": ("master.mp4", fh, "video/mp4")})

    def scan(self, episode: str, video: Path) -> str:
        job = self.upload(episode, video).json()["job_id"]
        assert self.post(f"/api/jobs/{job}/checkout").status_code == 200
        assert self.get(f"/api/jobs/{job}").json()["status"] == "complete"
        return job


@pytest.fixture()
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


def _forms(*files: tuple[str, bytes]) -> list:
    return [("forms", (name, body, "application/octet-stream")) for name, body in files]


def test_a_scan_uses_the_forms_from_the_series_and_the_episode_and_no_other_episode(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project(own_brands="BBC, Naked West")
    one, two = sam.episode(project, "Episode 1", transmission_date="2027-01-05"), sam.episode(project, "Episode 2")
    sam.post(f"{project}/forms", files=_forms(("series.csv", b"full_name,signed\nPat Presenter,yes\n")))
    sam.post(f"{one}/forms", files=_forms(("ep1.csv", b"full_name,signed\nChris Contributor,yes\n")))
    sam.post(f"{two}/forms", files=_forms(("ep2.csv", b"full_name,signed\nWrong Episode,yes\n")))
    job = sam.scan(one, sample_video)
    report = Report.model_validate(sam.get(f"/api/jobs/{job}/report").json())
    names = {r.full_name for r in report.unmatched_releases} | {
        f.release_match.full_name for f in report.findings if f.release_match}
    assert {"Pat Presenter", "Chris Contributor"} <= names and "Wrong Episode" not in names
    ids = [r.release_id for r in report.unmatched_releases]
    assert len(ids) == len(set(ids))  # both files number their first row R0001
    assert (report.series, report.title, str(report.transmission_date)) == ("Series 11", "Episode 1", "2027-01-05")
    assert "Open the report" in sam.get(one).text and " to check" in sam.get(project).text


def test_another_company_can_reach_nothing(site, sample_video) -> None:
    sam, eve = site.person("Sam", "Acme"), site.person("Eve", "Rival")
    project = sam.project("Confidential")
    episode = sam.episode(project)
    sam.post(f"{episode}/forms", files=_forms(("scan.png", PNG)))
    form = next(part.split('"')[0] for part in sam.get(episode).text.split('href="')[1:] if part.startswith("/forms/"))
    job = sam.scan(episode, sample_video)
    pages = [project, episode, form, f"{form}/original", f"{form}/pages/1",
             f"/jobs/{job}/report", "/series?name=Confidential"]
    api = ["", "/report", "/report.pdf", "/redactions", "/redactions.csv", "/proxy", "/review", "/frames/0"]
    for url in [*pages, *(f"/api/jobs/{job}{part}" for part in api)]:
        assert sam.get(url).status_code == 200, url
        assert eve.get(url).status_code == 404, url
    who = {"reviewer": {"name": "Eve", "initials": "EV"}}
    for url, data in [(f"{project}/delete", {}), (f"{episode}/delete", {}), (f"{form}/delete", {}),
                      (f"{project}/episodes", {"title": "x"}), (form, {"name": "x", "release_type": "contributor"}),
                      (f"{project}/settings", {"logos": "standard", "people": "standard", "places": "standard",
                                               "footage_days": "3"})]:
        assert eve.post(url, data=data).status_code == 404, url
    for url in (f"{project}/forms", f"{episode}/forms"):
        assert eve.post(url, files=_forms(("a.png", PNG))).status_code == 404
    assert eve.upload(episode, sample_video).status_code == 404
    assert eve.post(f"/api/jobs/{job}/checkout").status_code == 404
    assert eve.post(f"/api/jobs/{job}/review/signoffs", json={"category": "audio", "confirm": True, **who}
                    ).status_code == 404
    assert "Confidential" not in eve.get("/").text and sam.get(episode).status_code == 200


def test_a_sign_off_carries_the_account_name_whatever_the_page_sends(site, sample_video) -> None:
    sam = site.person("Sam Producer", "Acme")
    job = sam.scan(sam.episode(sam.project()), sample_video)
    state = sam.get(f"/api/jobs/{job}/review").json()
    empty = next(c["category"] for c in state["overview"]["categories"] if c["total"] == c["cleared"])
    state = sam.post(f"/api/jobs/{job}/review/signoffs", json={
        "category": empty, "confirm": True,
        "reviewer": {"name": "The Commissioner", "initials": "SP", "user_id": "forged"}}).json()
    signed = next(c["signoff"] for c in state["overview"]["categories"] if c["category"] == empty)
    assert (signed["reviewer"], signed["initials"], signed["user_id"]) == ("Sam Producer", "SP", sam.user_id)
    page = sam.get(f"/jobs/{job}/report").text
    assert '"signed_in_as": "Sam Producer"' in page and "total_usd" not in page  # our running cost stays ours
    assert sam.get(f"/api/jobs/{job}/report").json()["cost"] is None


def test_changing_what_is_listed_needs_no_new_scan_and_asks_for_a_new_signature(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project()
    job = sam.scan(sam.episode(project), sample_video)
    before = sam.get(f"/api/jobs/{job}/report").json()

    def listed(level: str) -> dict:
        sam.post(f"{project}/settings", data={"logos": level, "people": level, "places": level, "footage_days": "3"})
        return sam.get(f"/api/jobs/{job}/review").json()

    everything, prominent = listed("everything"), listed("prominent")
    assert set(prominent["categories"]) < set(everything["categories"]) == {
        f["finding_id"] for f in before["findings"]}
    assert "Not listed, because of this project" in sam.get(f"/jobs/{job}/report").text
    assert sam.get(f"/api/jobs/{job}/report").json() == before  # the scan itself is untouched
    children = {i for i, c in everything["categories"].items() if c == "children"}
    assert children and children <= set(prominent["categories"])


# ---- forms

def test_a_form_counts_only_once_someone_has_checked_it(site) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project()
    page = sam.post(f"{project}/forms", files=_forms(("form.png", PNG)))
    assert page.url.path.startswith("/forms/") and "Check this form" in page.text
    pid = project.rsplit("/", 1)[1]
    store = next(c.cell_contents for r in _routes(site.app) for c in (r.endpoint.__closure__ or ())
                 if type(c.cell_contents).__name__ == "ProjectStore")
    assert store.releases_for(pid, "none") == []
    sam.post(page.url.path, data={"name": "Alex Young", "release_type": "contributor", "age": "15",
                                  "guardian": "Jo Young"})
    [record] = store.releases_for(pid, "none")
    assert record.is_minor and not record.signed and record.consent_by == "Jo Young"  # nobody ticked "signed"
    assert "1 not signed" in sam.get(project).text
    sam.post(f"{page.url.path}/delete")
    assert store.releases_for(pid, "none") == [] and "Alex Young" not in sam.get(project).text


def _routes(app):
    for r in app.routes:
        if hasattr(r, "endpoint"):
            yield r
        elif (inner := getattr(r, "original_router", None)) is not None:
            yield from _routes(inner)


@pytest.mark.parametrize(("name", "body", "status"), [
    ("virus.exe", b"MZ", 415), ("empty.pdf", b"", 400), ("bad.csv", b"full_name,age\nSam,old\n", 422)])
def test_a_file_that_cannot_be_used_is_refused_and_not_kept(site, tmp_path, name, body, status) -> None:
    sam = site.person("Sam", "Acme")
    reply = sam.post(f"{sam.project()}/forms", files=_forms((name, body)))
    assert reply.status_code == status and "Sorry" in reply.text
    assert not [p for p in (tmp_path / "projects").rglob("*") if p.is_file()]


def test_a_name_typed_by_someone_is_shown_as_text_not_run(site) -> None:
    sam = site.person("Sam", "Acme")
    page = sam.get(sam.project("<script>alert(1)</script>")).text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


# ---- the free test, and uploading again

def test_the_first_short_scan_is_free_and_the_second_is_not(site, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project()
    one, two, three = (sam.episode(project, f"Episode {n}") for n in (1, 2, 3))
    first, also_free = sam.upload(one, sample_video).json(), sam.upload(two, sample_video).json()
    assert first["free_test"] and first["quote_pence"] == 0 and also_free["free_test"]  # priced before either ran
    assert "Free test" in sam.get(one).text
    assert sam.post(f"/api/jobs/{first['job_id']}/checkout").status_code == 200
    late = sam.post(f"/api/jobs/{also_free['job_id']}/checkout")
    assert late.status_code == 409 and "£0.50" in late.json()["detail"]
    assert "£0.50" in sam.get(two).text and not sam.upload(three, sample_video).json()["free_test"]


def test_a_longer_programme_is_never_the_free_test(tmp_path, sample_video) -> None:
    sam = Site(tmp_path, free_test_minutes=0).person("Sam", "Acme")
    assert not sam.upload(sam.episode(sam.project()), sample_video).json()["free_test"]


def test_a_scan_that_fails_gives_the_free_test_back_and_can_be_sent_again(site, sample_video, monkeypatch) -> None:
    sam = site.person("Sam", "Acme")
    episode = sam.episode(sam.project())

    def broken(**_: object) -> None:
        raise RuntimeError("secret path /srv/x")

    with monkeypatch.context() as m:
        m.setattr("release_me.work_order.run_pipeline", broken)
        job = sam.upload(episode, sample_video).json()["job_id"]
        sam.post(f"/api/jobs/{job}/checkout")
    page = sam.get(episode).text
    assert "did not finish, and your free test has been given back" in page and "secret path" not in page
    again = sam.upload(episode, sample_video).json()
    assert again["free_test"] and sam.get(f"/api/jobs/{job}").status_code == 404  # the failed one is cleared away


def test_a_finished_episode_is_not_overwritten_and_deleting_it_removes_everything(site, tmp_path, sample_video) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project()
    episode = sam.episode(project)
    sam.post(f"{episode}/forms", files=_forms(("a.csv", b"full_name\nSam\n")))
    sam.scan(episode, sample_video)
    assert sam.upload(episode, sample_video).status_code == 409
    assert len(list((tmp_path / "jobs").iterdir())) == 1  # the refused upload left nothing behind
    assert sam.post(f"{project}/delete").status_code == 409  # not while it holds an episode
    member = site.person("Mo")
    site.accounts.accept_invite(member.user_id, site.accounts.invite(site.accounts.user(sam.user_id)))
    site.agree(member.user_id)
    assert member.get(episode).status_code == 200 and member.post(f"{episode}/delete").status_code == 403
    sam.post(f"{episode}/delete")
    assert not list((tmp_path / "jobs").iterdir()) and sam.get(episode).status_code == 404
    assert not [p for p in (tmp_path / "projects").rglob("*") if p.is_file()]
    sam.post(f"{project}/delete")
    assert sam.get(project).status_code == 404


def test_two_projects_cannot_share_a_name_because_series_totals_go_by_it(site) -> None:
    sam, eve = site.person("Sam", "Acme"), site.person("Eve", "Rival")
    sam.project("Series 1")
    assert sam.post("/projects", data={"name": " series  1 "}).status_code == 409
    assert eve.post("/projects", data={"name": "Series 1"}).status_code == 200


def test_pages_load_quickly_with_many_episodes(site) -> None:
    sam = site.person("Sam", "Acme")
    project = sam.project()
    for n in range(40):
        sam.episode(project, f"Episode {n}")
    start = time.perf_counter()
    assert sam.get(project).status_code == 200
    assert time.perf_counter() - start < 2
