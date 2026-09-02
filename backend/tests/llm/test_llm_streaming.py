"""app/llm/openai_compatible.py: streaming reassembles the provider's chunked
delta content into the same text a caller would get from a single completion.
"""
from types import SimpleNamespace

from app.llm import openai_compatible
from app.llm.base import LLMMessage
from app.llm.openai_compatible import OpenAICompatibleProvider


class _AsyncChunks:
    def __init__(self, chunks):
        self._chunks = iter(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration:
            raise StopAsyncIteration


class _Completions:
    def __init__(self, chunks):
        self._chunks = chunks
        self.kwargs = None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return _AsyncChunks(self._chunks)


class _Client:
    def __init__(self, chunks):
        self.chat = SimpleNamespace(completions=_Completions(chunks))


def _chunks():
    return [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content="hello"), finish_reason=None
                )
            ],
            usage=None,
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content=" world"), finish_reason="stop"
                )
            ],
            usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2),
        ),
        SimpleNamespace(choices=[], usage=None),
    ]


async def test_stream_yields_chunks_that_reassemble_into_the_full_text(monkeypatch):
    client = _Client(_chunks())
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", lambda **_kwargs: client)
    provider = OpenAICompatibleProvider(
        base_url="https://provider.test/v1", api_key="key", model="model"
    )

    stream = provider.stream([LLMMessage(role="user", content="hi")])
    assert "".join([part async for part in stream]) == "hello world"
