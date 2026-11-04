from conftest import article_html

from pressdigest import db
from pressdigest.extract import classify_page


def _classify(html: str, status: int | None = 200, min_words: int = 50,
              phrases: list[str] | None = None):
    return classify_page(http_status=status, html=html, url="https://variety.com/a",
                         min_words=min_words, paywall_phrases=phrases or [])


def test_full_article() -> None:
    result = _classify(article_html(120))
    assert result.status == db.FULL
    assert result.word_count >= 50
    assert "word1" in (result.text or "")


def test_short_text_is_partial() -> None:
    result = _classify(article_html(10))
    assert result.status == db.PARTIAL


def test_paywall_phrase_with_short_text_needs_login() -> None:
    html = article_html(10, "<div>Subscribe to continue reading</div>")
    result = _classify(html, phrases=["subscribe to continue reading"])
    assert result.status == db.LOGIN_REQUIRED


def test_paywall_phrase_with_long_text_is_not_reported_as_full() -> None:
    html = article_html(200, "<div>Subscribe to continue reading</div>")
    result = _classify(html, phrases=["Subscribe to continue reading"])
    assert result.status == db.PARTIAL


def test_challenge_page_is_blocked() -> None:
    result = _classify("<html><body>Please verify you are human</body></html>")
    assert result.status == db.BLOCKED


def test_forbidden_status_is_blocked() -> None:
    assert _classify(article_html(200), status=403).status == db.BLOCKED
    assert _classify(article_html(200), status=429).status == db.BLOCKED


def test_not_found_is_failed() -> None:
    assert _classify("<html>gone</html>", status=404).status == db.FAILED


def test_empty_page_is_failed() -> None:
    assert _classify("<html><body></body></html>").status == db.FAILED
