"""Minimal HTTP wrapper around the official R obistools package."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("VALIDATOR_PORT", "8080"))
MAX_UPLOAD_BYTES = int(os.environ.get("VALIDATOR_MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))
MAX_EXPANDED_BYTES = int(os.environ.get("VALIDATOR_MAX_EXPANDED_BYTES", str(250 * 1024 * 1024)))
TIMEOUT_SECONDS = float(os.environ.get("VALIDATOR_TIMEOUT_SECONDS", "120"))
VALIDATOR_SCRIPT = Path(__file__).with_name("validate.R")
REQUIRED_FILES = {"event.csv", "occurrence.csv", "extendedmeasurementorfact.csv", "meta.xml"}


class ValidationHandler(BaseHTTPRequestHandler):
    """Serve health and archive-validation requests without a web framework."""

    server_version = "OBISValidator/1.0"

    def do_GET(self) -> None:  # noqa: N802
        """Return the service health state."""
        if self.path != "/healthz":
            self._json_response(HTTPStatus.NOT_FOUND, {"detail": "Not found."})
            return
        self._json_response(HTTPStatus.OK, {"status": "ok", "tool": "iobis/obistools"})

    def do_POST(self) -> None:  # noqa: N802, PLR0911
        """Validate one raw application/zip request body."""
        if self.path != "/validate":
            self._json_response(HTTPStatus.NOT_FOUND, {"detail": "Not found."})
            return
        if self.headers.get_content_type() != "application/zip":
            self._json_response(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"detail": "Content-Type must be application/zip."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_UPLOAD_BYTES:
            self._json_response(HTTPStatus.BAD_REQUEST, {"detail": "Archive size is missing or exceeds the limit."})
            return

        archive = self.rfile.read(length)
        try:
            with tempfile.TemporaryDirectory(prefix="obis-validator-") as temporary_directory:
                archive_path = Path(temporary_directory) / "archive.zip"
                archive_path.write_bytes(archive)
                self._check_archive(archive_path)
                completed = subprocess.run(
                    ["Rscript", str(VALIDATOR_SCRIPT), str(archive_path)],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_SECONDS,
                )
        except (ValueError, zipfile.BadZipFile) as exc:
            self._json_response(HTTPStatus.BAD_REQUEST, {"detail": str(exc)})
            return
        except subprocess.TimeoutExpired:
            self._json_response(HTTPStatus.GATEWAY_TIMEOUT, {"detail": "obistools validation timed out."})
            return

        if completed.returncode != 0:
            self._json_response(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"detail": "obistools validation failed.", "tool_output": completed.stderr[-2000:]},
            )
            return
        try:
            report = json.loads(completed.stdout)
        except json.JSONDecodeError:
            self._json_response(HTTPStatus.INTERNAL_SERVER_ERROR, {"detail": "obistools returned invalid JSON."})
            return
        self._json_response(HTTPStatus.OK, report)

    def _check_archive(self, archive_path: Path) -> None:
        """Reject unsafe, incomplete, or excessively expanded archives."""
        with zipfile.ZipFile(archive_path) as archive:
            names = set()
            expanded_size = 0
            for member in archive.infolist():
                parts = member.filename.replace("\\", "/").split("/")
                if member.filename.startswith(("/", "\\")) or ".." in parts:
                    raise ValueError("The archive contains an unsafe file path.")
                names.add(member.filename)
                expanded_size += member.file_size
            if expanded_size > MAX_EXPANDED_BYTES:
                raise ValueError("The expanded archive exceeds the configured size limit.")
            missing = sorted(REQUIRED_FILES - names)
            if missing:
                raise ValueError(f"The archive is missing required files: {', '.join(missing)}.")

    def _json_response(self, status: HTTPStatus, payload: object) -> None:
        """Write one compact JSON response."""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, message: str, *args: object) -> None:
        """Emit standard access logs with a stable prefix."""
        print(f"obis-validator: {message % args}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), ValidationHandler).serve_forever()
