"""ViewSet for the AnnotationSet model."""

from django.db.models import QuerySet
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response

from api.models import AnnotationSet, AnnotationSetModel
from api.models.annotation import Annotation
from api.renderers import ZipRenderer
from api.serializers import AnnotationSetModelSerializer, AnnotationSetSerializer
from api.services.obis.archive import ObisArchiveValidationError, ValidationReport, build_obis_archive
from api.services.obis.eml import build_obis_eml
from api.services.obis.export import ObisTableBuildError, build_obis_tables
from api.services.obis.validator_client import add_obis_tool_validation
from api.views.set_filters import filter_set_queryset

ANNOTATION_SET_FILTERS = {
    "name": "name",
    "project": "project__name",
    "context": "context__name",
    "abstract": "abstract",
    "objective": "objective",
    "target_environment": "target_environment",
    "handle": "handle",
    "obis_data": "obis_handles",
    "target_timescale": "target_timescale",
    "label-name": "label_sets__labels__name",
}

ANNOTATION_SET_METADATA_SEARCH_FIELDS = [
    "name",
    "project__name",
    "context__name",
    "abstract",
    "objective",
    "target_environment",
]

ANNOTATION_SET_FILTER_PARAMETERS = [
    OpenApiParameter(
        name=name,
        type=str,
        description=f"Filter annotation sets by {name} (case-insensitive partial match).",
    )
    for name in ANNOTATION_SET_FILTERS
] + [
    OpenApiParameter(name="uuid", type=str, description="Filter by part of the annotation-set UUID."),
    OpenApiParameter(
        name="metadata_search",
        type=str,
        description="Search name, project, context, abstract, objective, or target environment (partial match).",
    ),
]


@extend_schema(tags=["Annotations API"])
class AnnotationSetViewSet(viewsets.ModelViewSet):
    """ViewSet for the AnnotationSet model."""

    queryset = (
        AnnotationSet.objects.select_related("context", "project", "pi", "license")
        .prefetch_related("creators", "related_materials", "image_sets")
        .order_by("id")
    )
    serializer_class = AnnotationSetSerializer

    @extend_schema(parameters=ANNOTATION_SET_FILTER_PARAMETERS)
    def list(self, request: Request, *args, **kwargs) -> Response:
        """List annotation sets, optionally filtered by their searchable metadata."""
        return super().list(request, *args, **kwargs)

    def get_queryset(self) -> QuerySet[AnnotationSet]:
        """Return annotation sets matching all supplied query parameters."""
        queryset = super().get_queryset()
        if self.action != "list":
            return queryset
        queryset = filter_set_queryset(
            queryset,
            self.request,
            ANNOTATION_SET_FILTERS,
            ANNOTATION_SET_METADATA_SEARCH_FIELDS,
        )
        if self.request.query_params.get("label-name", "").strip():
            queryset = queryset.distinct()
        return queryset

    @extend_schema(
        responses={
            (200, "application/zip"): OpenApiResponse(
                response=OpenApiTypes.BINARY, description="OBIS Darwin Core Archive ZIP."
            )
        },
        description="Export the annotations in this set as a validated OBIS Darwin Core Archive with EML metadata.",
    )
    @action(detail=True, methods=["get"], url_path="export/obis", renderer_classes=[ZipRenderer, JSONRenderer])
    def export_obis(self, request: Request, pk: str | None = None) -> HttpResponse | Response:
        """Export this annotation set as an OBIS archive with dataset metadata."""
        annotation_set = self.get_object()
        try:
            tables = build_obis_tables(Annotation.objects.filter(annotation_set_id=annotation_set.pk))
            creators = list(annotation_set.creators.values("name", "uri"))
            methods = []
            for event in tables["event"]:
                method = event.get("samplingProtocol")
                if method:
                    methods.append(str(method))
            eml_xml, metadata_warnings = build_obis_eml(
                tables,
                title=annotation_set.name,
                abstract=annotation_set.abstract or annotation_set.objective,
                creators=creators,
                license_name=annotation_set.license.name if annotation_set.license else None,
                license_uri=annotation_set.license.uri if annotation_set.license else None,
                citation=annotation_set.copyright,
                project_names=[annotation_set.project.name] if annotation_set.project else [],
                funding=annotation_set.funding,
                method_descriptions=methods,
            )
            archive, _ = build_obis_archive(tables, eml_xml=eml_xml, metadata_warnings=metadata_warnings)
            archive = add_obis_tool_validation(archive)
        except ObisTableBuildError as exc:
            report: ValidationReport = {
                "archive_checks_passed": False,
                "summary": {
                    "event_count": None,
                    "occurrence_count": None,
                    "extendedmeasurementorfact_count": None,
                    "error_count": 1,
                    "warning_count": 0,
                },
                "errors": [
                    {
                        "table": "event" if exc.field == "image" else "occurrence",
                        "record_id": exc.record_id,
                        "field": exc.field,
                        "code": "invalid_source_record",
                        "message": str(exc),
                    }
                ],
                "warnings": [],
                "metadata_warnings": [],
                "publication_ready": None,
                "obis_tool_validation": {"status": "not_run", "checks_passed": None, "warning": None, "report": None},
            }
            return Response(
                {"detail": "The annotation set contains records that cannot be exported.", "validation_report": report},
                status=422,
            )
        except ObisArchiveValidationError as exc:
            return Response(
                {"detail": "The matching records failed OBIS archive validation.", "validation_report": exc.report},
                status=422,
            )
        response = HttpResponse(archive, content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="obis-{annotation_set.pk}.zip"'
        return response


@extend_schema(tags=["Annotations API"])
class AnnotationSetModelViewSet(viewsets.ModelViewSet):
    """ViewSet for the AnnotationSetModel model."""

    queryset = AnnotationSetModel.objects.all().order_by("id")
    serializer_class = AnnotationSetModelSerializer
