"""Tests for local Ollama embedding request handling."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from coldchain_sentinel.rag.config import IngestionSettings
from coldchain_sentinel.rag.embeddings import (
    EMBEDDING_DIMENSIONS,
    EmbeddingGenerationError,
    OllamaEmbedder,
)


def _settings(batch_size=2):
    return IngestionSettings(
        project_root=Path("."),
        ollama_base_url="http://localhost:11434",
        embedding_model="nomic-embed-text",
        ollama_timeout_seconds=10,
        embedding_batch_size=batch_size,
        chunk_size_chars=100,
        chunk_overlap_chars=10,
    )


class _Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


def _vectors(count, size=EMBEDDING_DIMENSIONS):
    return [[0.25] * size for _ in range(count)]


def test_ollama_embeddings_are_batched_and_keep_order():
    calls = []

    def opener(request, *, timeout):
        body = json.loads(request.data)
        calls.append((request.full_url, body, timeout))
        return _Response(json.dumps({"embeddings": _vectors(len(body["input"]))}).encode())

    result = OllamaEmbedder(_settings(2), opener=opener).embed_texts(["one", "two", "three"])

    assert len(result) == 3
    assert [len(batch[1]["input"]) for batch in calls] == [2, 1]
    assert all(batch[1]["model"] == "nomic-embed-text" for batch in calls)
    assert all(batch[0] == "http://localhost:11434/api/embed" for batch in calls)


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"embeddings": _vectors(1, 767)}, "dimensions"),
        ({"embeddings": []}, "number of embeddings"),
        ({}, "missing 'embeddings'"),
        ({"embeddings": [[float("nan")] * EMBEDDING_DIMENSIONS]}, "non-finite"),
    ],
)
def test_ollama_rejects_invalid_response(payload, message):
    embedder = OllamaEmbedder(
        _settings(), opener=lambda *_args, **_kwargs: _Response(json.dumps(payload).encode())
    )

    with pytest.raises(EmbeddingGenerationError, match=message):
        embedder.embed_texts(["input"])


def test_ollama_connection_failure_is_actionable():
    def opener(*_args, **_kwargs):
        raise URLError("offline")

    with pytest.raises(EmbeddingGenerationError, match="Could not connect"):
        OllamaEmbedder(_settings(), opener=opener).embed_texts(["input"])


def test_ollama_rejects_malformed_json():
    embedder = OllamaEmbedder(
        _settings(), opener=lambda *_args, **_kwargs: _Response(b"not-json")
    )

    with pytest.raises(EmbeddingGenerationError, match="malformed JSON"):
        embedder.embed_texts(["input"])


def test_ollama_reports_http_errors_without_response_body():
    def opener(*_args, **_kwargs):
        raise HTTPError("http://localhost:11434/api/embed", 503, "Unavailable", {}, None)

    with pytest.raises(EmbeddingGenerationError, match="HTTP status 503"):
        OllamaEmbedder(_settings(), opener=opener).embed_texts(["input"])
