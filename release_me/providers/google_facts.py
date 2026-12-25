"""Fact checking with Gemini on Vertex AI, grounded in web search (HSE-03).

Request and reply shapes follow Google's published API definition
(``https://aiplatform.googleapis.com/$discovery/rest?version=v1``: ``GenerateContentRequest``,
``Tool``, ``GroundingMetadata``, ``GroundingSupport``) and Google's own SDK
(github.com/googleapis/python-genai, ``_api_client.py``: with an API key the call goes to
``https://aiplatform.googleapis.com/`` with the key in ``x-goog-api-key``).

How a claim is checked:

1. ``extract_claims`` reads the whole transcript and the captions and lists every statement of
   public fact. Private statements ("we moved here in May") cannot be checked against any published
   source; they are counted and reported, not sent to search.
2. ``verify`` asks for one sentence per source, starting SUPPORTS, CONTRADICTS or UNCLEAR.
3. A source counts only if Google's search returned it (``groundingChunks``) **and** Google linked it
   to that sentence (``groundingSupports``). An address the model merely writes is ignored, so an
   invented citation cannot verify a fact.

Whether the source is an approved body, and whether three independent ones agree, is decided by
``factcheck.assess_claim``, never by the model.

Privacy: only the words of a claim leave our servers here, never pictures or sound.
"""

from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from ..models import Claim, ClaimOrigin, DetectedItem, SourceCheck, SourceStance, TranscriptSegment
from .google_api import GoogleApiClient, GoogleApiError
from .vertex import DEFAULT_MODEL, Connection, Usage, connect_from_env, model_url, reply_parts

MODEL_ENV = "RELEASE_ME_FACT_MODEL"
SEARCH_TOOL_ENV = "RELEASE_ME_FACT_SEARCH"
# "enterpriseWebSearch" keeps no customer data; "googleSearch" keeps logs for a few days.
SEARCH_TOOLS = ("enterpriseWebSearch", "googleSearch")
BATCH_SEGMENTS = 250  # transcript lines per extraction call; keeps every line in close view
VERIFY_WORKERS = 6
# Each search is billed, and the model decides how many to run. Left to think as long as it likes it ran 76 for one
# statement; at its lowest thinking level, 4 (measured on one statement). The limit in the words is a request, not
# a guarantee, so the report prices what Google says it ran.
THINKING_LEVEL = "LOW"
SEARCH_LIMIT = 4
_STANCE = re.compile(r"^\W*(SUPPORTS|CONTRADICTS|UNCLEAR)\b[:\s-]*", re.I)

EXTRACT_PROMPT = """You are the fact-checking researcher on a broadcast programme called "{title}".
Below are numbered lines: speech from the programme (automatic transcript, so names may be misheard)
and text shown on screen.

List EVERY statement of fact that a viewer would take as true and that could be checked against a
published source: history, dates, places, statistics, prices and averages, science, medicine, law,
records, "first / oldest / largest" statements, and facts about named organisations or public figures.
Do not leave any out because it seems minor or well known.

Do NOT list: opinions, plans, questions, jokes, instructions, descriptions of what is happening in the
programme, or advertising patter.

Statements of fact about a private person's own life, family or home are real facts but no published
source can confirm them: list them with "public": false. So is any statement that names a private person
(a contributor, a neighbour, a member of the public) or says which club, group or workplace they belong to,
however public it sounds.

For each, write "claim" as one short self-contained sentence, resolving "it", "here" and "they" from
the surrounding lines, without adding anything that was not said. Give the number of the line it is in.
List a repeated claim once. If there are none, return an empty list.

LINES
{lines}"""

VERIFY_PROMPT = """Check this statement from a broadcast programme against reliable, independent sources.

STATEMENT: {claim}

Search the web, using no more than {limit} searches in total.
Prefer these bodies where they cover the subject: {domains}. Look for at least
{required} independent organisations. For a local or regional matter, look for local and regional sources,
such as councils, local newspapers and local organisations. Use no more than one tabloid newspaper.
Do not use Wikipedia or sites that copy it, social media, forums or self-published blogs.

Then write one line for each source you found that addresses the statement, and nothing else:
SUPPORTS: <what that source says, with its figure or date>
CONTRADICTS: <what that source says, with its figure or date>
UNCLEAR: <what that source says>
Use CONTRADICTS only if the source is about the same thing, place and time and cannot both be true with
the statement. Rounding is not a contradiction. If no source addresses it, write: UNCLEAR: no source found."""

