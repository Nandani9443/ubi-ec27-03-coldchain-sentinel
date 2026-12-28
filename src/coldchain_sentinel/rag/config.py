"""Environment-backed RAG ingestion settings."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


class RagConfigurationError(ValueError):
    """Raised when RAG ingestion settings are invalid."""


@dataclass(frozen=True, slots=True)
class IngestionSettings:
    project_root: Path
    ollama_base_url: str
    embedding_model: str
    ollama_timeout_seconds: float
    embedding_batch_size: int
    chunk_size_chars: int
    chunk_overlap_chars: int
    chat_model: str = "qwen2.5:7b"
    chat_timeout_seconds: float = 240
    chat_temperature: float = 0.1
    retrieval_top_k: int = 5
    relevance_threshold: float = 0.35


def _positive_float(name: str, default: str) -> float:
    value = os.getenv(name, default).strip()
    try:
        parsed = float(value)
    except ValueError:
        raise RagConfigurationError(f"{name} must be a number.") from None
    if not math.isfinite(parsed) or parsed <= 0:
        raise RagConfigurationError(f"{name} must be greater than zero.")
    return parsed


def _positive_int(name: str, default: str) -> int:
    value = os.getenv(name, default).strip()
    try:
        parsed = int(value)
    except ValueError:
        raise RagConfigurationError(f"{name} must be an integer.") from None
    if parsed <= 0:
        raise RagConfigurationError(f"{name} must be greater than zero.")
    return parsed


def _nonnegative_int(name: str, default: str) -> int:
    value = os.getenv(name, default).strip()
    try:
        parsed = int(value)
    except ValueError:
        raise RagConfigurationError(f"{name} must be an integer.") from None
    if parsed < 0:
        raise RagConfigurationError(f"{name} must be zero or greater.")
    return parsed


def _bounded_float(name: str, default: str, *, minimum: float, maximum: float) -> float:
    value = os.getenv(name, default).strip()
    try:
        parsed = float(value)
    except ValueError:
        raise RagConfigurationError(f"{name} must be a number.") from None
    if not math.isfinite(parsed) or not minimum <= parsed <= maximum:
        raise RagConfigurationError(f"{name} must be between {minimum} and {maximum}.")
    return parsed


def _bounded_int(name: str, default: str, *, minimum: int, maximum: int) -> int:
    value = os.getenv(name, default).strip()
    try:
        parsed = int(value)
    except ValueError:
        raise RagConfigurationError(f"{name} must be an integer.") from None
    if not minimum <= parsed <= maximum:
        raise RagConfigurationError(f"{name} must be between {minimum} and {maximum}.")
    return parsed


def load_ingestion_settings(project_root: Path | None = None) -> IngestionSettings:
    """Load root ``.env`` defaults without overriding process environment values."""
    configured_root = os.getenv("COLDCHAIN_PROJECT_ROOT")
    root = (project_root or (Path(configured_root) if configured_root else _PROJECT_ROOT)).resolve()
    load_dotenv(root / ".env", override=False)

    base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/")
    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise RagConfigurationError(
            "OLLAMA_BASE_URL must be an absolute HTTP or HTTPS URL."
        )

    embedding_model = os.getenv("OLLAMA_EMBEDDING_MODEL", "nomic-embed-text").strip()
    if not embedding_model:
        raise RagConfigurationError("OLLAMA_EMBEDDING_MODEL must not be empty.")

    chat_model = os.getenv("OLLAMA_CHAT_MODEL", "qwen2.5:7b").strip()
    if not chat_model:
        raise RagConfigurationError("OLLAMA_CHAT_MODEL must not be empty.")

    chunk_size = _positive_int("RAG_CHUNK_SIZE_CHARS", "1200")
    overlap = _nonnegative_int("RAG_CHUNK_OVERLAP_CHARS", "200")
    if overlap < 0 or overlap >= chunk_size:
        raise RagConfigurationError(
            "RAG_CHUNK_OVERLAP_CHARS must be non-negative and smaller than "
            "RAG_CHUNK_SIZE_CHARS."
        )

    return IngestionSettings(
        project_root=root,
        ollama_base_url=base_url,
        embedding_model=embedding_model,
        ollama_timeout_seconds=_positive_float("OLLAMA_TIMEOUT_SECONDS", "120"),
        embedding_batch_size=_positive_int("OLLAMA_EMBED_BATCH_SIZE", "32"),
        chunk_size_chars=chunk_size,
        chunk_overlap_chars=overlap,
        chat_model=chat_model,
        chat_timeout_seconds=_positive_float("OLLAMA_CHAT_TIMEOUT_SECONDS", "240"),
        chat_temperature=_bounded_float(
            "OLLAMA_CHAT_TEMPERATURE", "0.1", minimum=0, maximum=2
        ),
        retrieval_top_k=_bounded_int("RAG_RETRIEVAL_TOP_K", "5", minimum=1, maximum=20),
        relevance_threshold=_bounded_float(
            "RAG_RELEVANCE_THRESHOLD", "0.35", minimum=0, maximum=1
        ),
    )
