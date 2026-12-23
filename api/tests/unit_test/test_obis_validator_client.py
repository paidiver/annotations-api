"""Tests for the OBIS tool validation client."""

import io
import json
import zipfile
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase, override_settings

from api.services.obis.validator_client import (
    InvalidObisArchive,
    add_obis_tool_validation,
    validate_obis_archive,
)


def _archive_bytes(*, include_meta: bool = True) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("event.csv", "eventID\nevent-1\n")
        archive.writestr("occurrence.csv", "eventID,occurrenceID\nevent-1,occurrence-1\n")
        archive.writestr("extendedmeasurementorfact.csv", "eventID\nevent-1\n")
        if include_meta:
            archive.writestr("meta.xml", "<archive/>")
    return output.getvalue()


@override_settings(
    OBIS_VALIDATOR_URL="http://validator:8080",
    OBIS_VALIDATOR_TIMEOUT_SECONDS=30,
    OBIS_VALIDATOR_MAX_UPLOAD_BYTES=1024 * 1024,
    OBIS_VALIDATOR_MAX_EXPANDED_BYTES=1024 * 1024,
)
class ObisValidatorClientTests(SimpleTestCase):
    """Validate upload safety and the downstream request contract."""

    @patch("api.services.obis.validator_client.requests.post")
    def test_complete_archive_is_forwarded_as_raw_zip(self, mocked_post: Mock) -> None:
        """A complete archive is sent as a bounded raw ZIP request."""
        response = mocked_post.return_value
        response.json.return_value = {"checks_passed": True}

        report = validate_obis_archive(_archive_bytes())

        self.assertEqual(report, {"checks_passed": True})
        response.raise_for_status.assert_called_once_with()
        self.assertEqual(mocked_post.call_args.args[0], "http://validator:8080/validate")
        self.assertEqual(mocked_post.call_args.kwargs["headers"], {"Content-Type": "application/zip"})
        self.assertEqual(mocked_post.call_args.kwargs["timeout"], 30)

    def test_incomplete_archive_is_rejected_before_request(self) -> None:
        """Missing DwC-A files fail archive safety checks before tool validation."""
        with self.assertRaisesRegex(InvalidObisArchive, "meta.xml"):
            validate_obis_archive(_archive_bytes(include_meta=False))

    def test_non_zip_upload_is_rejected(self) -> None:
        """Non-ZIP bytes fail before contacting the validator."""
        with self.assertRaisesRegex(InvalidObisArchive, "valid ZIP"):
            validate_obis_archive(b"not-a-zip")

    @patch("api.services.obis.validator_client.requests.post")
    def test_invalid_json_response_is_a_request_error(self, mocked_post: Mock) -> None:
        """A successful HTTP response with malformed JSON becomes a request error."""
        mocked_post.return_value.json.side_effect = requests.exceptions.JSONDecodeError("bad json", "{", 0)

        with self.assertRaisesRegex(requests.RequestException, "invalid JSON"):
            validate_obis_archive(_archive_bytes())

    @patch("api.services.obis.validator_client.requests.post")
    def test_non_object_json_response_is_a_request_error(self, mocked_post: Mock) -> None:
        """The validator response must be a JSON object."""
        mocked_post.return_value.json.return_value = ["unexpected"]

        with self.assertRaisesRegex(requests.RequestException, "invalid report"):
            validate_obis_archive(_archive_bytes())

    @override_settings(OBIS_VALIDATOR_MAX_UPLOAD_BYTES=10)
    def test_upload_size_limit_is_enforced(self) -> None:
        """Archives over the configured compressed size are rejected."""
        with self.assertRaisesRegex(InvalidObisArchive, "size limit"):
            validate_obis_archive(_archive_bytes())

    @override_settings(OBIS_VALIDATOR_MAX_EXPANDED_BYTES=10)
    def test_expanded_archive_limit_is_enforced(self) -> None:
        """Archives over the configured expanded size are rejected."""
        with self.assertRaisesRegex(InvalidObisArchive, "expanded archive"):
            validate_obis_archive(_archive_bytes())

    def test_unsafe_archive_path_is_rejected(self) -> None:
        """Archive members cannot escape the validation extraction directory."""
        unsafe = _archive_bytes()
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(unsafe)) as source, zipfile.ZipFile(output, "w") as destination:
            for item in source.infolist():
                destination.writestr(item.filename, source.read(item.filename))
            destination.writestr("../escape.txt", "unsafe")

        with self.assertRaisesRegex(InvalidObisArchive, "unsafe file path"):
            validate_obis_archive(output.getvalue())

    @patch("api.services.obis.validator_client.validate_obis_archive", return_value={"checks_passed": True})
    def test_tool_report_is_embedded_in_existing_validation_report(self, mocked_validate: Mock) -> None:
        """The independent validation result is added to the ZIP report."""
        archive = _archive_with_report()

        result = add_obis_tool_validation(archive)

        mocked_validate.assert_called_once_with(archive)
        with zipfile.ZipFile(io.BytesIO(result)) as output:
            report = json.loads(output.read("validation-report.json"))
        self.assertEqual(report["obis_tool_validation"]["status"], "completed")
        self.assertTrue(report["obis_tool_validation"]["checks_passed"])

    @patch(
        "api.services.obis.validator_client.validate_obis_archive",
        side_effect=requests.Timeout("validator timeout"),
    )
    def test_unavailable_validator_preserves_archive_and_reports_warning(self, mocked_validate: Mock) -> None:
        """A validator timeout preserves the archive and embeds an availability warning."""
        source_archive = _archive_with_report()

        result = add_obis_tool_validation(source_archive)

        mocked_validate.assert_called_once_with(source_archive)
        with zipfile.ZipFile(io.BytesIO(result)) as output:
            self.assertEqual(output.read("event.csv"), b"eventID\n")
            report = json.loads(output.read("validation-report.json"))
        self.assertEqual(report["obis_tool_validation"]["status"], "unavailable")
        self.assertIn("validator timeout", report["obis_tool_validation"]["warning"])

    @patch(
        "api.services.obis.validator_client.validate_obis_archive",
        side_effect=InvalidObisArchive("bad upload"),
    )
    def test_invalid_archive_is_reported_without_losing_generated_files(self, mocked_validate: Mock) -> None:
        """An invalid upload gets a not-run status while generated files remain intact."""
        source_archive = _archive_with_report()

        result = add_obis_tool_validation(source_archive)

        mocked_validate.assert_called_once_with(source_archive)
        with zipfile.ZipFile(io.BytesIO(result)) as output:
            report = json.loads(output.read("validation-report.json"))
        self.assertEqual(report["obis_tool_validation"]["status"], "not_run")
        self.assertIn("bad upload", report["obis_tool_validation"]["warning"])


def _archive_with_report() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("event.csv", "eventID\n")
        archive.writestr("validation-report.json", '{"archive_checks_passed": true}')
    return output.getvalue()
