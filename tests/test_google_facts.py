"""Gemini fact checking (providers/google_facts.py).

The replies here are built from Google's published API definition (``GroundingMetadata`` and
``GroundingSupport`` in the aiplatform v1 discovery document), not recorded: no Vertex AI credential
was available when this was written.
"""

import json

import pytest

from release_me.factcheck import VerificationStatus, assess_claim, search_domains
from release_me.models import (
    Claim,
    ClaimOrigin,
    DetectedItem,
    FindingType,
    SourceStance,
    TimeRange,
    TranscriptSegment,
)
from release_me.providers import vertex
from release_me.providers.google_api import PROJECT_ENV, GoogleApiClient, GoogleApiError
from release_me.providers.google_facts import GoogleFactCheckProvider, parse_sources
from release_me.providers.vertex import GOOGLE_AI_ENV, VERTEX_KEY_ENV

CLAIM = Claim(claim_id="C1", text="The market hall dates from 1698.", origin=ClaimOrigin.SPEECH, start_s=1, end_s=2)
REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc"


def _grounded(lines: list[tuple[str, list[int]]], sites: list[str]) -> dict:
    """A reply with one line per (text, linked chunk indexes); offsets are in bytes, as documented."""
    text, supports = "", []
    for line, chunks in lines:
        start = len(text.encode())
        text += line + "\n"
        if chunks:
            supports.append({"segment": {"startIndex": start, "endIndex": start + len(line.encode())},
                             "groundingChunkIndices": chunks})
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "groundingMetadata": {
        "webSearchQueries": ["q1", "q2"],
        "groundingChunks": [{"web": {"uri": REDIRECT, "title": s, "domain": s}} for s in sites],
        "groundingSupports": supports}}],
        "usageMetadata": {"promptTokenCount": 100, "toolUsePromptTokenCount": 900, "candidatesTokenCount": 40,
                          "thoughtsTokenCount": 10}}


class Transport:
    def __init__(self, *replies: dict) -> None:
        self.replies, self.sent = list(replies), []

    def __call__(self, url, headers, body, timeout):
        self.sent.append((url, headers, json.loads(body)))
        reply = self.replies.pop(0)
        return (403, json.dumps(reply).encode()) if "error" in reply else (200, json.dumps(reply).encode())


def _provider(*replies: dict) -> tuple[GoogleFactCheckProvider, Transport]:
    transport = Transport(*replies)
    return GoogleFactCheckProvider(GoogleApiClient("k", transport=transport)), transport


def _rows(*rows: tuple[int, str, bool]) -> dict:
    body = json.dumps([{"line": n, "claim": c, "public": p} for n, c, p in rows])
    return {"candidates": [{"content": {"parts": [{"text": body}]}}]}


def test_sources_come_from_googles_links_with_the_real_site() -> None:
    reply = _grounded([("SUPPORTS: Built in 1698 – listed.", [0]), ("CONTRADICTS: The hall is of 1700.", [1])],
                      ["historicengland.org.uk", "example.com"])
    sources = parse_sources(reply)
    assert [(s.url, s.stance) for s in sources] == [
        ("https://historicengland.org.uk/", SourceStance.SUPPORTS), ("https://example.com/", SourceStance.CONTRADICTS)]
    assert sources[0].excerpt == "Built in 1698 – listed."  # multi-byte dash does not shift the next line
    assert sources[1].excerpt == "The hall is of 1700."


def test_googles_link_to_the_page_is_kept_beside_the_site_and_never_followed() -> None:
    (source,) = parse_sources(_grounded([("SUPPORTS: x", [0])], ["www.gov.uk"]))
    assert (source.url, source.page) == ("https://www.gov.uk/", REDIRECT)


def test_an_address_the_model_only_writes_down_never_counts() -> None:
    reply = _grounded([("SUPPORTS: https://www.ons.gov.uk/made-up says so.", [])], ["www.ons.gov.uk"])
    assert parse_sources(reply) == []
    assert assess_claim(CLAIM, parse_sources(reply)).status is VerificationStatus.UNVERIFIED


