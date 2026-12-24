"""Read a broadcast clock (or slate): which words are labels, and what each one says.

Clocks have no common layout, only common contents. The AS-11 slate needs the programme number, title, series number,
episode number and title, version and part; RTE's clock needs the programme number, title and episode number. The words
come with their positions, so "EPISODE: 5", "EPISODE     5" and "EPISODE" above "5" are all read the same way. Whatever
has no label is kept as it was written, never guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import ClockField, ShowData
from .own_graphics import title_tokens

LABELS: dict[str, tuple[str, ...]] = {
    "Programme": ("programme title", "program title", "programme name", "programme", "program", "prog title", "prog",
                  "title", "show", "show title"),
    "Series": ("series number", "series no", "series title", "series", "season"),
    "Episode": ("episode number", "episode no", "episode", "ep no", "ep"),
    "Episode title": ("episode title", "episode name", "ep title", "subtitle", "sub title"),
    "Programme number": ("programme number", "programme no", "programme id", "programme id no", "programme id number",
                         "program number", "program id", "prog no", "prog id", "prog number", "production number",
                         "production no", "production id", "production code", "prod no", "prod number", "clock number",
                         "clock no", "material id", "house number", "house no", "id number", "id no", "id"),
    "Version": ("version", "version number", "version no"),
    "Part": ("part number", "part no", "part", "parts"),
    "Running time": ("total running time", "running time", "programme duration", "total duration", "duration", "dur",
                     "trt", "length"),
    "Production company": ("production company", "production co", "prod co", "prod company", "produced by", "company",
                           "producer company"),
    "Transmission date": ("transmission date", "tx date", "tx", "air date"),
    "Date": ("date", "date of recording", "recording date", "edit date", "delivery date", "completion date"),
    "Broadcaster": ("broadcaster", "channel", "client", "customer"),
    "Producer": ("producer", "series producer", "executive producer", "exec producer"),
    "Director": ("director",),
    "Editor": ("editor", "online editor", "offline editor"),
    "Facility": ("facility", "post house", "post production"),
    "Sound": ("audio", "sound", "audio format", "audio tracks", "audio layout"),
    "Picture": ("aspect ratio", "aspect", "ratio", "format", "picture", "video format", "standard"),
    "Starts at": ("start timecode", "start of programme", "programme start", "som", "timecode", "tc in", "in point"),
}
_BY_WORDS = {tuple(alias.split()): name for name, aliases in LABELS.items() for alias in aliases}
_LONGEST = max(len(words) for words in _BY_WORDS)
MIN_LABELS = 2  # fewer could be the wording on any still picture
WIDE_GAP = 1.6  # a gap this many letter-heights wide separates a label from its value
LINED_UP = 0.015  # of the picture's width: labels in one column start at the same place
DURATION_TOLERANCE_S = 30.0  # a file often holds a few seconds of black or a frozen picture after the end
MAX_VALUE_CHARS = 200


@dataclass(frozen=True)
class Word:
    """One word and where it is, as shares of the picture's width and height."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


Chunk = list[Word]  # words that read on from each other


@dataclass
class _Found:
    name: str
    label: Chunk
    value: Chunk
    row: int
    sure: bool


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _rows(words: list[Word], aspect: float) -> list[list[Chunk]]:
    """Words into rows, and each row into chunks wherever there is a wide gap."""
    rows: list[Chunk] = []
    for word in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
        middle = (word.y0 + word.y1) / 2
        for row in rows[-2:]:
            if row[0].y0 < middle < row[0].y1 and row[0].y0 < (word.y0 + word.y1) / 2:
                row.append(word)
                break
        else:
            rows.append([word])
    out: list[list[Chunk]] = []
    for row in rows:
        row.sort(key=lambda w: w.x0)
        chunks: list[Chunk] = [[row[0]]]
        for before, word in zip(row, row[1:], strict=False):
            letter = max(word.y1 - word.y0, before.y1 - before.y0) / aspect  # height, in widths
            if word.x0 - before.x1 > WIDE_GAP * letter:
                chunks.append([word])
            else:
                chunks[-1].append(word)
        out.append(chunks)
    return out


def _label_at(chunk: Chunk, i: int) -> tuple[str, int, bool] | None:
    """(field, position after the label, whether a colon follows) for the longest label starting at ``i``."""
    plain: list[tuple[str, int]] = []
    for j in range(i, len(chunk)):
        if word := _plain(chunk[j].text):
            plain.append((word, j))
        if len(plain) == _LONGEST:
            break
    for n in range(len(plain), 0, -1):
        name = _BY_WORDS.get(tuple(w for w, _ in plain[:n]))
        if name is None:
            continue
        end = plain[n - 1][1] + 1
        colon = chunk[end - 1].text.rstrip().endswith(":")
        while end < len(chunk) and not _plain(chunk[end].text):
            colon = colon or ":" in chunk[end].text
            end += 1
        return name, end, colon
    return None


