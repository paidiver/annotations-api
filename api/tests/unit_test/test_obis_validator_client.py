"""Tests for the OBIS tool validation client."""

import io
import zipfile
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from api.services.obis.validator_client import InvalidObisArchive, validate_obis_archive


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