@pytest.mark.parametrize("line", ["This is just prose about the hall.", ""])
def test_a_line_without_a_stance_is_not_a_source(line: str) -> None:
    assert parse_sources(_grounded([(line, [0])], ["www.gov.uk"])) == []


def test_bad_chunk_indexes_and_missing_metadata_are_survived() -> None:
    assert parse_sources(_grounded([("SUPPORTS: x", [7])], ["www.gov.uk"])) == []
    assert parse_sources({"candidates": [{"content": {"parts": [{"text": "SUPPORTS: x"}]}}]}) == []


def test_three_official_sources_verify_a_claim_end_to_end() -> None:
    provider, transport = _provider(_grounded(
        [("SUPPORTS: a", [0]), ("SUPPORTS: b", [1]), ("SUPPORTS: c", [2])],
        ["historicengland.org.uk", "www.nationalarchives.gov.uk", "www.gov.uk"]))
    result = assess_claim(CLAIM, provider.verify(CLAIM, search_domains(), 3))
    assert result.status is VerificationStatus.VERIFIED
    url, headers, body = transport.sent[0]
    assert url == ("https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-4-hydrogen:generateContent")
    assert "k" not in url.split("/")[-1] and headers["X-Goog-Api-Key"] == "k"
    assert body["tools"] == [{"enterpriseWebSearch": {}}]  # the search that keeps no customer data
    assert (provider.usage.input_tokens, provider.usage.output_tokens, provider.usage.searches) == (1000, 50, 2)


def test_a_check_asks_for_little_thinking_and_few_searches() -> None:
    """Left alone the model ran dozens of billed searches for one statement."""
    provider, transport = _provider(_grounded([("UNCLEAR: no source found.", [])], []))
    provider.verify(CLAIM, search_domains(), 3)
    body = transport.sent[0][2]
    assert body["generationConfig"] == {"thinkingConfig": {"thinkingLevel": "LOW"}}
    words = body["contents"][0]["parts"][0]["text"]
    assert "no more than 4 searches" in words and "at least\n3 independent organisations" in words


def test_searches_are_counted_as_google_bills_them() -> None:
    """Each different, non-empty query once, within one answer."""
    reply = _grounded([("UNCLEAR: x", [])], [])
    reply["candidates"][0]["groundingMetadata"]["webSearchQueries"] = ["bow age", "bow age", "", "  ", "oak bow"]
    provider, _ = _provider(reply)
    provider.verify(CLAIM, search_domains(), 3)
    assert provider.usage.searches == 2


def test_claims_keep_their_time_and_origin_and_private_ones_are_counted_not_searched() -> None:
    speech = [TranscriptSegment(start_s=10, end_s=14, text="It was built in 1698."),
              TranscriptSegment(start_s=20, end_s=22, text="We've got three kids.")]
    caption = DetectedItem(label="Population 5,000 in 2011", finding_type=FindingType.IDENTIFIER, confidence=0.9,
                           appearances=[TimeRange(start_s=30, end_s=33)])
    provider, transport = _provider(_rows(
        (0, "The hall was built in 1698.", True), (0, "the hall was built in 1698", True),
        (1, "The contributors have three children.", False),
        (2, "The population was 5,000 in 2011.", True), (99, "Out of range.", True)))
    claims = provider.extract_claims(speech, [caption])
    assert [(c.text, c.origin, c.start_s) for c in claims] == [
        ("The hall was built in 1698.", ClaimOrigin.SPEECH, 10),
        ("The population was 5,000 in 2011.", ClaimOrigin.ON_SCREEN, 30)]
    assert provider.notices == ["1 statement(s) contributors made about their own lives cannot be checked against "
                                "published sources; the production should confirm them."]
    assert "2 [shown] Population 5,000 in 2011" in transport.sent[0][2]["contents"][0]["parts"][0]["text"]


def test_a_failed_extraction_is_reported_never_read_as_no_facts() -> None:
    provider, _ = _provider({"error": {"status": "PERMISSION_DENIED", "message": "no access"}})
    assert provider.extract_claims([TranscriptSegment(start_s=0, end_s=1, text="Built in 1698.")], []) == []
    assert "NOT checked" in provider.notices[0] and "no access" in provider.notices[0]