def _scan(rows: list[list[Chunk]]) -> tuple[list[_Found], list[tuple[int, Chunk]]]:
    """Every label with the words that follow it, and the chunks that have none."""
    found: list[_Found] = []
    rest: list[tuple[int, Chunk]] = []
    for r, chunks in enumerate(rows):
        for chunk in chunks:
            i = 0
            current: _Found | None = None
            loose: Chunk = []
            while i < len(chunk):
                hit = _label_at(chunk, i)
                if hit is not None:
                    name, end, colon = hit
                    number = end < len(chunk) and chunk[end].text[:1].isdigit()
                    if colon or number or i == 0:
                        current = _Found(name, chunk[i:end], [], r, sure=colon or number or end == len(chunk))
                        found.append(current)
                        i = end
                        continue
                (current.value if current else loose).append(chunk[i])
                i += 1
            if loose:
                rest.append((r, loose))
    return found, rest


def _say(words: Chunk) -> str:
    joined = re.sub(r"(?<=\w) ?([/:]) (?=\w)", r"\1", " ".join(w.text for w in words))  # "ABC123 / 01" is one number
    return joined.strip(" :-\u2013|").strip()[:MAX_VALUE_CHARS]


def read_clock(words: list[Word], aspect: float) -> tuple[list[ClockField], list[str]]:
    """(labelled details, everything else that was written), top to bottom."""
    rows = _rows(words, aspect)
    found, rest = _scan(rows)
    # "TITLE Fight Night" could be a label or just words. It is a label if it lines up with ones that surely are.
    sure = [f for f in found if f.sure]
    for f in found:
        if not f.sure and any(abs(f.label[0].x0 - s.label[0].x0) <= LINED_UP
                              or abs(f.label[-1].x1 - s.label[-1].x1) <= LINED_UP for s in sure):
            f.sure = True
    for f in [f for f in found if not f.sure]:
        found.remove(f)
        rest.append((f.row, [*f.label, *f.value]))
    # A label with nothing after it: its value is to its right, or else just below it.
    for f in (f for f in found if not f.value):
        right = [(r, c) for r, c in rest if r == f.row and c[0].x0 >= f.label[-1].x1]
        other = [g.label[0].x0 for g in found if g.row == f.row and g.label[0].x0 > f.label[-1].x1]
        right = [(r, c) for r, c in right if all(c[0].x0 < x for x in other)]
        below = [(r, c) for r, c in rest if r == f.row + 1
                 and c[0].x0 <= f.label[-1].x1 and c[-1].x1 >= f.label[0].x0]
        near = right or below
        if near:
            chosen = min(near, key=lambda rc: rc[1][0].x0)
            rest.remove(chosen)
            f.value = chosen[1]
    fields: list[ClockField] = []
    for f in sorted(found, key=lambda f: (f.row, f.label[0].x0)):
        value = _say(f.value)
        if value and not any(g.label == f.name for g in fields):
            fields.append(ClockField(label=f.name, value=value))
    other_text = [t for _, c in sorted(rest, key=lambda rc: (rc[0], rc[1][0].x0))
                  # A lone number of one or two digits is the countdown or the marks round the dial.
                  if (t := _say(c)) and any(ch.isalnum() for ch in t) and not re.fullmatch(r"[\d\s]{1,5}", t)]
    return fields, list(dict.fromkeys(other_text))


def seconds_in(text: str) -> float | None:
    """A running time as people write it on a clock: 00:44:30, 00:44:30:12, 44:30, 44'30", 44 min."""
    if m := re.search(r"\b(\d{1,2}):(\d{2}):(\d{2})(?:[:;.]\d{2})?\b", text):
        return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    if m := re.search(r"\b(\d{1,3})\s*[:'\u2019\u2032]\s*(\d{2})\b", text):
        return int(m[1]) * 60 + int(m[2])
    if m := re.search(r"\b(\d{1,3})\s*m(?:in)?(?:ute)?s?\b(?:\s*(\d{1,2})\s*s)?", text, re.IGNORECASE):
        return int(m[1]) * 60 + int(m[2] or 0)
    return None


def _number_after(words: str, text: str) -> int | None:
    m = re.search(rf"\b(?:{words})\.?\s*(\d+)", text, re.IGNORECASE)
    return int(m[1]) if m else None


def _length(seconds: float) -> str:
    total = round(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def differences(show: ShowData, title: str, series: str | None, duration_s: float) -> list[str]:
    """Where the clock does not agree with what was typed in, or with the file itself."""
    says = {f.label: f.value for f in show.fields}
    entered = f"{series or ''} {title}"
    out: list[str] = []
    names = [says[k] for k in ("Programme", "Episode title") if k in says]
    known = set(title_tokens(entered))
    if names and not any(known & set(title_tokens(n)) for n in names):
        out.append(f"The clock says \u201c{names[0]}\u201d, but this scan is called \u201c{title}\u201d"
                   + (f" in \u201c{series}\u201d." if series else "."))
    for label, words in (("Series", "series|season|s"), ("Episode", "episode|ep|e")):
        there = re.search(r"\d+", says.get(label, ""))
        here = _number_after(words, entered)
        if there and here is not None and int(there[0]) != here:
            out.append(f"The clock says {label.lower()} {int(there[0])}, but this scan was entered as "
                       f"{label.lower()} {here}.")
    length = seconds_in(says.get("Running time", ""))
    runs = duration_s - show.programme_start_s
    several = re.search(r"\b(?:of|/)\s*([2-9]|\d{2,})\b", says.get("Part", ""))
    if length and not several and abs(length - runs) > DURATION_TOLERANCE_S:
        out.append(f"The clock says the programme runs {_length(length)}, but in this file it runs {_length(runs)}.")
    return out
