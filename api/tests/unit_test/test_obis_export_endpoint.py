"""Tests for the OBIS search export endpoint."""

from unittest.mock import Mock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from rest_framework.test import APIRequestFactory, force_authenticate

from api.responses import ProblemDetailsMiddleware
from api.services.obis.archive import ObisArchiveValidationError
from api.services.obis.export import ObisTableBuildError
from api.views.search import AnnotationSearchViewSet


class ObisExportEndpointTests(SimpleTestCase):
    """Verify filtering reuse, ZIP responses, and validation-error reports."""

    def setUp(self) -> None:
        """Create a request factory and endpoint dispatch."""
        self.factory = APIRequestFactory()
        self.view = AnnotationSearchViewSet.as_view(
            {"get": "export_obis"},
            **AnnotationSearchViewSet.export_obis.kwargs,
        )
        self.url = reverse("search-export-obis")

    @patch("api.views.search.add_obis_tool_validation", return_value=b"zip-content")
    @patch("api.views.search.build_obis_archive", return_value=(b"zip-content", {"archive_checks_passed": True}))
    @patch(
        "api.views.search.build_obis_tables",
        return_value={"event": [], "occurrence": [], "extendedmeasurementorfact": []},
    )
    @patch.object(AnnotationSearchViewSet, "_get_filtered_queryset", return_value=Mock(name="filtered-queryset"))
    @patch.object(AnnotationSearchViewSet, "_get_all_aphia_ids_from_request", return_value={1001: {}})
    def test_export_returns_archive_for_shared_filtered_records(  # noqa: PLR0913
        self,
        mocked_aphia_ids: Mock,
        mocked_filtered_queryset: Mock,
        mocked_build_tables: Mock,
        mocked_build_archive: Mock,
        mocked_obis_tool_validation: Mock,
    ) -> None:
        """The OBIS action uses common filters and returns an attachment ZIP."""
        request = self.factory.get(
            self.url,
            {"aphia_ids[]": "1001", "project": "survey"},
            HTTP_ACCEPT="application/zip",
        )

        response = self.view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="obis-dwca.zip"')
        self.assertEqual(response.content, b"zip-content")
        mocked_aphia_ids.assert_called_once()
        mocked_filtered_queryset.assert_called_once()
        self.assertEqual(mocked_filtered_queryset.call_args.kwargs["aphia_ids"], [1001])
        self.assertEqual(mocked_filtered_queryset.call_args.kwargs["request"].query_params["project"], "survey")
        mocked_build_tables.assert_called_once_with(mocked_filtered_queryset.return_value)
        mocked_build_archive.assert_called_once()
        self.assertEqual(mocked_build_archive.call_args.args[0], mocked_build_tables.return_value)
        mocked_obis_tool_validation.assert_called_once_with(b"zip-content")

    @patch(
        "api.views.obis_validation.validate_obis_archive",
        return_value={"checks_passed": True, "tool": "iobis/obistools"},
    )
    def test_uploaded_archive_is_sent_for_obis_tool_validation(self, mocked_validate: Mock) -> None:
        """The public validation action accepts one multipart ZIP and returns its report."""
        from api.views.obis_validation import ObisValidationView

        view = ObisValidationView.as_view()
        url = reverse("obis-validation")
        upload = SimpleUploadedFile("obis.zip", b"zip-content", content_type="application/zip")

        request = self.factory.post(url, {"file": upload}, format="multipart")
        force_authenticate(request, user=Mock(is_authenticated=True))

        response = view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"checks_passed": True, "tool": "iobis/obistools"})
        mocked_validate.assert_called_once_with(b"zip-content")

    @patch("api.views.search.build_obis_archive")
    @patch(
        "api.views.search.build_obis_tables",
        return_value={"event": [], "occurrence": [], "extendedmeasurementorfact": []},
    )
    @patch.object(AnnotationSearchViewSet, "_get_filtered_queryset", return_value=Mock(name="filtered-queryset"))
    @patch.object(AnnotationSearchViewSet, "_get_all_aphia_ids_from_request", return_value={1001: {}})
    def test_export_returns_validation_report_without_partial_archive(
        self,
        mocked_aphia_ids: Mock,
        mocked_filtered_queryset: Mock,
        mocked_build_tables: Mock,
        mocked_build_archive: Mock,
    ) -> None:
        """Blocking table validation returns a 422 report and no ZIP body."""
        report = {
            "archive_checks_passed": False,
            "summary": {
                "event_count": 1,
                "occurrence_count": 1,
                "extendedmeasurementorfact_count": 0,
                "error_count": 1,
                "warning_count": 0,
            },
            "errors": [
                {
                    "table": "occurrence",
                    "record_id": "occurrence-1",
                    "field": "scientificName",
                    "code": "required_value_missing",
                    "message": "Required field 'scientificName' must have a value.",
                }
            ],
            "warnings": [],
            "metadata_warnings": [],
            "publication_ready": None,
            "obis_tool_validation": {"status": "not_run", "checks_passed": None, "warning": None, "report": None},
        }
        mocked_build_archive.side_effect = ObisArchiveValidationError(report)
        request = self.factory.get(self.url, {"aphia_ids[]": "1001"})

        response = self.view(request)

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.data["validation_report"], report)
        self.assertNotIn("Content-Disposition", response)
        middleware = ProblemDetailsMiddleware(lambda _: response)
        normalized = middleware.process_template_response(request, response)
        self.assertEqual(normalized.content_type, "application/problem+json")
        self.assertEqual(normalized.data["code"], "export_validation_failed")
        self.assertEqual(normalized.data["validation_report"], report)
        mocked_aphia_ids.assert_called_once()
        mocked_filtered_queryset.assert_called_once()
        mocked_build_tables.assert_called_once()
        mocked_build_archive.assert_called_once()

    @patch("api.views.search.build_obis_archive")
    @patch("api.views.search.build_obis_tables", side_effect=ObisTableBuildError("annotation-1", "image", "No image."))
    @patch.object(AnnotationSearchViewSet, "_get_filtered_queryset", return_value=Mock(name="filtered-queryset"))
    @patch.object(AnnotationSearchViewSet, "_get_all_aphia_ids_from_request", return_value={1001: {}})
    def test_export_reports_source_record_transformation_errors(
        self,
        mocked_aphia_ids: Mock,
        mocked_filtered_queryset: Mock,
        mocked_build_tables: Mock,
        mocked_build_archive: Mock,
    ) -> None:
        """A source-record transform failure is reported as 422 with an affected ID."""
        request = self.factory.get(self.url, {"aphia_ids[]": "1001"})

        response = self.view(request)

        self.assertEqual(response.status_code, 422)
        report = response.data["validation_report"]
        self.assertIsNone(report["summary"]["event_count"])
        self.assertEqual(report["errors"][0]["record_id"], "annotation-1")
        self.assertEqual(report["errors"][0]["field"], "image")
        self.assertEqual(report["errors"][0]["code"], "invalid_source_record")
        mocked_build_archive.assert_not_called()
        mocked_aphia_ids.assert_called_once()
        mocked_filtered_queryset.assert_called_once()
        mocked_build_tables.assert_called_once_with(mocked_filtered_queryset.return_value)
