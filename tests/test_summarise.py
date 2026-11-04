from types import SimpleNamespace

from pydantic import ValidationError

from pressdigest.config import AIConfig
from pressdigest.summarise import (
    FALLBACK_BETA,
    ArticleSummary,
    ClaudeSummariser,
    Overview,
    TopStory,
    validate_top_stories,
)


class _FakeMessages:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.kwargs: dict | None = None

    def parse(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def _client(messages: _FakeMessages):
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


def test_article_summary_request_shape_and_result() -> None:
    parsed = ArticleSummary(summary="Netflix ordered a series.", theme="Commissions and Greenlights",
                            claim_type="reported")
    messages = _FakeMessages(SimpleNamespace(stop_reason="end_turn", parsed_output=parsed))
    summariser = ClaudeSummariser(AIConfig(), client=_client(messages))
    result = summariser.summarise_article(publication="Variety", title="T", text="body",
                                          is_preview=False)
    assert result.summary == parsed and result.error is None
    kwargs = messages.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["output_format"] is ArticleSummary
    assert kwargs["output_config"] == {"effort": "medium"}
    assert kwargs["fallbacks"] == "default" and kwargs["betas"] == [FALLBACK_BETA]
    assert "tools" not in kwargs  # the model is never given tools
    assert "<article>\nbody\n</article>" in kwargs["messages"][0]["content"]


def test_input_is_capped() -> None:
    messages = _FakeMessages(SimpleNamespace(stop_reason="end_turn", parsed_output=None))
    summariser = ClaudeSummariser(AIConfig(max_input_chars=10), client=_client(messages))
    summariser.summarise_article(publication="V", title="T", text="x" * 500, is_preview=True)
    content = messages.kwargs["messages"][0]["content"]
    assert "x" * 10 in content and "x" * 11 not in content
    assert "PREVIEW ONLY" in content


def test_refusal_returns_error_not_summary() -> None:
    messages = _FakeMessages(SimpleNamespace(stop_reason="refusal", parsed_output=None))
    result = ClaudeSummariser(AIConfig(), client=_client(messages)).summarise_article(
        publication="V", title="T", text="b", is_preview=False)
    assert result.summary is None and "declined" in (result.error or "")


def test_invalid_output_returns_error() -> None:
    try:
        ArticleSummary.model_validate({"summary": "x"})
    except ValidationError as exc:
        error = exc
    messages = _FakeMessages(error=error)
    result = ClaudeSummariser(AIConfig(), client=_client(messages)).summarise_article(
        publication="V", title="T", text="b", is_preview=False)
    assert result.summary is None and "invalid output" in (result.error or "")


def test_overview_drops_invented_and_duplicate_ids() -> None:
    stories = [
        TopStory(headline="A", summary="a", article_ids=[1, 99, 1]),
        TopStory(headline="B", summary="b", article_ids=[1]),   # only reuses id 1: dropped
        TopStory(headline="C", summary="c", article_ids=[2, 3]),
    ]
    clean = validate_top_stories(stories, {1, 2, 3}, limit=5)
    assert [(s.headline, s.article_ids) for s in clean] == [("A", [1]), ("C", [2, 3])]
    assert len(validate_top_stories(stories, {1, 2, 3}, limit=1)) == 1


def test_overview_call_validates_ids() -> None:
    parsed = Overview(top_stories=[TopStory(headline="H", summary="S", article_ids=[7, 8])])
    messages = _FakeMessages(SimpleNamespace(stop_reason="end_turn", parsed_output=parsed))
    stories = ClaudeSummariser(AIConfig(), client=_client(messages)).overview(
        [{"id": 7, "publication": "V", "title": "T", "summary": "S"}], limit=5)
    assert [s.article_ids for s in stories] == [[7]]


def test_sdk_accepts_output_schemas() -> None:
    """The installed SDK can convert both models to a structured-output format."""
    from anthropic.lib._parse._transform import transform_schema

    for model in (ArticleSummary, Overview):
        schema = transform_schema(model)
        assert schema["type"] == "object"