_CLAIM_SCHEMA = {
    "type": "ARRAY",
    "items": {"type": "OBJECT", "required": ["line", "claim", "public"], "properties": {
        "line": {"type": "INTEGER"}, "claim": {"type": "STRING"}, "public": {"type": "BOOLEAN"}}},
}


@dataclass(frozen=True)
class _Line:
    text: str
    origin: ClaimOrigin
    start_s: float
    end_s: float


def _source_url(web: dict[str, Any]) -> str:
    """The source's address. Google returns a redirect link in ``uri`` and the real site in ``domain``
    (or, in older replies, as the ``title``); the site is what decides whether it is approved."""
    uri = str(web.get("uri", ""))
    if "grounding-api-redirect" not in uri:
        return uri
    site = str(web.get("domain") or web.get("title") or "").strip().lower()
    return f"https://{site}/" if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", site) else ""


def parse_sources(reply: dict[str, Any]) -> list[SourceCheck]:
    """Sources Google returned and linked to a SUPPORTS / CONTRADICTS / UNCLEAR line."""
    parts = reply_parts(reply)
    grounding = reply["candidates"][0].get("groundingMetadata") or {}
    chunks = grounding.get("groundingChunks", [])
    found: dict[tuple[str, SourceStance], SourceCheck] = {}
    for support in grounding.get("groundingSupports", []):
        segment = support.get("segment") or {}
        part = int(segment.get("partIndex", 0))
        if part >= len(parts):
            continue
        # Offsets are in bytes. The stance is at the start of the line the segment ends in.
        raw = parts[part].encode()
        end = int(segment.get("endIndex", 0))
        begin = raw.rfind(b"\n", 0, max(0, end - 1)) + 1
        stop = raw.find(b"\n", max(0, end - 1))
        text = raw[begin:stop if stop != -1 else len(raw)].decode(errors="replace").strip()
        match = _STANCE.match(text)
        if not match:
            continue
        stance = SourceStance(match.group(1).lower())
        for index in support.get("groundingChunkIndices", []):
            web = (chunks[index].get("web") or {}) if 0 <= index < len(chunks) else {}
            url = _source_url(web)
            if url:
                # Google's link to the page is handed to the reader as given and never followed by us: its terms
                # forbid collecting these links by program (https://ai.google.dev/gemini-api/terms).
                uri = str(web.get("uri", ""))
                found.setdefault((url, stance), SourceCheck(
                    url=url, title=str(web.get("title") or url), stance=stance,
                    page=uri if uri.startswith("https://") else None,
                    excerpt=text[match.end():].strip()[:300] or None))
    return list(found.values())


