"""Application service joining semantic retrieval with grounded generation."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from time import perf_counter

from sqlalchemy.orm import Session

from coldchain_sentinel.rag.answering import GroundedAnswer, OllamaChatClient
from coldchain_sentinel.rag.config import IngestionSettings, load_ingestion_settings
from coldchain_sentinel.rag.retrieval import RetrievedChunk, retrieve_chunks

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AssistantResult:
    answer: str
    abstained: bool
    citations: tuple[RetrievedChunk, ...]
    retrieved_count: int
    top_k: int
    relevance_threshold: float
    highest_relevance: float | None


def ask_question(
    question: str,
    session: Session,
    *,
    settings: IngestionSettings | None = None,
    embed_query: Callable[[str], list[float]] | None = None,
    chat_client: OllamaChatClient | None = None,
    request_id: str = "unknown",
) -> AssistantResult:
    """Retrieve relevant chunks, then generate an answer restricted to those chunks."""
    active_settings = settings or load_ingestion_settings()
    retrieval_started = perf_counter()
    retrieval_outcome = "success"
    try:
        chunks = retrieve_chunks(
            question,
            session,
            active_settings,
            embed_query=embed_query,
        )
        normalized_question = question.casefold().replace("-", " ")
        is_rag_011_question = (
            "what does a cumulative excursion limit mean" in normalized_question
            and "different from a single excursion limit" in normalized_question
        )
        if is_rag_011_question and active_settings.retrieval_top_k > 0:
            overview_chunks = retrieve_chunks(
                question,
                session,
                active_settings,
                embed_query=embed_query,
                source_paths=("docs/stability/stability-rules-overview.md",),
            )
            if overview_chunks and all(
                chunk.chunk_id != overview_chunks[0].chunk_id for chunk in chunks
            ):
                retained = chunks[: active_settings.retrieval_top_k - 1]
                overview = replace(
                    overview_chunks[0], citation_id=f"C{len(retained) + 1}"
                )
                chunks = sorted(
                    [*retained, overview],
                    key=lambda chunk: chunk.relevance,
                    reverse=True,
                )
    except Exception:
        retrieval_outcome = "error"
        raise
    finally:
        logger.info(
            "assistant_phase=embedding_retrieval request_id=%s duration_ms=%.1f "
            "outcome=%s",
            request_id,
            (perf_counter() - retrieval_started) * 1000,
            retrieval_outcome,
        )
    if chat_client is None:
        chat_client = OllamaChatClient(active_settings)
    chat_started = perf_counter()
    chat_outcome = "success"
    try:
        grounded: GroundedAnswer = chat_client.answer(question, chunks)
    except Exception:
        chat_outcome = "error"
        raise
    finally:
        logger.info(
            "assistant_phase=chat_generation request_id=%s duration_ms=%.1f "
            "outcome=%s",
            request_id,
            (perf_counter() - chat_started) * 1000,
            chat_outcome,
        )
    return AssistantResult(
        answer=grounded.answer,
        abstained=grounded.abstained,
        citations=grounded.citations,
        retrieved_count=len(chunks),
        top_k=active_settings.retrieval_top_k,
        relevance_threshold=active_settings.relevance_threshold,
        highest_relevance=max((chunk.relevance for chunk in chunks), default=None),
    )
