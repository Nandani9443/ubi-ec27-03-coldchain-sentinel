"""Authenticated, read-only knowledge assistant endpoint."""

import logging
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from coldchain_sentinel.api.assistant_schemas import (
    AssistantAskRequest,
    AssistantAskResponse,
    AssistantCitation,
    AssistantRetrievalMetadata,
)
from coldchain_sentinel.api.assistant_service import ask_question
from coldchain_sentinel.api.dependencies import get_current_user, get_db_session
from coldchain_sentinel.database.models import User
from coldchain_sentinel.rag.answering import AnswerGenerationError
from coldchain_sentinel.rag.config import RagConfigurationError
from coldchain_sentinel.rag.embeddings import EmbeddingGenerationError

router = APIRouter(prefix="/assistant", tags=["assistant"])
logger = logging.getLogger(__name__)


@router.post("/ask", response_model=AssistantAskResponse)
def ask(
    request: AssistantAskRequest,
    http_request: Request,
    _current_user: User = Depends(get_current_user),
    session: Session = Depends(get_db_session),
) -> AssistantAskResponse:
    """Answer a question from retrieved knowledge chunks, or safely abstain."""
    started = perf_counter()
    request_id = getattr(http_request.state, "request_id", "unknown")
    outcome = "success"
    try:
        result = ask_question(request.question, session, request_id=request_id)
        response = AssistantAskResponse(
            answer=result.answer,
            abstained=result.abstained,
            citations=[
                AssistantCitation(
                    citation_id=chunk.citation_id,
                    chunk_id=chunk.chunk_id,
                    source_path=chunk.source_path,
                    source_name=chunk.source_name,
                    section_title=chunk.section_title,
                    chunk_index=chunk.chunk_index,
                    relevance=chunk.relevance,
                    excerpt=chunk.chunk_text[:500],
                )
                for chunk in result.citations
            ],
            retrieval=AssistantRetrievalMetadata(
                retrieved_count=result.retrieved_count,
                top_k=result.top_k,
                relevance_threshold=result.relevance_threshold,
                highest_relevance=result.highest_relevance,
            ),
        )
        return response
    except (EmbeddingGenerationError, AnswerGenerationError, RagConfigurationError) as exc:
        outcome = "assistant_unavailable"
        logger.exception(
            "assistant request failed request_id=%s exception_type=%s",
            request_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The knowledge assistant is temporarily unavailable.",
        ) from None
    except SQLAlchemyError as exc:
        outcome = "database_unavailable"
        logger.exception(
            "assistant database request failed request_id=%s exception_type=%s",
            request_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Knowledge search is temporarily unavailable.",
        ) from None
    finally:
        logger.info(
            "assistant_phase=total request_id=%s duration_ms=%.1f outcome=%s",
            request_id,
            (perf_counter() - started) * 1000,
            outcome,
        )


__all__ = ["router"]
