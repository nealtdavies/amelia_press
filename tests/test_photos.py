"""Photos on release forms: cut out, kept private, matched against, and never sent out with a form."""

import io
import json
import re
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from test_projects import PNG, Site, _forms

from release_me import api, releases
from release_me.compliance import ProgrammeContext
from release_me.db import SqliteDatabase
from release_me.models import AgeBand, ClearanceStatus, PersonCandidate, ReleaseRecord, TimeRange
from release_me.photos import PhotoError, cover_faces, largest_portrait, private_reader, single_portrait
from release_me.pipeline import _person_finding
from release_me.projects import ProjectStore
from release_me.rules import Thresholds


def _picture(size: tuple[int, int] = (400, 400), colour: str = "white", fmt: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, fmt)
    return out.getvalue()


def _finder(*faces: tuple[float, float, float, float, float]):
    return lambda image: [np.array(face) for face in faces]


@pytest.fixture()
def providers(monkeypatch: pytest.MonkeyPatch):
    """The stand-in services, with a face finder that sees one face on everything."""
    made = api.get_provider_set("mock", None, "mock")
    made.find_faces = _finder((5, 5, 20, 20, 0.99))
    monkeypatch.setattr(api, "get_provider_set", lambda *_: made)
    return made


def _size(picture: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(picture)) as image:
        return image.size


def test_the_largest_sure_face_on_any_page_is_the_persons_photo() -> None:
    find = _finder((10, 10, 40, 40, 0.95), (100, 100, 120, 120, 0.9), (0, 0, 300, 300, 0.6))  # the last is unsure
    assert _size(largest_portrait([_picture()], find)) == (240, 240)  # 120 wide, with half as much again each side
    assert largest_portrait([_picture()], _finder((0, 0, 300, 300, 0.6))) is None


def test_a_photo_added_on_its_own_has_to_show_one_person() -> None:
    assert single_portrait(_picture(), _finder((100, 100, 100, 100, 0.99), (0, 0, 30, 30, 0.99)))  # one passer-by
    with pytest.raises(PhotoError, match="No face"):
        single_portrait(_picture(), _finder())
    with pytest.raises(PhotoError, match="more than one"):
        single_portrait(_picture(), _finder((0, 0, 100, 100, 0.99), (200, 200, 80, 80, 0.99)))
    with pytest.raises(PhotoError, match="could not be opened"):
        single_portrait(b"not a picture", _finder())


def test_a_form_sent_to_be_read_has_every_possible_face_painted_over() -> None:
    seen: list[bytes] = []
    find = _finder((100, 100, 100, 100, 0.51))  # barely a face is enough to cover it
    assert private_reader(lambda picture: seen.append(picture) or "words", find)(_picture()) == "words"
    with Image.open(io.BytesIO(seen[0])) as sent:
        assert max(sent.getpixel((150, 150))) < 30 and max(sent.getpixel((80, 80))) < 30  # the face and its edge
        assert min(sent.getpixel((20, 20))) > 225
    assert cover_faces(_picture(), _finder())[:2] == b"\xff\xd8"


@pytest.mark.parametrize(("name", "body"), [
    ("r.csv", "full_name,reference_image\nPat,/etc/someone.jpg\n"),
    ("r.json", '[{"full_name": "Pat", "Reference_Image": "/etc/someone.jpg"}]')])
def test_a_spreadsheet_cannot_point_the_scan_at_a_file_on_the_server(tmp_path: Path, name: str, body: str) -> None:
    (tmp_path / name).write_text(body)
    [record] = releases.parse_releases(tmp_path / name)
    assert record.full_name == "Pat" and record.reference_image is None


def test_a_photo_is_kept_with_its_form_for_one_company_only(tmp_path: Path, sample_video, providers) -> None:
    site = Site(tmp_path)
    sam, eve = site.person("Sam", "Acme"), site.person("Eve", "Rival")
    project = sam.project()
    episode = sam.episode(project)
    form = sam.post(f"{episode}/forms", files=_forms(("form.png", PNG))).url.path
    page = sam.get(form).text
    assert f'{form}/photo' in page and "Use a different photo" in page
    assert sam.get(f"{form}/photo").headers["content-type"] == "image/jpeg"
    assert eve.get(f"{form}/photo").status_code == 404

    # a bigger photo than an ordinary form post is allowed to be
    big = io.BytesIO()
    Image.fromarray(np.random.default_rng(1).integers(0, 255, (1100, 1100, 3), np.uint8)).save(big, "PNG")
    assert big.tell() > 2 * 1024 * 1024
    fields = {"name": "Pat Example", "release_type": "contributor", "signed": "true"}
    reply = sam.post(form, data=fields, files={"photo": ("me.png", big.getvalue(), "image/png")})
    assert reply.status_code == 200 and reply.url.path == episode

    job = sam.scan(episode, sample_video)
    report = sam.get(f"/jobs/{job}/report").text
    [listed] = json.loads(re.search(r'"released": (\[[^\]]*\])', report)[1])
    assert listed["name"] == "Pat Example" and listed["photo"] is True
    project_id, episode_id = (address.rsplit("/", 1)[1] for address in (project, episode))
    [release] = ProjectStore(SqliteDatabase(tmp_path), tmp_path).releases_for(project_id, episode_id)
    address = f"/api/jobs/{job}/releases/{release.release_id}/photo"
    assert release.reference_image and sam.get(address).status_code == 200 and eve.get(address).status_code == 404

    kept = Path(release.reference_image)
    assert sam.post(form, data={**fields, "drop_photo": "true"}).status_code == 200
    assert not kept.exists() and sam.get(address).status_code == 404


def test_removing_a_form_removes_its_photo_and_a_bad_photo_is_refused(tmp_path: Path, providers) -> None:
    site = Site(tmp_path)
    sam = site.person("Sam", "Acme")
    form = sam.post(f"{sam.project()}/forms", files=_forms(("form.png", PNG))).url.path
    [kept] = tmp_path.rglob("*.photo.jpg")
    providers.find_faces = _finder()
    fields = {"name": "Pat Example", "release_type": "contributor"}
    reply = sam.post(form, data=fields, files={"photo": ("me.png", PNG, "image/png")})
    assert reply.status_code == 422 and "No face was found" in reply.text and kept.exists()
    assert sam.post(form, data=fields, files={"photo": ("me.gif", PNG, "image/gif")}).status_code == 415
    assert sam.post(f"{form}/delete").status_code == 200 and not kept.exists()


def test_a_face_that_fits_two_photos_names_neither_and_says_who_they_are() -> None:
    forms = [ReleaseRecord(release_id="F1", full_name="Ann Example", signed=True),
             ReleaseRecord(release_id="F2", full_name="Bea Example", signed=True)]
    person = PersonCandidate(track_id="t", appearances=[TimeRange(start_s=0, end_s=60)], age_band=AgeBand.ADULT,
                             sightings=20, clear_sightings=20, reference_similarity={"F1": 0.76, "F2": 0.72})
    finding = _person_finding(1, person, forms, ProgrammeContext(), Thresholds())
    assert finding.label == "Unidentified person 1" and finding.release_match is None
    assert finding.clearance is ClearanceStatus.UNCLEARED and not finding.alternative_matches
    [close] = [e for e in finding.evidence if e.kind == "close_call"]
    assert "Ann Example (76%)" in close.detail and "Bea Example (72%)" in close.detail