class GoogleFactCheckProvider:
    name = "gemini-factcheck"

    def __init__(self, client: GoogleApiClient, model: str = DEFAULT_MODEL,
                 search_tool: str = SEARCH_TOOLS[0], *, in_europe: bool = False) -> None:
        if search_tool not in SEARCH_TOOLS:
            raise ValueError(f"{SEARCH_TOOL_ENV} must be one of: {', '.join(SEARCH_TOOLS)}")
        self._client = client
        self.in_europe = in_europe
        self._url = model_url(model, client.project, in_europe)
        self._search_tool = search_tool
        self.title = "Untitled"  # set by the pipeline; helps resolve "here" and "the show"
        self.notices: list[str] = []
        self.usage = Usage()
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, connection: Connection | None = None) -> GoogleFactCheckProvider | None:
        """The provider, or ``None`` when no way to Gemini is configured (``vertex.connect_from_env``)."""
        connection = connection or connect_from_env()
        if connection is None:
            return None
        return cls(connection.client, os.environ.get(MODEL_ENV, DEFAULT_MODEL),
                   os.environ.get(SEARCH_TOOL_ENV, SEARCH_TOOLS[0]), in_europe=connection.in_europe)

    def _ask(self, prompt: str, **extra: Any) -> dict[str, Any]:
        reply = self._client.post_json(
            self._url, {"contents": [{"role": "user", "parts": [{"text": prompt}]}], **extra})
        with self._lock:  # claims are verified several at a time
            self.usage.add(reply)
        return reply

    def extract_claims(self, transcript: list[TranscriptSegment], on_screen: list[DetectedItem]) -> list[Claim]:
        self.notices, self.usage = [], Usage()
        lines = [_Line(s.text, ClaimOrigin.SPEECH, s.start_s, s.end_s) for s in transcript]
        lines += [_Line(i.label, ClaimOrigin.ON_SCREEN, i.appearances[0].start_s, i.appearances[0].end_s)
                  for i in on_screen if i.appearances and len(i.label.split()) >= 3]  # a lone word states nothing
        lines.sort(key=lambda line: line.start_s)
        claims: list[Claim] = []
        seen: set[str] = set()
        private = failed = 0
        problem = ""
        for start in range(0, len(lines), BATCH_SEGMENTS):
            batch = lines[start:start + BATCH_SEGMENTS]
            numbered = "\n".join(
                f"{n} [{'shown' if line.origin is ClaimOrigin.ON_SCREEN else 'said'}] {line.text}"
                for n, line in enumerate(batch))
            try:
                reply = self._ask(EXTRACT_PROMPT.format(title=self.title, lines=numbered), generationConfig={
                    "responseMimeType": "application/json", "responseSchema": _CLAIM_SCHEMA})
                rows = json.loads("".join(reply_parts(reply)))
                if not isinstance(rows, list):
                    raise ValueError("not a list")
            except (GoogleApiError, ValueError) as exc:
                failed += len(batch)
                problem = problem or (str(exc) if isinstance(exc, GoogleApiError) else "unreadable answer")
                continue
            for row in rows:
                n, text = row.get("line"), str(row.get("claim", "")).strip()
                key = " ".join(re.findall(r"\w+", text.casefold()))
                if not isinstance(n, int) or not 0 <= n < len(batch) or not key or key in seen:
                    continue
                seen.add(key)
                if row.get("public") is not True:
                    private += 1
                    continue
                claims.append(Claim(claim_id=f"C{len(claims) + 1}", text=text, origin=batch[n].origin,
                                    start_s=batch[n].start_s, end_s=max(batch[n].end_s, batch[n].start_s)))
        if failed:
            self.notices.append(f"Fact checking: {failed} of {len(lines)} lines of speech and on-screen text could "
                                f"not be read for facts ({problem}); facts in them were NOT checked.")
        if private:
            self.notices.append(f"{private} statement(s) contributors made about their own lives cannot be checked "
                                "against published sources; the production should confirm them.")
        return claims

    def verify(self, claim: Claim, domains: list[str], max_searches: int) -> list[SourceCheck]:
        """``max_searches`` is the number of independent sources to look for. How many searches that takes is
        the model's decision (see ``SEARCH_LIMIT``); the real count is billed and recorded in ``usage``."""
        prompt = VERIFY_PROMPT.format(claim=claim.text, domains=", ".join(domains), required=max_searches,
                                      limit=SEARCH_LIMIT)
        reply = self._ask(prompt, tools=[{self._search_tool: {}}],
                          generationConfig={"thinkingConfig": {"thinkingLevel": THINKING_LEVEL}})
        return parse_sources(reply)

    def verify_all(self, claims: list[Claim], domains: list[str], max_searches: int
                   ) -> list[list[SourceCheck] | None]:
        """Every claim, several at a time. ``None`` marks one that could not be checked."""
        def one(claim: Claim) -> list[SourceCheck] | None:
            try:
                return self.verify(claim, domains, max_searches)
            except GoogleApiError as exc:
                problems.append(str(exc))
                return None

        problems: list[str] = []
        with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as pool:
            results = list(pool.map(one, claims))
        if problems:
            self.notices.append(f"Fact checking: {len(problems)} of {len(claims)} facts could not be checked "
                                f"({problems[0]}). They are listed as unverified.")
        return results
