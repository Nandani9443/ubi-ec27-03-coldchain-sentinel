"""Unit tests for managed Markdown discovery and chunking."""

from __future__ import annotations

import hashlib

from coldchain_sentinel.rag.config import IngestionSettings
from coldchain_sentinel.rag.documents import (
    chunk_markdown,
    discover_markdown_documents,
    read_markdown_document,
)


def _settings(root, *, chunk_size=120, overlap=20):
    return IngestionSettings(
        project_root=root,
        ollama_base_url="http://localhost:11434",
        embedding_model="nomic-embed-text",
        ollama_timeout_seconds=30,
        embedding_batch_size=4,
        chunk_size_chars=chunk_size,
        chunk_overlap_chars=overlap,
    )


def test_discovery_is_recursive_and_limited_to_managed_markdown(tmp_path):
    stability = tmp_path / "docs" / "stability" / "nested"
    sop = tmp_path / "docs" / "sop"
    unrelated = tmp_path / "docs" / "architecture"
    stability.mkdir(parents=True)
    sop.mkdir(parents=True)
    unrelated.mkdir(parents=True)
    (stability / "rules.MD").write_text("rules", encoding="utf-8")
    (sop / "handling.md").write_text("handling", encoding="utf-8")
    (unrelated / "ignored.md").write_text("ignored", encoding="utf-8")
    (sop / "notes.txt").write_text("ignored", encoding="utf-8")

    paths = discover_markdown_documents(tmp_path)

    assert [path.relative_to(tmp_path).as_posix() for path in paths] == [
        "docs/sop/handling.md",
        "docs/stability/nested/rules.MD",
    ]


def test_heading_context_paragraphs_and_chunk_indices_are_deterministic(tmp_path):
    source = tmp_path / "docs" / "stability" / "rules.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        "# Product\n\nIntro text.\n\n## Storage\n\n"
        + ("A meaningful paragraph with several words. " * 5)
        + "\n\n### Excursions\n\nHigh and low limits are described here.",
        encoding="utf-8",
    )
    settings = _settings(tmp_path, chunk_size=100, overlap=15)

    first = read_markdown_document(source, tmp_path, settings)
    second = read_markdown_document(source, tmp_path, settings)

    assert first == second
    assert [chunk.chunk_index for chunk in first.chunks] == list(range(len(first.chunks)))
    assert {chunk.section_title for chunk in first.chunks} == {
        "Product",
        "Product > Storage",
        "Product > Storage > Excursions",
    }
    assert all(len(chunk.chunk_text) <= 100 for chunk in first.chunks)
    assert first.source_path == "docs/stability/rules.md"
    assert first.source_name == "rules.md"
    assert first.content_checksum == hashlib.sha256(source.read_bytes()).hexdigest()


def test_documents_without_headings_and_long_paragraphs_are_chunked():
    text = "A long sentence with words. " * 30

    chunks = chunk_markdown(text, chunk_size_chars=80, overlap_chars=12)

    assert chunks
    assert all(title is None for title, _ in chunks)
    assert all(len(content) <= 80 for _, content in chunks)
    assert "A long sentence" in " ".join(content for _, content in chunks)
