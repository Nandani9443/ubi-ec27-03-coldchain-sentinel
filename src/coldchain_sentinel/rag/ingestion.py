"""Idempotent ingestion of the managed Markdown knowledge corpus."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import DocumentChunk
from coldchain_sentinel.database.session import session_scope
from coldchain_sentinel.rag.config import IngestionSettings, load_ingestion_settings
from coldchain_sentinel.rag.documents import (
    SourceDocument,
    discover_markdown_documents,
    is_managed_source_path,
    read_markdown_document,
)
from coldchain_sentinel.rag.embeddings import OllamaEmbedder, validate_embedding_batch


@dataclass(frozen=True, slots=True)
class DocumentFailure:
    source_path: str
    message: str


@dataclass(slots=True)
class IngestionReport:
    discovered: int = 0
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    chunks_inserted: int = 0
    chunks_planned: int = 0
    would_remove: int = 0
    dry_run: bool = False
    failures: list[DocumentFailure] = field(default_factory=list)


Embedder = Callable[[Sequence[str]], list[list[float]]]
SessionScope = Callable[[], AbstractContextManager[Session]]
ProgressCallback = Callable[[str], None]


def _managed_path_filter():
    return or_(
        DocumentChunk.source_path.like("docs/stability/%"),
        DocumentChunk.source_path.like("docs/sop/%"),
    )


def _snapshot_index(session: Session) -> dict[str, tuple[str, int]]:
    rows = session.execute(
        select(
            DocumentChunk.source_path,
            DocumentChunk.content_checksum,
            func.count(DocumentChunk.chunk_id),
        )
        .where(_managed_path_filter())
        .group_by(DocumentChunk.source_path, DocumentChunk.content_checksum)
    ).all()
    snapshot: dict[str, tuple[str, int]] = {}
    for source_path, checksum, count in rows:
        if not is_managed_source_path(source_path):
            continue
        if source_path in snapshot:
            # Mixed versions should be treated as changed and repaired on ingestion.
            snapshot[source_path] = ("", snapshot[source_path][1] + count)
        else:
            snapshot[source_path] = (checksum, count)
    return snapshot


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)


def _append_failure(
    report: IngestionReport,
    source_path: str,
    exc: Exception,
) -> None:
    report.failed += 1
    if isinstance(exc, SQLAlchemyError):
        message = f"Database operation failed ({type(exc).__name__})."
    else:
        message = f"{type(exc).__name__}: {exc}"
    report.failures.append(
        DocumentFailure(source_path=source_path, message=message)
    )


def ingest_knowledge_base(
    *,
    project_root: Path | None = None,
    settings: IngestionSettings | None = None,
    dry_run: bool = False,
    embedder: Embedder | None = None,
    session_scope_factory: SessionScope = session_scope,
    progress: ProgressCallback | None = None,
) -> IngestionReport:
    """Discover, embed and transactionally synchronize managed Markdown sources.

    Embeddings for all changed documents are generated before any index mutation.
    Each document replacement is one transaction. Removed files are deleted only
    after every discovered source has been read, embedded and persisted successfully.
    """
    active_settings = settings or load_ingestion_settings(project_root)
    root = (project_root or active_settings.project_root).resolve()
    report = IngestionReport(dry_run=dry_run)
    paths = discover_markdown_documents(root)
    report.discovered = len(paths)
    _emit(progress, f"Discovered {len(paths)} managed Markdown document(s).")

    # Read current metadata only; embedding vectors and text are never loaded here.
    with session_scope_factory() as session:
        indexed = _snapshot_index(session)

    discovered_paths: set[str] = set()
    new_documents: list[SourceDocument] = []
    updated_documents: list[SourceDocument] = []
    for path in paths:
        try:
            document = read_markdown_document(path, root, active_settings)
            discovered_paths.add(document.source_path)
        except Exception as exc:
            # The path was discovered, so a read failure must never imply deletion.
            try:
                source_path = path.resolve().relative_to(root).as_posix()
            except ValueError:
                source_path = path.name
            discovered_paths.add(source_path)
            _append_failure(report, source_path, exc)
            continue

        old = indexed.get(document.source_path)
        if old is not None and old[0] == document.content_checksum and old[1] == len(document.chunks):
            report.unchanged += 1
            continue
        if old is None:
            new_documents.append(document)
        else:
            updated_documents.append(document)

    report.chunks_planned = sum(
        len(document.chunks) for document in (*new_documents, *updated_documents)
    )
    stale_paths = sorted(
        source_path
        for source_path in indexed
        if is_managed_source_path(source_path) and source_path not in discovered_paths
    )
    report.would_remove = len(stale_paths)

    if dry_run:
        report.new = len(new_documents)
        report.updated = len(updated_documents)
        _emit(progress, "Dry run: no embeddings or database changes were made.")
        return report

    if new_documents or updated_documents:
        active_embedder = embedder or OllamaEmbedder(active_settings).embed_texts
        documents = [*new_documents, *updated_documents]
        new_paths = {document.source_path for document in new_documents}
        all_chunks = [chunk for document in documents for chunk in document.chunks]
        try:
            vectors = validate_embedding_batch(
                active_embedder([chunk.chunk_text for chunk in all_chunks]),
                expected_count=len(all_chunks),
            )
        except Exception as exc:
            for document in documents:
                _append_failure(report, document.source_path, exc)
            _emit(progress, f"Embedding failed for {len(documents)} document(s).")
            return report

        vector_offset = 0
        for document in documents:
            count = len(document.chunks)
            document_vectors = vectors[vector_offset : vector_offset + count]
            vector_offset += count
            try:
                with session_scope_factory() as session:
                    session.execute(
                        delete(DocumentChunk).where(
                            DocumentChunk.source_path == document.source_path
                        )
                    )
                    session.add_all(
                        [
                            DocumentChunk(
                                source_path=chunk.source_path,
                                source_name=chunk.source_name,
                                content_checksum=chunk.content_checksum,
                                chunk_index=chunk.chunk_index,
                                section_title=chunk.section_title,
                                chunk_text=chunk.chunk_text,
                                embedding=vector,
                            )
                            for chunk, vector in zip(
                                document.chunks, document_vectors, strict=True
                            )
                        ]
                    )
                report.chunks_inserted += count
                if document.source_path in new_paths:
                    report.new += 1
                else:
                    report.updated += 1
            except Exception as exc:
                _append_failure(report, document.source_path, exc)
                _emit(progress, f"Failed to replace {document.source_path}.")
            else:
                _emit(progress, f"Indexed {document.source_path} ({count} chunks).")

    if stale_paths and report.failed == 0:
        try:
            with session_scope_factory() as session:
                result = session.execute(
                    delete(DocumentChunk).where(
                        DocumentChunk.source_path.in_(stale_paths),
                        _managed_path_filter(),
                    )
                )
                # Count documents, not deleted rows; use the pre-ingestion snapshot.
                del result
            report.removed = len(stale_paths)
            _emit(progress, f"Removed {report.removed} stale managed document(s).")
        except Exception as exc:
            _append_failure(report, "<managed-corpus-cleanup>", exc)
    elif stale_paths:
        _emit(progress, "Skipped stale-document cleanup because another source failed.")

    return report
