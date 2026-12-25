"""Read a signed release form (PDF or photo) and suggest what it says.

What is read is only ever a suggestion. Printed labels vary from company to company and signatures are handwritten, so
nothing read here counts as a release until a person has compared it with the form and confirmed it, including whether
it is signed. The original is kept beside it.

The words come from the PDF itself when it holds text. A scan or photo is read by Google Cloud Vision's document text
feature, which also reads handwriting (https://docs.cloud.google.com/vision/docs/handwriting). The labels looked for are
those on published forms, among them Into Film's contributor form ("Name of Contributor", "Title of Film(s)"), British
Council's consent pack ("Name of Child", "Date of Birth") and production location forms ("Name of location owner",
"Property address").

Only what matching needs is taken. An address or a date of birth is never copied out: a date of birth becomes an age.
"""

from __future__ import annotations

import io
import logging
import re
import subprocess
import tempfile
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from .models import utcnow

log = logging.getLogger(__name__)

FORM_EXTENSIONS = frozenset({".pdf", ".jpg", ".jpeg", ".png"})
MAX_PAGES = 4
MAX_SIDE_PX = 3000
MIN_PDF_LETTERS = 40  # fewer than this and the PDF is a scan
TOOL_TIMEOUT_S = 30
ADULT_AGE = 18

# A picture of a page (JPEG) -> the words on it.
PageReader = Callable[[bytes], str]

_PARENT = r"parent(?:'?s)?(?:\s*(?:/|or|and)\s*(?:legal\s+)?guardian(?:'?s)?)?|(?:legal\s+)?guardian(?:'?s)?"
_WHO = r"(?:contributor|participant|artist|performer|interviewee|child|model|talent)"
# The most specific wording first: the first one with an answer wins.
_LABELS: dict[str, tuple[str, ...]] = {
    "child": (r"name of (?:the )?child", r"child(?:'?s)? (?:full )?name"),
    "guardian": (rf"(?:full |print )?name of (?:the )?(?:{_PARENT})", rf"(?:{_PARENT})(?: full)? name"),
    "name": (rf"(?:full )?name of (?:the )?{_WHO}", rf"{_WHO}(?:'?s)? (?:full )?name", r"full name",
             r"(?:please )?print(?:ed)? name", r"name(?: \((?:please print|print|block capitals|in full)\))?"),
    "birth": (r"(?:child'?s )?date of birth", r"d\.?o\.?b\.?"),
    "age": (r"age(?: of (?:the )?child)?(?: \(if under 18\))?",),
    "role": (r"role(?: in (?:the )?(?:film|programme|production)(?: project)?)?", r"occupation", r"profession",
             r"job title"),
    "place": (r"name of (?:the )?(?:location|property|premises)", r"(?:location|property) name",
              r"address of (?:the )?(?:location|property|premises)", r"(?:location|property) address",
              r"(?:filming )?location", r"property", r"premises"),
    "item": (r"(?:title|description) of (?:the )?(?:material|artwork|image|photograph|footage|work|track|recording)",
             r"(?:material|artwork|track) title"),
    # Known so that they are never taken for an answer.
    "other": (r"sign(?:ed|ature)(?: of .{1,40})?", r"dated?", r"address", r"email(?: address)?", r"tel(?:ephone)?",
              r"phone(?: number)?", r"mobile", r"post ?code", r"position", r"company", r"producer(?:'?s)?(?: name)?",
              r"(?:title of (?:the )?(?:film\(s\)|film|programme|production))",
              r"(?:programme|production|film)(?: title)?",
              r"name of (?:the )?(?:location |property )?owner", r"for and on behalf of.*"),
}
_PATTERNS = {field: [re.compile(rf"(?:{p})\s*(?P<end>[:\-–—]|\s{{2,}}|[_.…]{{3,}}|$)\s*(?P<value>.*)", re.IGNORECASE)
                     for p in patterns] for field, patterns in _LABELS.items()}
_BLANK = re.compile(r"[_.…]{3,}")
_TYPES = (("location", r"\b(?:location|property|premises)\b.{0,20}\b(?:release|agreement|consent|licen[cs]e)"),
          ("music", r"\b(?:music|track|recording|synchroni[sz]ation)\b.{0,20}\b(?:release|licen[cs]e|agreement)"),
          ("material", r"\b(?:materials?|archive|photograph|image|artwork|footage)\b.{0,20}\b(?:release|licen[cs]e)"))


class FormDraft(BaseModel):
    """What the form seems to say. Every field is for a person to check."""

    release_type: str = "contributor"
    name: str = ""
    profession: str = ""
    age: int | None = None
    is_minor: bool = False
    guardian: str = ""
    problem: str | None = None  # why nothing could be read, if nothing could
    read_at: datetime = Field(default_factory=utcnow)


def _run(command: list[str]) -> bytes:
    return subprocess.run(command, capture_output=True, check=True, timeout=TOOL_TIMEOUT_S).stdout


def _page_jpeg(source: Path | bytes) -> bytes:
    with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as image:
        page = ImageOps.exif_transpose(image).convert("RGB")  # a phone photo is often stored sideways
    page.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
    out = io.BytesIO()
    page.save(out, "JPEG", quality=90)
    return out.getvalue()


