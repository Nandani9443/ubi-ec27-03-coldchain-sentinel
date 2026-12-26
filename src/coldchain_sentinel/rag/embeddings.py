"""HTTP integration with the local Ollama embedding endpoint."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from coldchain_sentinel.rag.config import IngestionSettings

EMBEDDING_DIMENSIONS = 768


class EmbeddingGenerationError(RuntimeError):
    """Raised when Ollama cannot produce a valid embedding batch."""


def validate_embedding_batch(
    values: object,
    *,
    expected_count: int,
) -> list[list[float]]:
    """Validate Ollama's vectors and normalize finite numeric values to floats."""
    if not isinstance(values, list) or len(values) != expected_count:
        raise EmbeddingGenerationError(
            f"Ollama returned an unexpected number of embeddings; expected {expected_count}."
        )

    checked: list[list[float]] = []
    for index, vector in enumerate(values):
        if not isinstance(vector, list) or len(vector) != EMBEDDING_DIMENSIONS:
            actual = len(vector) if isinstance(vector, list) else "non-array"
            raise EmbeddingGenerationError(
                f"Embedding {index} has {actual} dimensions; expected {EMBEDDING_DIMENSIONS}."
            )
        normalized: list[float] = []
        for value in vector:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise EmbeddingGenerationError(
                    f"Embedding {index} contains a non-numeric value."
                )
            number = float(value)
            if not math.isfinite(number):
                raise EmbeddingGenerationError(
                    f"Embedding {index} contains a non-finite numeric value."
                )
            normalized.append(number)
        checked.append(normalized)
    return checked


class OllamaEmbedder:
    """Generate local embeddings using Ollama ``POST /api/embed`` in batches."""

    def __init__(
        self,
        settings: IngestionSettings,
        *,
        opener: Callable[..., object] = urlopen,
    ) -> None:
        self._settings = settings
        self._opener = opener

    def _embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        request_body = json.dumps(
            {"model": self._settings.embedding_model, "input": list(texts)}
        ).encode("utf-8")
        request = Request(
            f"{self._settings.ollama_base_url}/api/embed",
            data=request_body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            response_context = self._opener(
                request, timeout=self._settings.ollama_timeout_seconds
            )
            with response_context as response:  # type: ignore[attr-defined]
                response_body = response.read()
        except HTTPError as exc:
            raise EmbeddingGenerationError(
                f"Ollama embedding request failed with HTTP status {exc.code}."
            ) from None
        except (URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            suffix = f" ({type(reason).__name__})" if reason is not None else ""
            raise EmbeddingGenerationError(
                f"Could not connect to the configured Ollama embedding endpoint{suffix}."
            ) from None

        try:
            payload = json.loads(response_body)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            raise EmbeddingGenerationError("Ollama returned malformed JSON.") from None
        if not isinstance(payload, dict) or "embeddings" not in payload:
            raise EmbeddingGenerationError("Ollama response is missing 'embeddings'.")
        return validate_embedding_batch(payload["embeddings"], expected_count=len(texts))

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed input texts in configured batches while preserving input order."""
        if not texts:
            return []
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise EmbeddingGenerationError("Embedding inputs must be non-empty strings.")

        output: list[list[float]] = []
        size = self._settings.embedding_batch_size
        for start in range(0, len(texts), size):
            output.extend(self._embed_batch(texts[start : start + size]))
        return output
