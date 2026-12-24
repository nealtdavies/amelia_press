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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from ..models import Claim, ClaimOrigin, DetectedItem, SourceCheck, SourceStance, TranscriptSegment
from .google_api import PROJECT_ENV, GoogleApiClient, GoogleApiError

VERTEX_KEY_ENV = "RELEASE_ME_VERTEX_API_KEY"  # testing only: Google accepts this key on its global address alone
FACT_CHECK_ENV = "RELEASE_ME_FACT_CHECK"  # "eu": check facts in the EU, signed in as the server's own account
MODEL_ENV = "RELEASE_ME_FACT_MODEL"
DEFAULT_MODEL = "gemini-4-hydrogen"
SEARCH_TOOL_ENV = "RELEASE_ME_FACT_SEARCH"
# "enterpriseWebSearch" keeps no customer data; "googleSearch" keeps logs for a few days.
SEARCH_TOOLS = ("enterpriseWebSearch", "googleSearch")
VERTEX_URL = "https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent"
# The EU multi-region (https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/locations).
EU_VERTEX_URL = ("https://aiplatform.eu.rep.googleapis.com/v1/projects/{project}/locations/eu/publishers/google/"
                 "models/{model}:generateContent")
CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
TEST_KEY_NOTICE = ("Facts were checked with a test key on Google's global service, which may process the words "
                   "outside Europe.")

BATCH_SEGMENTS = 250  # transcript lines per extraction call; keeps every line in close view
VERIFY_WORKERS = 6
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
source can confirm them: list them with "public": false.

For each, write "claim" as one short self-contained sentence, resolving "it", "here" and "they" from
the surrounding lines, without adding anything that was not said. Give the number of the line it is in.
List a repeated claim once. If there are none, return an empty list.

LINES
{lines}"""

VERIFY_PROMPT = """Check this statement from a broadcast programme against official and primary sources.

STATEMENT: {claim}

Search the web. Prefer these bodies where they cover the subject: {domains}. Look for at least
{required} independent organisations.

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


def server_account_token() -> Callable[[], str]:
    """A fresh access token for the account this server runs as (Google's Application Default Credentials:
    https://docs.cloud.google.com/docs/authentication/application-default-credentials). No key file is needed."""
    try:
        import google.auth
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import Request

        credentials, _ = google.auth.default(scopes=[CLOUD_SCOPE])
    except ImportError:
        raise GoogleApiError("Fact checking needs the 'google' extra: pip install .[google]") from None
    except GoogleAuthError:
        raise GoogleApiError("This server has no Google account to sign in as, so facts cannot be checked") from None
    lock = threading.Lock()

    def token() -> str:
        with lock:
            try:
                if not credentials.valid:
                    credentials.refresh(Request())
            except GoogleAuthError:
                raise GoogleApiError("Google did not accept the server's account") from None
            return str(credentials.token)
    return token


@dataclass
class Usage:
    """What Google reported using, so the report shows the real cost and not an estimate."""

    input_tokens: int = 0
    output_tokens: int = 0
    searches: int = 0

    def add(self, reply: dict[str, Any]) -> None:
        meta = reply.get("usageMetadata") or {}
        self.input_tokens += int(meta.get("promptTokenCount", 0)) + int(meta.get("toolUsePromptTokenCount", 0))
        self.output_tokens += int(meta.get("candidatesTokenCount", 0)) + int(meta.get("thoughtsTokenCount", 0))
        for candidate in reply.get("candidates", []):
            self.searches += len((candidate.get("groundingMetadata") or {}).get("webSearchQueries", []))


@dataclass(frozen=True)
class _Line:
    text: str
    origin: ClaimOrigin
    start_s: float
    end_s: float


def _reply_parts(reply: dict[str, Any]) -> list[str]:
    candidates = reply.get("candidates") or []
    if not candidates:
        reason = (reply.get("promptFeedback") or {}).get("blockReason", "no answer returned")
        raise GoogleApiError(f"Gemini gave no answer ({reason})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return ["" if p.get("thought") else str(p.get("text", "")) for p in parts]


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
    parts = _reply_parts(reply)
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
                found.setdefault((url, stance), SourceCheck(
                    url=url, title=str(web.get("title") or url), stance=stance,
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
        self._url = (EU_VERTEX_URL.format(project=quote(client.project, safe=""), model=model) if in_europe
                     else VERTEX_URL.format(model=model))
        self._search_tool = search_tool
        self.title = "Untitled"  # set by the pipeline; helps resolve "here" and "the show"
        self.notices: list[str] = []
        self.usage = Usage()
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> GoogleFactCheckProvider | None:
        """The provider, or ``None`` when fact checking is not configured."""
        model = os.environ.get(MODEL_ENV, DEFAULT_MODEL)
        search = os.environ.get(SEARCH_TOOL_ENV, SEARCH_TOOLS[0])
        wanted = os.environ.get(FACT_CHECK_ENV, "").strip().lower()
        if wanted not in ("", "eu"):
            raise GoogleApiError(f"{FACT_CHECK_ENV} must be 'eu' or left empty")
        if wanted == "eu":
            project = os.environ.get(PROJECT_ENV, "").strip()
            if not project:
                raise GoogleApiError(f"{PROJECT_ENV} is not set")
            client = GoogleApiClient(token=server_account_token(), project=project, timeout_s=180.0)
            return cls(client, model, search, in_europe=True)
        if not os.environ.get(VERTEX_KEY_ENV, "").strip():
            return None
        if os.environ.get("RELEASE_ME_BASE_URL", "").startswith("https://"):
            raise GoogleApiError(f"{VERTEX_KEY_ENV} uses Google's global address and is for testing on one computer "
                                 f"only. On a live server set {FACT_CHECK_ENV}=eu instead.")
        return cls(GoogleApiClient.from_env(env_name=VERTEX_KEY_ENV, timeout_s=180.0), model, search)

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
                rows = json.loads("".join(_reply_parts(reply)))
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
        """``max_searches`` is advisory: Gemini decides its own searches, and the real count is billed
        and recorded in ``usage``."""
        reply = self._ask(VERIFY_PROMPT.format(claim=claim.text, domains=", ".join(domains), required=max_searches),
                          tools=[{self._search_tool: {}}])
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