def page_pictures(path: Path) -> list[bytes]:
    """The pages of a form as JPEG pictures, ready to be looked at."""
    if path.suffix.lower() != ".pdf":
        return [_page_jpeg(path)]
    with tempfile.TemporaryDirectory() as tmp:
        _run(["pdftoppm", "-r", "200", "-l", str(MAX_PAGES), "-jpeg", str(path), f"{tmp}/page"])
        return [_page_jpeg(page) for page in sorted(Path(tmp).glob("page*.jpg"))]


def _words(path: Path, reader: PageReader | None) -> str | None:
    """The words on the form, or ``None`` if it is a picture and there is nothing here to read pictures with."""
    if path.suffix.lower() != ".pdf":
        return reader(_page_jpeg(path)) if reader else None
    text = _run(["pdftotext", "-layout", "-l", str(MAX_PAGES), str(path), "-"]).decode("utf-8", "replace")
    if sum(c.isalpha() for c in text) >= MIN_PDF_LETTERS:
        return text
    return "\n".join(reader(page) for page in page_pictures(path)) if reader else None


def page_count(path: Path) -> int:
    """How many pages can be shown beside the questions: 0 if the file cannot be opened."""
    if path.suffix.lower() != ".pdf":
        return 1
    try:
        found = re.search(rb"^Pages:\s+(\d+)", _run(["pdfinfo", str(path)]), re.MULTILINE)
    except (OSError, subprocess.SubprocessError):
        return 0
    return min(int(found[1]), MAX_PAGES) if found else 0


def page_picture(path: Path, number: int) -> bytes | None:
    """One page as a picture. Phones do not show a PDF inside a web page."""
    try:
        if path.suffix.lower() != ".pdf":
            return _page_jpeg(path)
        return _run(["pdftoppm", "-r", "110", "-f", str(number), "-l", str(number), "-jpeg", str(path)])
    except (OSError, subprocess.SubprocessError, Image.DecompressionBombError):
        return None


def _answer(text: str) -> str:
    return " ".join(_BLANK.sub(" ", re.split(r"\s{3,}", text.strip())[0]).split()).strip(" :-–—")[:120]


def _is_label(line: str) -> bool:
    return any(p.match(line.strip()) for patterns in _PATTERNS.values() for p in patterns)


def _find(field: str, lines: list[str]) -> str:
    """The answer beside a label, or on the line below it when that line is not another label."""
    for pattern in _PATTERNS[field]:
        for i, line in enumerate(lines):
            for cell in (line, *re.split(r"\s{3,}", line)[1:]):  # a label may be the second on its line
                if not (match := pattern.match(cell)):
                    continue
                answer = _answer(match["value"])
                if _is_label(answer):  # the next label, so this one was left blank
                    answer = ""
                if not answer and i + 1 < len(lines) and not _is_label(lines[i + 1]):
                    answer = _answer(lines[i + 1])
                if answer:
                    return answer
    return ""


def _age(birth: str, today: date) -> int | None:
    digits = re.search(r"(\d{1,2})\s*[/.\- ]\s*(\d{1,2})\s*[/.\- ]\s*(\d{4}|\d{2})\b", birth)
    try:
        if digits:  # day first, as written in the UK
            day, month, year = (int(d) for d in digits.groups())
            if year < 100:
                year += 2000 if 2000 + year <= today.year else 1900
            born = date(year, month, day)
        else:
            born = datetime.strptime(re.sub(r"(?<=\d)(st|nd|rd|th)\b|,", "", birth).strip(), "%d %B %Y").date()
    except ValueError:
        return None
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    return age if 0 <= age <= 120 else None


def suggest(text: str, today: date) -> FormDraft:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    heading = " ".join(lines[:8])
    kind = next((name for name, pattern in _TYPES if re.search(pattern, heading, re.IGNORECASE)), "contributor")
    if kind != "contributor":
        return FormDraft(release_type=kind, name=_find("place" if kind == "location" else "item", lines))
    child, guardian = _find("child", lines), _find("guardian", lines)
    stated = re.match(r"\d{1,3}\b", _find("age", lines))
    age = int(stated[0]) if stated and int(stated[0]) <= 120 else _age(_find("birth", lines), today)
    return FormDraft(name=child or _find("name", lines), profession=_find("role", lines), age=age, guardian=guardian,
                     is_minor=bool(child) or (age is not None and age < ADULT_AGE))


def read_form(path: Path, reader: PageReader | None, today: date | None = None) -> FormDraft:
    """Never fails: a form that cannot be read is filled in by hand."""
    try:
        text = _words(path, reader)
    except Exception as exc:  # noqa: BLE001 - an odd file must not stop someone filing a form
        log.warning("a release form could not be read: %s", type(exc).__name__)
        return FormDraft(problem="This form could not be read automatically. Please fill it in.")
    if text is None:
        return FormDraft(problem="This form is a picture, and picture reading is not switched on. Please fill it in.")
    draft = suggest(text, today or utcnow().date())
    return draft if draft.name else draft.model_copy(update={"problem": "No name was found on this form. Please "
                                                                        "fill it in."})
