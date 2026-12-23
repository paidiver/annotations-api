"""Tests for the AnnotationSet OBIS export action."""

from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.http import HttpRequest
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from api.services.obis.archive import ObisArchiveValidationError
from api.services.obis.export import ObisTableBuildError
from api.views.annotation_set import AnnotationSetViewSet


def _archive_report() -> dict:
    return {
        "archive_checks_passed": False,
        "summary": {
            "event_count": 1,
            "occurrence_count": 1,
            "extendedmeasurementorfact_count": 0,
            "error_count": 1,
            "warning_count": 0,
        },
        "errors": [],
        "warnings": [],
        "metadata_warnings": [],
        "publication_ready": None,
        "obis_tool_validation": {"status": "not_run", "checks_passed": None, "warning": None, "report": None},
    }


class AnnotationSetObisExportTests(SimpleTestCase):
    """Cover archive success and both structured failure paths."""

    def setUp(self) -> None:
        """Build the request handler and a representative annotation set."""
        self.factory = APIRequestFactory()
        self.annotation_set_id = uuid4()
        self.view = AnnotationSetViewSet.as_view(
            {"get": "export_obis"},
            **AnnotationSetViewSet.export_obis.kwargs,
        )
        self.annotation_set = SimpleNamespace(
            pk=self.annotation_set_id,
            name="Dataset",
            abstract="Abstract",
            objective=None,
            creators=Mock(),
            license=None,
            copyright="Citation",
            project=None,
            funding=None,
        )
        self.annotation_set.creators.values.return_value = [{"name": "Creator", "uri": None}]

    def _request(self) -> HttpRequest:
        """Return an authenticated GET request for this AnnotationSet export."""
        request = self.factory.get(f"/api/annotation_sets/{self.annotation_set_id}/export/obis/")
        force_authenticate(request, user=Mock(is_authenticated=True))
        return request

    @patch("api.views.annotation_set.add_obis_tool_validation", return_value=b"validated-zip")
    @patch("api.views.annotation_set.build_obis_archive", return_value=(b"archive", {"archive_checks_passed": True}))
    @patch("api.views.annotation_set.build_obis_eml", return_value=("<eml/>", []))
    @patch("api.views.annotation_set.build_obis_tables", return_value={"event": [], "occurrence": []})
    @patch.object(AnnotationSetViewSet, "get_object")
    @patch("api.views.annotation_set.Annotation")
    def test_export_returns_validated_zip_and_uses_set_metadata(  # noqa: PLR0913, PLR0917
        self,
        annotation_model: Mock,
        mocked_get_object: Mock,
        mocked_tables: Mock,
        mocked_eml: Mock,
        mocked_archive: Mock,
        mocked_tool: Mock,
    ) -> None:
        """Successful exports include a ZIP and pass AnnotationSet metadata to EML."""
        mocked_get_object.return_value = self.annotation_set
        annotation_model.objects.filter.return_value = "annotations-queryset"

        response = self.view(self._request(), pk=str(self.annotation_set_id))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="obis-{self.annotation_set_id}.zip"')
        self.assertEqual(response.content, b"validated-zip")
        annotation_model.objects.filter.assert_called_once_with(annotation_set_id=self.annotation_set_id)
        mocked_tables.assert_called_once_with("annotations-queryset")
        mocked_eml.assert_called_once()
        self.assertEqual(mocked_eml.call_args.kwargs["title"], "Dataset")
        self.assertEqual(mocked_eml.call_args.kwargs["creators"], [{"name": "Creator", "uri": None}])
        mocked_archive.assert_called_once_with(mocked_tables.return_value, eml_xml="<eml/>", metadata_warnings=[])
        mocked_tool.assert_called_once_with(b"archive")

    @patch("api.views.annotation_set.build_obis_archive")
    @patch("api.views.annotation_set.build_obis_eml")
    @patch("api.views.annotation_set.build_obis_tables", side_effect=ObisTableBuildError("ann-1", "image", "No image."))
    @patch.object(AnnotationSetViewSet, "get_object")
    def test_source_record_failure_returns_structured_422_without_building_archive(
        self,
        mocked_get_object: Mock,
        mocked_tables: Mock,
        mocked_eml: Mock,
        mocked_archive: Mock,
    ) -> None:
        """A source record without an image returns a structured 422 response."""
        mocked_get_object.return_value = self.annotation_set

        response = self.view(self._request(), pk=str(self.annotation_set_id))

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.data["validation_report"]["errors"][0]["record_id"], "ann-1")
        self.assertEqual(response.data["validation_report"]["errors"][0]["field"], "image")
        mocked_eml.assert_not_called()
        mocked_archive.assert_not_called()

    @patch("api.views.annotation_set.build_obis_archive", side_effect=ObisArchiveValidationError(_archive_report()))
    @patch("api.views.annotation_set.build_obis_eml", return_value=("<eml/>", []))
    @patch("api.views.annotation_set.build_obis_tables", return_value={"event": [], "occurrence": []})
    @patch.object(AnnotationSetViewSet, "get_object")
    def test_archive_validation_failure_returns_422_report(
        self,
        mocked_get_object: Mock,
        mocked_tables: Mock,
        mocked_eml: Mock,
        mocked_archive: Mock,
    ) -> None:
        """A blocking archive check returns its report and no downloadable archive."""
        mocked_get_object.return_value = self.annotation_set

        response = self.view(self._request(), pk=str(self.annotation_set_id))

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.data["detail"], "The matching records failed OBIS archive validation.")
        self.assertEqual(response.data["validation_report"], _archive_report())
        mocked_tables.assert_called_once()
        mocked_eml.assert_called_once()
        mocked_archive.assert_called_once()
