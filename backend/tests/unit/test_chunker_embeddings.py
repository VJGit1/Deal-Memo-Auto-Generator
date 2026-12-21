from types import SimpleNamespace

import pytest

from dmag import chunker
from dmag.models import DocChunk


def _response(size):
    return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0] * size)])


def _chunks():
    return [DocChunk(text, "doc.txt", 1, text) for text in ("first chunk", "second chunk")]


@pytest.mark.parametrize("first_model_failure", ["request", "dimension"])
def test_fallback_reembeds_every_chunk_and_pins_queries(monkeypatch, first_model_failure):
    monkeypatch.setattr(chunker, "EMBED_MODELS", ["first", "second"])
    monkeypatch.setattr(chunker, "EMBED_BATCH_SIZE", 1)
    calls = []

    def embed(_client, *, model, contents, **_options):
        calls.append((model, contents))
        if model == "second":
            return _response(2)
        if contents == "second chunk":
            if first_model_failure == "request":
                raise RuntimeError("Model request failed")
            return _response(4)
        return _response(3)

    monkeypatch.setattr(chunker, "embed_content", embed)
    index = chunker.Chunker(None)
    assert [len(vector) for _, vector in index.build_index(_chunks())] == [2, 2]
    assert index._embed_query("query") == [1.0, 1.0]
    assert calls == [
        ("first", "first chunk"), ("first", "second chunk"),
        ("second", "first chunk"), ("second", "second chunk"), ("second", "query"),
    ]


def test_query_dimension_change_uses_keyword_retrieval(monkeypatch):
    monkeypatch.setattr(chunker, "EMBED_MODELS", ["first"])
    monkeypatch.setattr(chunker, "EMBED_BATCH_SIZE", 1)
    monkeypatch.delenv("STRICT_EMBED", raising=False)
    monkeypatch.setattr(
        chunker, "embed_content",
        lambda _client, *, contents, **_options: _response(2 if contents == "query" else 3),
    )
    index = chunker.Chunker(None)
    index.build_index(_chunks())
    assert index._dense_retrieve("query", 2) == []
    assert index.retrieve_top_k("query", 2)
