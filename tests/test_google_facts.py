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
from release_me.providers.google_api import GoogleApiClient
from release_me.providers.google_facts import VERTEX_KEY_ENV, GoogleFactCheckProvider, parse_sources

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
    assert GoogleFactCheckProvider.from_env() is None
    monkeypatch.setenv(VERTEX_KEY_ENV, "k")
    assert isinstance(GoogleFactCheckProvider.from_env(), GoogleFactCheckProvider)
