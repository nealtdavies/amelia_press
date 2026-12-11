from types import SimpleNamespace

import httpx
import openai

from pressdigest.config import AIConfig
from pressdigest.summarise import (
    ArticleSummary,
    OpenAISummariser,
    Overview,
    TopStory,
    validate_top_stories,
)


class _FakeCompletions:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.kwargs: dict | None = None

    def parse(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def _client(completions: _FakeCompletions):
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def _response(parsed, refusal=None, finish_reason="stop"):
    message = SimpleNamespace(parsed=parsed, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])


def _connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))


def test_article_summary_request_shape_and_result() -> None:
    parsed = ArticleSummary(summary="Netflix ordered a series.", theme="Commissions and Greenlights",
                            claim_type="reported")
    completions = _FakeCompletions(_response(parsed))
    summariser = OpenAISummariser(AIConfig(), client=_client(completions))
    result = summariser.summarise_article(publication="Variety", title="T", text="body",
                                          is_preview=False)
    assert result.summary == parsed and result.error is None
    assert completions.kwargs["response_format"] is ArticleSummary
    assert completions.kwargs["messages"][0]["role"] == "system"
    assert "<article>\nbody\n</article>" in completions.kwargs["messages"][1]["content"]


def test_long_article_is_truncated_and_preview_labelled() -> None:
    parsed = ArticleSummary(summary="S.", theme="Other", claim_type="reported")
    completions = _FakeCompletions(_response(parsed))
    OpenAISummariser(AIConfig(max_input_chars=10), client=_client(completions)).summarise_article(
        publication="P", title="T", text="x" * 50, is_preview=True)
    user = completions.kwargs["messages"][1]["content"]
    assert "x" * 10 in user and "x" * 11 not in user
    assert "PREVIEW ONLY" in user


def test_refusal_and_missing_output_are_errors_not_summaries() -> None:
    refused = OpenAISummariser(AIConfig(), client=_client(_FakeCompletions(_response(None, refusal="no"))))
    result = refused.summarise_article(publication="P", title="T", text="b", is_preview=False)
    assert result.summary is None and "declined" in result.error
    empty = OpenAISummariser(AIConfig(),
                             client=_client(_FakeCompletions(_response(None, finish_reason="length"))))
    result = empty.summarise_article(publication="P", title="T", text="b", is_preview=False)
    assert result.summary is None and "length" in result.error


def test_ai_service_outage_is_reported_not_raised() -> None:
    down = OpenAISummariser(AIConfig(), client=_client(_FakeCompletions(error=_connection_error())))
    result = down.summarise_article(publication="P", title="T", text="b", is_preview=False)
    assert result.summary is None and result.error == "AI service error: APIConnectionError"


def test_overview_validates_ids() -> None:
    parsed = Overview(top_stories=[TopStory(headline="H", summary="S", article_ids=[1, 99, 1])])
    summariser = OpenAISummariser(AIConfig(), client=_client(_FakeCompletions(_response(parsed))))
    items = [{"id": 1, "publication": "Variety", "title": "T", "summary": "S"}]
    assert [s.article_ids for s in summariser.overview(items, limit=5)] == [[1]]


def test_validate_top_stories_never_reuses_ids_and_respects_limit() -> None:
    stories = [TopStory(headline="A", summary="s", article_ids=[1, 2]),
               TopStory(headline="B", summary="s", article_ids=[2]),
               TopStory(headline="C", summary="s", article_ids=[3]),
               TopStory(headline="D", summary="s", article_ids=[4])]
    clean = validate_top_stories(stories, {1, 2, 3, 4}, limit=2)
    assert [s.headline for s in clean] == ["A", "C"]
