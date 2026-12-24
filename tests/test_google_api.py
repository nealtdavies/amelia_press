"""Shared Google REST client: header auth, retries, and never leaking the key."""

import json
import time
import urllib.error

import pytest

from release_me.providers import google_api
from release_me.providers.google_api import (API_KEY_ENV, KEY_HEADER, GoogleApiClient, GoogleApiError,
                                             urllib_transport)

KEY = "AIzaFAKE-test-key-0000000000000000000"
URL = "https://vision.googleapis.com/v1/images:annotate"


class Script:
    """A transport that returns scripted (status, body) pairs and records what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, dict(headers), body, timeout))
        return self.replies.pop(0)


def _client(transport, sleeps=None):
    return GoogleApiClient(KEY, transport=transport, sleep=(sleeps.append if sleeps is not None else lambda s: None))


def test_the_key_goes_in_the_header_and_never_in_the_url_or_body() -> None:
    transport = Script((200, b'{"ok": true}'))
    assert _client(transport).post_json(URL, {"a": 1}) == {"ok": True}
    url, headers, body, _ = transport.calls[0]
    assert headers[KEY_HEADER] == KEY and headers["Content-Type"] == "application/json"
    assert KEY not in url and KEY.encode() not in body
    assert json.loads(body) == {"a": 1}


def test_rate_limits_and_server_errors_are_retried_with_backoff() -> None:
    sleeps = []
    transport = Script((429, b"{}"), (503, b"{}"), (200, b'{"n": 3}'))
    assert _client(transport, sleeps).post_json(URL, {}) == {"n": 3}
    assert len(transport.calls) == 3 and sleeps == [2.0, 4.0]


def test_retries_stop_and_report_the_last_status() -> None:
    transport = Script(*[(503, b'{"error": {"status": "UNAVAILABLE", "message": "try later"}}')] * 4)
    with pytest.raises(GoogleApiError, match=r"HTTP 503 \(UNAVAILABLE: try later\)"):
        _client(transport).post_json(URL, {})
    assert len(transport.calls) == 4


def test_a_client_error_is_not_retried_and_carries_googles_message() -> None:
    body = json.dumps({"error": {"code": 400, "status": "INVALID_ARGUMENT",
                                 "message": "Too many images per request"}}).encode()
    transport = Script((400, body))
    with pytest.raises(GoogleApiError, match="Too many images per request"):
        _client(transport).post_json(URL, {})
    assert len(transport.calls) == 1


def test_an_error_message_never_contains_the_key_and_is_truncated() -> None:
    transport = Script((403, json.dumps({"error": {"status": "PERMISSION_DENIED", "message": "x" * 5000}}).encode()))
    with pytest.raises(GoogleApiError) as caught:
        _client(transport).post_json(URL, {})
    assert KEY not in str(caught.value) and len(str(caught.value)) < 400


def test_a_non_json_success_and_an_unreadable_error_are_handled() -> None:
    with pytest.raises(GoogleApiError, match="not JSON"):
        _client(Script((200, b"<html>"))).post_json(URL, {})
    with pytest.raises(GoogleApiError, match=r"HTTP 400 \(no error detail returned\)"):
        _client(Script((400, b"<html>"))).post_json(URL, {})


def test_the_key_is_hidden_from_repr_and_required() -> None:
    assert KEY not in repr(_client(Script())) and "hidden" in repr(_client(Script()))
    with pytest.raises(GoogleApiError, match="empty"):
        GoogleApiClient("   ")


def test_from_env_names_the_variable_when_it_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    with pytest.raises(GoogleApiError, match=API_KEY_ENV):
        GoogleApiClient.from_env()
    assert isinstance(GoogleApiClient.from_env({API_KEY_ENV: f" {KEY} "}), GoogleApiClient)


def test_a_network_failure_becomes_a_google_error_without_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(request, timeout):
        raise urllib.error.URLError("dns failure for https://x/?k=secret")
    monkeypatch.setattr(google_api.urllib.request, "urlopen", boom)
    with pytest.raises(GoogleApiError) as caught:
        urllib_transport(URL, {KEY_HEADER: KEY}, b"{}", 5.0)
    assert str(caught.value) == "network error calling Google (URLError)"


def test_many_calls_at_once_keep_their_order_and_their_errors() -> None:
    def transport(url, headers, body, timeout):
        n = json.loads(body)["n"]
        time.sleep(0.02 if n % 3 == 0 else 0)  # some finish late
        return (400, b'{"error": {"status": "INVALID_ARGUMENT", "message": "bad"}}') if n == 7 else (200, body)

    asked: list[int] = []

    def payloads():
        for n in range(40):
            asked.append(n)
            yield {"n": n}

    answers = GoogleApiClient("k", transport=transport).post_many("https://x", payloads(), workers=4)
    first = next(answers)
    assert first == {"n": 0} and len(asked) < 40  # payloads are read as needed, not all held in memory
    rest = list(answers)
    assert isinstance(rest[6], GoogleApiError)
    assert [r["n"] for r in rest if not isinstance(r, GoogleApiError)] == [n for n in range(1, 40) if n != 7]


def test_a_rate_limit_is_waited_out_far_longer_than_a_server_error() -> None:
    sleeps: list[float] = []
    assert _client(Script(*[(429, b"{}")] * 7, (200, b"{}")), sleeps).post_json(URL, {}) == {}
    assert len(sleeps) == 7 and 60 < sum(sleeps) < 150  # Google's quotas are per minute
    with pytest.raises(GoogleApiError, match="503"):
        _client(Script(*[(503, b"{}")] * 4)).post_json(URL, {})


def test_only_text_reading_has_a_european_vision_address() -> None:
    client = GoogleApiClient(KEY, project="release me/1")  # a project id can never change the address
    europe = "https://eu-vision.googleapis.com/v1/projects/release%20me%2F1/locations/eu/images:annotate"
    assert client.vision_url("TEXT_DETECTION") == client.vision_url("DOCUMENT_TEXT_DETECTION") == europe
    for feature in ("LOGO_DETECTION", "LANDMARK_DETECTION", "WEB_DETECTION", "OBJECT_LOCALIZATION"):
        assert client.vision_url(feature) == URL


def test_text_is_never_sent_outside_europe_for_want_of_a_project() -> None:
    with pytest.raises(GoogleApiError, match="RELEASE_ME_GOOGLE_PROJECT"):
        GoogleApiClient(KEY).vision_url("TEXT_DETECTION")


def test_a_server_account_signs_every_attempt_with_a_fresh_token_and_no_key() -> None:
    tokens, seen = iter(["first", "second"]), []

    def transport(url, headers, body, timeout):
        seen.append(headers)
        return (503, b"{}") if len(seen) == 1 else (200, b"{}")

    client = GoogleApiClient(token=lambda: next(tokens), transport=transport, sleep=lambda s: None)
    client.post_json(URL, {})
    assert [h["Authorization"] for h in seen] == ["Bearer first", "Bearer second"]
    assert not any(KEY_HEADER in h for h in seen)