def test_one_failed_check_is_named_and_the_others_continue() -> None:
    good = _grounded([("SUPPORTS: a", [0])], ["www.gov.uk"])
    provider, _ = _provider({"error": {"status": "PERMISSION_DENIED", "message": "no access"}}, good)
    results = provider.verify_all([CLAIM, CLAIM], ["gov.uk"], 3)
    assert sorted(r is None for r in results) == [False, True]
    assert "1 of 2 facts could not be checked" in provider.notices[0]


def test_no_key_means_no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VERTEX_KEY_ENV, raising=False)
    monkeypatch.delenv(GOOGLE_AI_ENV, raising=False)
    assert GoogleFactCheckProvider.from_env() is None
    monkeypatch.setenv(VERTEX_KEY_ENV, "k")
    assert isinstance(GoogleFactCheckProvider.from_env(), GoogleFactCheckProvider)


def _european_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(GOOGLE_AI_ENV, "eu")
    monkeypatch.setenv(PROJECT_ENV, "demo-project")
    monkeypatch.setattr(vertex, "server_account_token", lambda: lambda: "token-1")


def test_in_europe_facts_go_to_the_eu_address_signed_as_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    _european_settings(monkeypatch)
    monkeypatch.setenv(VERTEX_KEY_ENV, "test-key")  # ignored: the key only works outside Europe
    provider = GoogleFactCheckProvider.from_env()
    assert provider is not None
    transport = Transport(_rows())
    provider._client._transport = transport
    provider.extract_claims([TranscriptSegment(start_s=0, end_s=2, text="The hall dates from 1698.")], [])
    url, headers, _ = transport.sent[0]
    assert url == ("https://aiplatform.eu.rep.googleapis.com/v1/projects/demo-project/locations/eu/publishers/"
                   "google/models/gemini-4-hydrogen:generateContent")
    assert headers["Authorization"] == "Bearer token-1" and "X-Goog-Api-Key" not in headers
    assert provider.in_europe


def test_the_test_key_is_refused_on_a_live_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(GOOGLE_AI_ENV, raising=False)
    monkeypatch.setenv(VERTEX_KEY_ENV, "test-key")
    monkeypatch.setenv("RELEASE_ME_BASE_URL", "https://releaseme.example")
    with pytest.raises(GoogleApiError, match="testing on one computer"):
        GoogleFactCheckProvider.from_env()


def test_a_mistyped_setting_or_a_missing_project_stops_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    _european_settings(monkeypatch)
    monkeypatch.setenv(GOOGLE_AI_ENV, "europe")
    with pytest.raises(GoogleApiError, match=GOOGLE_AI_ENV):
        GoogleFactCheckProvider.from_env()
    monkeypatch.setenv(GOOGLE_AI_ENV, "eu")
    monkeypatch.delenv(PROJECT_ENV)
    with pytest.raises(GoogleApiError, match=PROJECT_ENV):
        GoogleFactCheckProvider.from_env()


def test_the_server_account_token_is_renewed_only_when_it_has_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    google_auth = pytest.importorskip("google.auth")

    class Account:
        valid, token, renewals = False, None, 0

        def refresh(self, request) -> None:
            self.renewals += 1
            self.valid, self.token = True, f"token-{self.renewals}"

    account = Account()
    monkeypatch.setattr(google_auth, "default", lambda scopes: (account, "demo-project"))
    token = vertex.server_account_token()
    assert (token(), token(), account.renewals) == ("token-1", "token-1", 1)
    account.valid = False
    assert token() == "token-2"


def test_a_server_with_no_google_account_is_told_so(monkeypatch: pytest.MonkeyPatch) -> None:
    google_auth = pytest.importorskip("google.auth")
    from google.auth.exceptions import DefaultCredentialsError

    def none_found(scopes):
        raise DefaultCredentialsError("nothing here")

    monkeypatch.setattr(google_auth, "default", none_found)
    with pytest.raises(GoogleApiError, match="no Google account"):
        vertex.server_account_token()
