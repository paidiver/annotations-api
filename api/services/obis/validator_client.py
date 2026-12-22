"""Client for the independent obistools validation service."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import requests
from django.conf import settings


class InvalidObisArchive(ValueError):
    """Raised when an uploaded file is not a safe Darwin Core ZIP archive."""


def validate_obis_archive(archive: bytes) -> dict[str, Any]:
    """Validate an archive locally, then submit it to the obistools service.

    Args:
        archive: Raw bytes of a ZIP file containing Darwin Core Archive tables.

    Returns:
        A JSON-decoded report from the obistools validator.

    Raises:
        InvalidObisArchive: The archive is unsafe, malformed, or incomplete.
        requests.RequestException: The validator service returned an error.
    """
    _validate_zip_upload(archive)
    response = requests.post(
        f"{settings.OBIS_VALIDATOR_URL.rstrip('/')}/validate",
        data=archive,
        headers={"Content-Type": "application/zip"},
        timeout=settings.OBIS_VALIDATOR_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    try:
        result = response.json()
    except requests.exceptions.JSONDecodeError as exc:
        raise requests.RequestException("The OBIS validator returned invalid JSON.") from exc
    if not isinstance(result, dict):
        raise requests.RequestException("The OBIS validator returned an invalid report.")
    return result


def _validate_zip_upload(archive: bytes) -> None:
    """Reject oversized, malformed, unsafe, or incomplete ZIP uploads.

    Args:
        archive: Raw bytes of a ZIP file containing Darwin Core Archive tables.

    Raises:
        InvalidObisArchive: The archive is unsafe, malformed, or incomplete.
    """
    if not archive:
        raise InvalidObisArchive("The uploaded archive is empty.")
    if len(archive) > settings.OBIS_VALIDATOR_MAX_UPLOAD_BYTES:
        raise InvalidObisArchive("The uploaded archive exceeds the configured size limit.")

    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as uploaded:
            names = set()
            expanded_size = 0
            for member in uploaded.infolist():
                path_parts = member.filename.replace("\\", "/").split("/")
                if member.filename.startswith(("/", "\\")) or ".." in path_parts:
                    raise InvalidObisArchive("The archive contains an unsafe file path.")
                names.add(member.filename)
                expanded_size += member.file_size
            if expanded_size > settings.OBIS_VALIDATOR_MAX_EXPANDED_BYTES:
                raise InvalidObisArchive("The expanded archive exceeds the configured size limit.")
    except zipfile.BadZipFile as exc:
        raise InvalidObisArchive("The uploaded file is not a valid ZIP archive.") from exc

    required = {"event.csv", "occurrence.csv", "extendedmeasurementorfact.csv", "meta.xml"}
    missing = sorted(required - names)
    if missing:
        raise InvalidObisArchive(f"The archive is missing required files: {', '.join(missing)}.")
