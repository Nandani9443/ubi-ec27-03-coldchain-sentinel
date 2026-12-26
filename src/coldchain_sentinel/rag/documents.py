"""Markdown discovery and deterministic heading-aware chunking."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from coldchain_sentinel.rag.config import IngestionSettings

_MANAGED_DIRECTORIES = ("docs/stability", "docs/sop")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


class DocumentDiscoveryError(RuntimeError):
    """Raised when a managed knowledge directory cannot be safely scanned."""


class DocumentReadError(RuntimeError):
    """Raised when a discovered Markdown file cannot be read or chunked."""


@dataclass(frozen=True, slots=True)
class SourceChunk:
    source_path: str
    source_name: str
    content_checksum: str
    chunk_index: int
    section_title: str | None
    chunk_text: str


@dataclass(frozen=True, slots=True)
class SourceDocument:
    source_path: str
    source_name: str
    content_checksum: str
    chunks: tuple[SourceChunk, ...]


def is_managed_source_path(source_path: str) -> bool:
    """Return whether a stored relative source path belongs to a managed corpus."""
    pure_path = PurePosixPath(source_path)
    if pure_path.is_absolute() or ".." in pure_path.parts:
        return False
    path = pure_path.as_posix()
    return any(path.startswith(f"{directory}/") for directory in _MANAGED_DIRECTORIES)


def discover_markdown_documents(project_root: Path) -> list[Path]:
    """Find only Markdown files recursively below the two managed directories."""
    root = project_root.resolve()
    managed_roots: list[Path] = []
    for relative_directory in _MANAGED_DIRECTORIES:
        directory = root / Path(*PurePosixPath(relative_directory).parts)
        if not directory.is_dir():
            raise DocumentDiscoveryError(
                f"Managed knowledge directory is missing: {relative_directory}"
            )
        managed_roots.append(directory.resolve())

    discovered: list[Path] = []
    for managed_root in managed_roots:
        for candidate in managed_root.rglob("*"):
            if candidate.suffix.lower() != ".md" or not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root) or not resolved.is_relative_to(managed_root):
                raise DocumentDiscoveryError(
                    f"Knowledge file resolves outside its managed directory: {candidate.name}"
                )
            discovered.append(resolved)
    return sorted(set(discovered), key=lambda path: path.relative_to(root).as_posix())


def _paragraphs(lines: list[str]) -> list[str]:
    """Split prose at blank lines while preserving fenced code blocks as units."""
    output: list[str] = []
    current: list[str] = []
    fence: str | None = None
    for line in lines:
        stripped = line.lstrip()
        marker = stripped[:3] if stripped.startswith(("```", "~~~")) else None
        if marker:
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            current.append(line)
            continue
        if not line.strip() and fence is None:
            paragraph = "\n".join(current).strip()
            if paragraph:
                output.append(paragraph)
            current = []
        else:
            current.append(line)
    paragraph = "\n".join(current).strip()
    if paragraph:
        output.append(paragraph)
    return output


def _split_long_text(text: str, limit: int, overlap: int) -> list[str]:
    """Split only oversized paragraphs, preferring word boundaries and overlap."""
    value = text.strip()
    if len(value) <= limit:
        return [value] if value else []

    pieces: list[str] = []
    start = 0
    while start < len(value):
        end = min(start + limit, len(value))
        if end < len(value):
            boundary = value.rfind(" ", start + max(1, limit // 2), end)
            if boundary > start:
                end = boundary
        piece = value[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= len(value):
            break

        next_start = max(start + 1, end - overlap)
        while next_start < end and not value[next_start - 1].isspace():
            next_start += 1
        start = next_start if next_start < end else end
    return pieces


def _overlap_tail(text: str, overlap: int) -> str:
    if overlap <= 0 or len(text) <= overlap:
        return text.strip() if overlap else ""
    tail = text[-overlap:]
    first_boundary = tail.find(" ")
    return tail[first_boundary + 1 :].strip() if first_boundary >= 0 else tail.strip()


def _chunk_section(
    section_title: str | None,
    paragraphs: list[str],
    *,
    chunk_size: int,
    overlap: int,
) -> list[str]:
    heading_prefix = f"# {section_title}\n\n" if section_title else ""
    if len(heading_prefix) >= chunk_size:
        heading_prefix = heading_prefix[: max(0, chunk_size // 2)].rstrip() + "\n\n"
    body_limit = max(1, chunk_size - len(heading_prefix))
    body_chunks: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            body_chunks.append(current.strip())
        current = ""

    for paragraph in paragraphs:
        if len(paragraph) > body_limit:
            flush()
            body_chunks.extend(_split_long_text(paragraph, body_limit, overlap))
            continue

        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= body_limit:
            current = candidate
            continue

        previous = current
        flush()
        tail = _overlap_tail(previous, overlap)
        current = f"{tail}\n\n{paragraph}" if tail else paragraph
        if len(current) > body_limit:
            # The overlap may consume the available room; keep the original paragraph intact.
            current = paragraph

    flush()
    return [f"{heading_prefix}{body}" for body in body_chunks]


def chunk_markdown(
    markdown: str,
    *,
    chunk_size_chars: int = 1200,
    overlap_chars: int = 200,
) -> list[tuple[str | None, str]]:
    """Return deterministic ``(section title, chunk text)`` pairs."""
    if chunk_size_chars <= 0 or overlap_chars < 0 or overlap_chars >= chunk_size_chars:
        raise ValueError("Chunk size must be positive and overlap smaller than chunk size.")

    lines = markdown.splitlines()
    sections: list[tuple[str | None, list[str]]] = []
    heading_stack: list[tuple[int, str]] = []
    section_lines: list[str] = []
    section_title: str | None = None
    fence: str | None = None

    def flush_section() -> None:
        paragraphs = _paragraphs(section_lines)
        if paragraphs:
            sections.append((section_title, paragraphs))

    for line in lines:
        stripped = line.lstrip()
        marker = stripped[:3] if stripped.startswith(("```", "~~~")) else None
        if marker:
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            section_lines.append(line)
            continue

        match = _HEADING_RE.match(line)
        if match and fence is None:
            flush_section()
            level = len(match.group(1))
            title = match.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            section_title = " > ".join(item[1] for item in heading_stack)
            section_lines = []
        else:
            section_lines.append(line)
    flush_section()

    chunks: list[tuple[str | None, str]] = []
    for title, paragraphs in sections:
        texts = _chunk_section(
            title,
            paragraphs,
            chunk_size=chunk_size_chars,
            overlap=overlap_chars,
        )
        chunks.extend((title, text) for text in texts if text.strip())
    if not chunks:
        raise DocumentReadError("Markdown document contains no chunkable text.")
    return chunks


def read_markdown_document(path: Path, project_root: Path, settings: IngestionSettings) -> SourceDocument:
    """Read UTF-8 Markdown and return source-version metadata with stable chunks."""
    root = project_root.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise DocumentReadError("Document path resolves outside the project root.")
    relative_path = resolved.relative_to(root).as_posix()
    if not is_managed_source_path(relative_path) or resolved.suffix.lower() != ".md":
        raise DocumentReadError("Only managed Markdown documents may be ingested.")

    try:
        source_bytes = resolved.read_bytes()
        markdown = source_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise DocumentReadError(
            f"Could not read UTF-8 Markdown source ({type(exc).__name__})."
        ) from None

    checksum = hashlib.sha256(source_bytes).hexdigest()
    try:
        chunk_pairs = chunk_markdown(
            markdown,
            chunk_size_chars=settings.chunk_size_chars,
            overlap_chars=settings.chunk_overlap_chars,
        )
    except (ValueError, DocumentReadError) as exc:
        raise DocumentReadError(str(exc)) from None

    name = resolved.name
    chunks = tuple(
        SourceChunk(
            source_path=relative_path,
            source_name=name,
            content_checksum=checksum,
            chunk_index=index,
            section_title=title,
            chunk_text=chunk_text,
        )
        for index, (title, chunk_text) in enumerate(chunk_pairs)
    )
    return SourceDocument(relative_path, name, checksum, chunks)
