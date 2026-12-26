"""pgvector cosine retrieval for indexed ColdChain Sentinel knowledge chunks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import DocumentChunk
from coldchain_sentinel.rag.config import IngestionSettings
from coldchain_sentinel.rag.embeddings import OllamaEmbedder, validate_embedding_batch


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    citation_id: str
    chunk_id: int
    source_path: str
    source_name: str
    section_title: str | None
    chunk_index: int
    chunk_text: str
    relevance: float


EmbedQuery = Callable[[str], list[float]]


def retrieve_chunks(
    query: str,
    session: Session,
    settings: IngestionSettings,
    *,
    embed_query: EmbedQuery | None = None,
    source_path_prefixes: tuple[str, ...] = (),
    source_paths: tuple[str, ...] = (),
) -> list[RetrievedChunk]:
    """Embed a query and return the top relevant persisted chunks.

    ``RAG_RELEVANCE_THRESHOLD`` is a cosine similarity threshold in [0, 1].
    pgvector's cosine distance is ``1 - cosine_similarity``.
    """
    normalized_query = query.strip()
    if not normalized_query:
        return []

    if embed_query is None:
        def default_embed_query(value: str) -> list[float]:
            return OllamaEmbedder(settings).embed_texts([value])[0]

        embedding_function = default_embed_query
    else:
        embedding_function = embed_query
    query_vector = validate_embedding_batch(
        [embedding_function(normalized_query)], expected_count=1
    )[0]

    distance = DocumentChunk.embedding.cosine_distance(query_vector)
    minimum_similarity = settings.relevance_threshold
    statement = select(DocumentChunk, distance.label("cosine_distance")).where(
        distance <= 1.0 - minimum_similarity
    )
    source_conditions = [
        DocumentChunk.source_path.startswith(prefix, autoescape=True, escape="!")
        for prefix in source_path_prefixes
    ]
    if source_paths:
        source_conditions.append(DocumentChunk.source_path.in_(source_paths))
    if source_conditions:
        statement = statement.where(or_(*source_conditions))
    rows = session.execute(statement.order_by(distance).limit(settings.retrieval_top_k)).all()

    retrieved: list[RetrievedChunk] = []
    for row in rows:
        chunk, cosine_distance = row[0], float(row[1])
        relevance = 1.0 - cosine_distance
        if relevance < minimum_similarity:
            continue
        retrieved.append(
            RetrievedChunk(
                citation_id=f"C{len(retrieved) + 1}",
                chunk_id=chunk.chunk_id,
                source_path=chunk.source_path,
                source_name=chunk.source_name,
                section_title=chunk.section_title,
                chunk_index=chunk.chunk_index,
                chunk_text=chunk.chunk_text,
                relevance=relevance,
            )
        )
    return retrieved
