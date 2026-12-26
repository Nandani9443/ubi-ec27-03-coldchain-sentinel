"""PostgreSQL-backed ingestion idempotency and transaction tests."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import DocumentChunk
from coldchain_sentinel.rag.config import IngestionSettings
from coldchain_sentinel.rag.embeddings import EMBEDDING_DIMENSIONS
from coldchain_sentinel.rag.ingestion import ingest_knowledge_base


def _settings(root: Path) -> IngestionSettings:
    return IngestionSettings(
        project_root=root,
        ollama_base_url="http://localhost:11434",
        embedding_model="nomic-embed-text",
        ollama_timeout_seconds=30,
        embedding_batch_size=8,
        chunk_size_chars=160,
        chunk_overlap_chars=20,
    )


def _scope_factory(connection):
    @contextmanager
    def scope():
        with Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            autoflush=False,
            expire_on_commit=False,
        ) as session:
            with session.begin():
                yield session

    return scope


def _assert_document_chunks_table(connection) -> None:
    if "document_chunks" not in inspect(connection).get_table_names():
        pytest.fail(
            "Isolated PostgreSQL test database lacks the document_chunks migration; "
            "apply Alembic head to localhost:5433/coldchain_test first."
        )


def _rows(connection, source_path: str) -> list[DocumentChunk]:
    with Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    ) as session:
        return list(
            session.scalars(
                select(DocumentChunk)
                .where(DocumentChunk.source_path == source_path)
                .order_by(DocumentChunk.chunk_index)
            )
        )


def _make_corpus(root: Path, file_name: str, text: str) -> Path:
    for relative in ("docs/stability", "docs/sop"):
        (root / relative).mkdir(parents=True, exist_ok=True)
    source = root / "docs" / "sop" / file_name
    source.write_text(text, encoding="utf-8")
    return source


def _fake_embedder(texts):
    return [[0.125] * EMBEDDING_DIMENSIONS for _ in texts]


def test_new_updated_and_unchanged_documents_are_checksum_idempotent(
    isolated_postgres_connection, tmp_path
):
    connection = isolated_postgres_connection
    _assert_document_chunks_table(connection)
    file_name = f"rag-{uuid4().hex}.md"
    source = _make_corpus(tmp_path, file_name, "# First\n\nOriginal source text.")
    source_path = source.relative_to(tmp_path).as_posix()
    scope = _scope_factory(connection)
    embed_calls = []

    def embed(texts):
        embed_calls.append(tuple(texts))
        return _fake_embedder(texts)

    first = ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=embed,
        session_scope_factory=scope,
    )
    original_rows = _rows(connection, source_path)
    assert first.new == 1 and first.chunks_inserted == 1
    assert len(original_rows) == 1

    second = ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=embed,
        session_scope_factory=scope,
    )
    assert second.unchanged == 1 and second.chunks_inserted == 0
    assert len(embed_calls) == 1

    source.write_text("# Revised\n\nUpdated source text.", encoding="utf-8")
    third = ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=embed,
        session_scope_factory=scope,
    )
    revised_rows = _rows(connection, source_path)
    assert third.updated == 1 and third.chunks_inserted == 1
    assert len(revised_rows) == 1
    assert revised_rows[0].content_checksum != original_rows[0].content_checksum
    assert revised_rows[0].chunk_text != original_rows[0].chunk_text
    assert len(embed_calls) == 2


def test_removed_documents_are_deleted_only_from_managed_directories(
    isolated_postgres_connection, tmp_path
):
    connection = isolated_postgres_connection
    _assert_document_chunks_table(connection)
    file_name = f"removed-{uuid4().hex}.md"
    source = _make_corpus(tmp_path, file_name, "# Temporary\n\nThis will be removed.")
    scope = _scope_factory(connection)
    ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=_fake_embedder,
        session_scope_factory=scope,
    )
    unmanaged_path = f"docs/architecture/{uuid4().hex}.md"
    with scope() as session:
        session.add(
            DocumentChunk(
                source_path=unmanaged_path,
                source_name="keep.md",
                content_checksum="a" * 64,
                chunk_index=0,
                section_title=None,
                chunk_text="Unmanaged records must be retained.",
                embedding=[0.25] * EMBEDDING_DIMENSIONS,
            )
        )
    source.unlink()

    report = ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=_fake_embedder,
        session_scope_factory=scope,
    )

    assert report.removed == 1
    assert not _rows(connection, f"docs/sop/{file_name}")
    assert len(_rows(connection, unmanaged_path)) == 1


def test_embedding_failure_preserves_previously_indexed_document(
    isolated_postgres_connection, tmp_path
):
    connection = isolated_postgres_connection
    _assert_document_chunks_table(connection)
    file_name = f"embedding-failure-{uuid4().hex}.md"
    source = _make_corpus(tmp_path, file_name, "# Stable\n\nPreviously indexed text.")
    source_path = source.relative_to(tmp_path).as_posix()
    scope = _scope_factory(connection)
    ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=_fake_embedder,
        session_scope_factory=scope,
    )
    previous = _rows(connection, source_path)
    source.write_text("# Changed\n\nNew text cannot be embedded.", encoding="utf-8")

    def fail_embedding(_texts):
        raise RuntimeError("synthetic embedding outage")

    report = ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=fail_embedding,
        session_scope_factory=scope,
    )

    current = _rows(connection, source_path)
    assert report.failed == 1
    assert len(current) == len(previous) == 1
    assert current[0].content_checksum == previous[0].content_checksum
    assert current[0].chunk_text == previous[0].chunk_text


def test_database_replacement_failure_rolls_back_old_chunk_deletion(
    isolated_postgres_connection, tmp_path
):
    connection = isolated_postgres_connection
    _assert_document_chunks_table(connection)
    file_name = f"database-failure-{uuid4().hex}.md"
    source = _make_corpus(tmp_path, file_name, "# Stable\n\nPreviously indexed text.")
    source_path = source.relative_to(tmp_path).as_posix()
    scope = _scope_factory(connection)
    ingest_knowledge_base(
        project_root=tmp_path,
        settings=_settings(tmp_path),
        embedder=_fake_embedder,
        session_scope_factory=scope,
    )
    previous = _rows(connection, source_path)
    source.write_text("# Changed\n\nReplacement will fail at flush.", encoding="utf-8")

    def fail_new_chunk(session, _flush_context, _instances):
        if any(isinstance(item, DocumentChunk) for item in session.new):
            raise RuntimeError("synthetic database failure")

    event.listen(Session, "before_flush", fail_new_chunk)
    try:
        report = ingest_knowledge_base(
            project_root=tmp_path,
            settings=_settings(tmp_path),
            embedder=_fake_embedder,
            session_scope_factory=scope,
        )
    finally:
        event.remove(Session, "before_flush", fail_new_chunk)

    current = _rows(connection, source_path)
    assert report.failed == 1
    assert len(current) == len(previous) == 1
    assert current[0].content_checksum == previous[0].content_checksum
    assert current[0].chunk_text == previous[0].chunk_text
