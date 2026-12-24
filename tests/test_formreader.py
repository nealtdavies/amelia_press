"""Reading release forms. The labels are those on published forms; the people are invented."""

import io
import subprocess
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from release_me import formreader
from release_me.formreader import page_count, page_picture, read_form, suggest
from release_me.projects import ReleaseFile, combine_releases
from release_me.models import ReleaseRecord

TODAY = date(2026, 12, 24)


def test_an_adult_contributor_form() -> None:
    draft = suggest("""CONTRIBUTOR RELEASE FORM
        Title of Film(s): Moving House
        Name of Contributor: Alex Example        Date: 01/02/2026
        Role in Film Project: Estate agent
        Address: 1 High Street
        Signature: ______________""", TODAY)
    assert (draft.release_type, draft.name, draft.profession) == ("contributor", "Alex Example", "Estate agent")
    assert draft.age is None and not draft.is_minor and "High Street" not in draft.model_dump_json()


def test_a_childs_form_names_the_child_and_the_guardian_and_keeps_an_age_not_a_birthday() -> None:
    draft = suggest("""Parental consent
        Name of child: Robin Example
        Date of Birth: 25/12/2014
        Name of parent or legal guardian
        Jo Example
        Signature of parent or legal guardian:
        Dated:""", TODAY)
    assert (draft.name, draft.guardian, draft.age, draft.is_minor) == ("Robin Example", "Jo Example", 11, True)
    assert "2014" not in draft.model_dump_json(exclude={"read_at"})


def test_a_location_form_gives_the_place_not_the_owner() -> None:
    draft = suggest("""LOCATION RELEASE FORM
        Production title: Moving House
        Name of location owner: Sam Example
        Property address: Mill Cottage, Sampleford
        Signature: ....................   Date: .........""", TODAY)
    assert (draft.release_type, draft.name) == ("location", "Mill Cottage, Sampleford")


def test_a_blank_label_does_not_take_the_next_label_as_its_answer() -> None:
    draft = suggest("CONTRIBUTOR RELEASE\nFull name: ____________\nAddress:\nSignature:", TODAY)
    assert draft.name == ""


@pytest.mark.parametrize(("written", "age"), [
    ("24/12/2008", 18), ("25/12/2008", 17), ("1st March 1980", 46), ("03.04.75", 51), ("31/02/2000", None),
    ("soon", None)])
def test_dates_of_birth_are_read_day_first(written: str, age: int | None) -> None:
    draft = suggest(f"Full name: A B\nDate of birth: {written}", TODAY)
    assert draft.age == age and draft.is_minor == (age == 17)


def _pdf(path: Path, body: str) -> Path:
    from weasyprint import HTML

    HTML(string=body).write_pdf(path)
    return path


def test_a_typed_pdf_is_read_without_sending_it_anywhere(tmp_path: Path) -> None:
    def never(_: bytes) -> str:
        raise AssertionError("sent out")

    pdf = _pdf(tmp_path / "f.pdf", "<h1>Contributor release form</h1><p>Name of Contributor: Alex Example</p>"
                                   "<p>I agree that the programme may be shown.</p>")
    assert read_form(pdf, never).name == "Alex Example"


def test_each_page_can_be_shown_as_a_picture_and_a_broken_file_shows_none(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "f.pdf", "<p>One</p><p style='break-before: page'>Two</p>")
    assert page_count(pdf) == 2 and page_picture(pdf, 2)[:2] == b"\xff\xd8"
    (tmp_path / "x.pdf").write_bytes(b"%PDF broken")
    (tmp_path / "x.png").write_bytes(b"not a picture")
    assert page_count(tmp_path / "x.pdf") == 0 and page_picture(tmp_path / "x.png", 1) is None


def test_a_scanned_pdf_and_a_sideways_photo_are_read_as_pictures(tmp_path: Path) -> None:
    seen: list[tuple[int, int]] = []

    def reader(picture: bytes) -> str:
        with Image.open(io.BytesIO(picture)) as im:
            seen.append(im.size)
        return "Contributor release\nFull name: Alex Example"

    photo = tmp_path / "p.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # turned a quarter clockwise by the phone
    Image.new("RGB", (400, 300), "white").save(photo, exif=exif)
    assert read_form(photo, reader).name == "Alex Example" and seen == [(300, 400)]
    scan = _pdf(tmp_path / "s.pdf", f"<img src='file://{photo}'>")
    assert read_form(scan, reader).name == "Alex Example" and len(seen) == 2


@pytest.mark.parametrize("body", [b"not a pdf", b"%PDF-1.4 broken"])
def test_a_damaged_file_is_filled_in_by_hand(tmp_path: Path, body: bytes) -> None:
    path = tmp_path / "x.pdf"
    path.write_bytes(body)
    assert "fill it in" in (read_form(path, lambda _: "").problem or "")


def test_a_slow_file_is_given_up_on(tmp_path: Path, monkeypatch) -> None:
    def slow(command: list[str], **kw: object) -> None:
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(formreader.subprocess, "run", slow)
    (tmp_path / "x.pdf").write_bytes(b"%PDF")
    assert read_form(tmp_path / "x.pdf", None).problem


def test_a_picture_with_nothing_to_read_it_says_so(tmp_path: Path) -> None:
    Image.new("RGB", (9, 9)).save(tmp_path / "x.png")
    assert "not switched on" in (read_form(tmp_path / "x.png", None).problem or "")


def test_the_same_release_twice_counts_once_and_a_shared_number_keeps_both() -> None:
    def file(*names: str) -> ReleaseFile:
        return ReleaseFile(file_id="f", project_id="p", filename="f", suffix=".csv", uploaded_by="Sam",
                           records=[ReleaseRecord(release_id="R1", full_name=n) for n in names])

    combined = combine_releases([file("Alex"), file("Alex"), file("Robin"), file("Robin")])
    assert [(r.release_id, r.full_name) for r in combined] == [("R1", "Alex"), ("R1-2", "Robin")]
