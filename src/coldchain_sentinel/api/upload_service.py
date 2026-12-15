"""Bronze storage and existing Silver ingestion integration for logger uploads."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import DataQualityCheck, Shipment
from coldchain_sentinel.generator.config import CSV_FIELDNAMES_READINGS
from coldchain_sentinel.pipeline.bronze_to_silver import IngestionReport, ingest_uploaded_readings

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BRONZE_UPLOAD_ROOT = PROJECT_ROOT / "data" / "bronze" / "uploads"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_REQUIRED_WITHOUT_SHIPMENT = frozenset(CSV_FIELDNAMES_READINGS) - {"shipment_id"}
_CHUNK_SIZE = 1024 * 1024


class UploadValidationError(ValueError):
    """Raised when an upload is not a supported, well-formed logger file."""


class ShipmentNotFoundError(LookupError):
    """Raised when the requested shipment does not exist."""


class UnsupportedUploadTypeError(UploadValidationError):
    """Raised when the filename extension is not a supported file format."""


class DuplicateUploadError(Exception):
    """Raised when the exact uploaded content already has a Bronze object."""

    def __init__(self, checksum: str, shipment_id: str) -> None:
        self.checksum = checksum
        self.shipment_id = shipment_id


class UploadProcessingError(RuntimeError):
    """Raised when an unexpected processing/storage error occurs after hashing."""

    def __init__(self, checksum: str, shipment_id: str | None) -> None:
        self.checksum = checksum
        self.shipment_id = shipment_id


def _record_shipment_id(row: dict[str, Any]) -> str:
    value = row.get("shipment_id")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise UploadValidationError("shipment_id values in JSON must be strings.")
    return value.strip()


def _stream_input_rows(path: Path, file_format: str) -> Iterator[dict[str, Any]]:
    if file_format == "csv":
        try:
            handle = path.open("r", encoding="utf-8-sig", newline="")
        except (OSError, UnicodeError) as exc:
            raise UploadValidationError("The CSV file cannot be read as UTF-8.") from exc
        try:
            with handle:
                reader = csv.DictReader(handle)
                headers = reader.fieldnames or []
                if len(headers) != len(set(headers)):
                    raise UploadValidationError("The CSV contains duplicate column names.")
                missing = sorted(_REQUIRED_WITHOUT_SHIPMENT - set(headers))
                if missing:
                    raise UploadValidationError(
                        f"The CSV is missing required columns: {', '.join(missing)}."
                    )
                for row in reader:
                    if None in row:
                        raise UploadValidationError(
                            "The CSV contains a row with extra fields."
                        )
                    yield row
        except UnicodeError as exc:
            raise UploadValidationError("The CSV file cannot be read as UTF-8.") from exc
        return

    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            payload = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise UploadValidationError("The JSON file is malformed or cannot be read.") from exc
    if not isinstance(payload, list):
        raise UploadValidationError("The JSON file must contain an array of reading objects.")
    for item in payload:
        if not isinstance(item, dict) or any(not isinstance(key, str) for key in item):
            raise UploadValidationError("Each JSON array item must be a reading object.")
        missing = sorted(_REQUIRED_WITHOUT_SHIPMENT - item.keys())
        if missing:
            raise UploadValidationError(
                f"A JSON reading is missing required fields: {', '.join(missing)}."
            )
        yield item


def _resolve_shipment_id(path: Path, file_format: str, requested_id: str | None) -> str:
    if requested_id is not None:
        shipment_id = requested_id.strip()
        if not shipment_id or len(shipment_id) > 32:
            raise UploadValidationError("shipment_id must contain 1 to 32 characters.")
    else:
        shipment_id = ""

    observed_id: str | None = None
    count = 0
    for row in _stream_input_rows(path, file_format):
        count += 1
        row_id = _record_shipment_id(row)
        if row_id:
            if observed_id is None:
                observed_id = row_id
            elif row_id != observed_id:
                raise UploadValidationError("The file contains readings for multiple shipments.")
            if shipment_id and row_id != shipment_id:
                raise UploadValidationError("shipment_id does not match the file's shipment_id.")
    if count == 0:
        raise UploadValidationError("The logger file contains no reading records.")
    if not shipment_id:
        if observed_id is None:
            raise UploadValidationError(
                "shipment_id is required when the file does not identify a shipment."
            )
        shipment_id = observed_id
    if not shipment_id or len(shipment_id) > 32:
        raise UploadValidationError("shipment_id must contain 1 to 32 characters.")
    return shipment_id


def _write_normalized_csv(
    source_path: Path,
    staging_path: Path,
    file_format: str,
    shipment_id: str,
) -> None:
    with staging_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=CSV_FIELDNAMES_READINGS,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in _stream_input_rows(source_path, file_format):
            row_id = _record_shipment_id(row)
            if row_id and row_id != shipment_id:
                raise UploadValidationError("The file contains a reading for another shipment.")
            normalized = {key: row.get(key, "") for key in CSV_FIELDNAMES_READINGS}
            normalized["shipment_id"] = shipment_id
            writer.writerow(normalized)


def _safe_shipment_directory(shipment_id: str) -> str:
    # Hash the database key so even unusual IDs cannot become filesystem paths.
    return hashlib.sha256(shipment_id.encode("utf-8")).hexdigest()


def _save_upload(upload: UploadFile, root: Path) -> tuple[Path, str, int]:
    root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    descriptor, name = tempfile.mkstemp(prefix=".upload-", dir=root)
    path = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as target:
            while chunk := upload.file.read(_CHUNK_SIZE):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise UploadValidationError("Upload exceeds the 10 MiB size limit.")
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if size == 0:
        path.unlink(missing_ok=True)
        raise UploadValidationError("The uploaded file is empty.")
    return path, digest.hexdigest(), size


def process_logger_upload(
    session: Session,
    upload: UploadFile,
    *,
    shipment_id: str | None,
    supersedes_upload_sha256: str | None = None,
    upload_root: Path | None = None,
) -> tuple[str, str, str, IngestionReport]:
    """Store original bytes and run existing Silver validation for one shipment."""
    filename = upload.filename or ""
    extension = Path(filename).suffix.lower()
    if extension not in {".csv", ".json"}:
        raise UnsupportedUploadTypeError("Only CSV and JSON logger files are supported.")
    file_format = extension[1:]
    root = upload_root or BRONZE_UPLOAD_ROOT
    raw_path, checksum, _ = _save_upload(upload, root)
    normalized_path: Path | None = None
    stored_path: Path | None = None
    created_object = False
    savepoint = None
    resolved_shipment_id: str | None = None
    try:
        savepoint = session.begin_nested()
        resolved_shipment_id = _resolve_shipment_id(raw_path, file_format, shipment_id)
        if session.get(Shipment, resolved_shipment_id) is None:
            raise ShipmentNotFoundError
        if supersedes_upload_sha256 is not None:
            if not re.fullmatch(r"[0-9a-f]{64}", supersedes_upload_sha256):
                raise UploadValidationError(
                    "supersedes_upload_sha256 must be a lowercase SHA-256 digest."
                )
            prior_checks = session.scalars(
                select(DataQualityCheck).where(
                    DataQualityCheck.shipment_id == resolved_shipment_id,
                    DataQualityCheck.check_name.like("upload_%"),
                    DataQualityCheck.details["source_file_sha256"].as_string()
                    == supersedes_upload_sha256,
                )
            ).all()
            unresolved = [
                item
                for item in prior_checks
                if item.check_status != "PASS"
                and item.details.get("resolution") is None
            ]
            if not unresolved:
                raise UploadValidationError(
                    "No unresolved upload quality finding matches the supplied checksum."
                )

        shipment_directory = root / _safe_shipment_directory(resolved_shipment_id)
        shipment_directory.mkdir(parents=True, exist_ok=True)
        stored_path = shipment_directory / f"{checksum}{extension}"
        if stored_path.exists():
            raise DuplicateUploadError(checksum, resolved_shipment_id)

        descriptor, staging_name = tempfile.mkstemp(
            prefix=".normalized-", suffix=".csv", dir=root
        )
        os.close(descriptor)
        normalized_path = Path(staging_name)
        _write_normalized_csv(raw_path, normalized_path, file_format, resolved_shipment_id)

        # The saved object path is stable and content-addressed; original bytes
        # are never rewritten or derived from the normalized staging CSV.
        os.replace(raw_path, stored_path)
        created_object = True
        source_path = (
            Path("uploads")
            / _safe_shipment_directory(resolved_shipment_id)
            / stored_path.name
        ).as_posix()
        report = ingest_uploaded_readings(
            session,
            normalized_path,
            shipment_id=resolved_shipment_id,
            source_file_path=source_path,
            source_file_sha256=checksum,
            supersedes_upload_sha256=supersedes_upload_sha256,
        )
        savepoint.commit()
        session.commit()
        return resolved_shipment_id, file_format, checksum, report
    except Exception as exc:
        if savepoint is not None and savepoint.is_active:
            savepoint.rollback()
        if created_object and stored_path is not None and stored_path.exists():
            stored_path.unlink(missing_ok=True)
        if isinstance(
            exc,
            (DuplicateUploadError, ShipmentNotFoundError, UploadValidationError),
        ):
            raise
        raise UploadProcessingError(checksum, resolved_shipment_id) from exc
    finally:
        raw_path.unlink(missing_ok=True)
        if normalized_path is not None:
            normalized_path.unlink(missing_ok=True)
