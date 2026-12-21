"""Shared Google REST client: header auth, retries, and never leaking the key."""

import json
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
