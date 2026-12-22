"""ViewSet for the Annotation model."""

from __future__ import annotations

import uuid

from django.db.models import CharField, F, Q, QuerySet, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from api.models.annotation import Annotation
from api.models.annotation_set import AnnotationSet
from api.models.base import DeploymentEnum, FaunaAttractionEnum, MarineZoneEnum
from api.models.image_set import ImageSet
from api.renderers import ZipRenderer
from api.responses import collection_response
from api.serializers.search import (
    AnnotationExportData,
    GroupedSearchResultRow,
    ObisArchiveUpload,
    ObisValidationErrorResponse,
    PaginatedSearchResult,
)
from api.services.cached_worms_client import CachedWoRMSClient
from api.services.obis_archive import (
    ObisArchiveValidationError,
    ValidationReport,
    build_obis_archive,
)
from api.services.obis_export import ObisTableBuildError, build_obis_tables
from api.services.obis_validator_client import InvalidObisArchive, validate_obis_archive

MIN_CHARS_FOR_PARTIAL_MATCH = 3

SEARCH_ORDER_FIELDS = {
    "label_aphia_id": "label__lowest_aphia_id",
    "annotation_creation_datetime": "creation_datetime",
    "label_name": "label__name",
}

DEPLOYMENT_VALUES = [item.value for item in DeploymentEnum]
FAUNA_ATTRACTION_VALUES = [item.value for item in FaunaAttractionEnum]
MARINE_ZONE_VALUES = [item.value for item in MarineZoneEnum]

EXCLUDE_PARAMS = [
    OpenApiParameter(
        name="exclude_aphia_ids[]",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        many=True,
        required=False,
        description="List of AphiaIDs to exclude from the search results.",
    ),
    OpenApiParameter(
        name="exclude_annotation_set[]",
        type=OpenApiTypes.FLOAT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="List of annotation set IDs to exclude from the search results.",
    ),
    OpenApiParameter(
        name="exclude_image_set[]",
        type=OpenApiTypes.FLOAT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="List of image set IDs to exclude from the search results.",
    ),
]

COORD_PARAMS = [
    OpenApiParameter(
        name="min_lat",
        type=OpenApiTypes.FLOAT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Minimum latitude in EPSG:4326 degrees.",
    ),
    OpenApiParameter(
        name="max_lat",
        type=OpenApiTypes.FLOAT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Maximum latitude in EPSG:4326 degrees.",
    ),
    OpenApiParameter(
        name="min_lon",
        type=OpenApiTypes.FLOAT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Minimum longitude in EPSG:4326 degrees.",
    ),
    OpenApiParameter(
        name="max_lon",
        type=OpenApiTypes.FLOAT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Maximum longitude in EPSG:4326 degrees.",
    ),
]
SEARCH_PARAMS = [
    OpenApiParameter(
        name="order_by",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        enum=list(SEARCH_ORDER_FIELDS),
        description=(
            "Order annotation rows ascending before pagination. Nulls are last; UUID breaks ties. "
            "Omitting this parameter preserves the endpoint's default ordering. "
            "For export-data, applies to the annotations array."
        ),
    ),
    OpenApiParameter(
        name="name_part",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Partial name to search for in labels. Must contain at least 3 characters.",
    ),
    OpenApiParameter(
        name="aphia_ids[]",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        many=True,
        required=False,
        description="List of AphiaIDs to return",
    ),
    OpenApiParameter(
        name="include_descendants",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        required=False,
        description="If true, include descendant taxa in the response.",
    ),
    OpenApiParameter(
        name="add_summary",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        required=False,
        description="If true, include a summary of the search results.",
    ),
    OpenApiParameter(
        name="add_info",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        required=False,
        description="If true, include image and annotation set information in the response.",
    ),
    OpenApiParameter(
        name="image_set_name",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Partial image set name to filter results. Must contain at least 3 characters.",
    ),
    OpenApiParameter(
        name="project",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Partial project name to filter results. Must contain at least 3 characters.",
    ),
    OpenApiParameter(
        name="platform",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Partial platform name to filter results. Must contain at least 3 characters.",
    ),
    OpenApiParameter(
        name="deployment",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        enum=DEPLOYMENT_VALUES,
        description="Deployment filter. Must be one of the allowed deployment values.",
    ),
    OpenApiParameter(
        name="fauna_attraction",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        enum=FAUNA_ATTRACTION_VALUES,
        description="Fauna attraction filter. Must be one of the allowed values.",
    ),
    OpenApiParameter(
        name="marine_zone",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        enum=MARINE_ZONE_VALUES,
        description="Marine zone filter. Must be one of the allowed values.",
    ),
    *COORD_PARAMS,
    *EXCLUDE_PARAMS,
]


PAGINATION_PARAMS = [
    OpenApiParameter(
        name="page",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Page number.",
    ),
    OpenApiParameter(
        name="page_size",
        type=OpenApiTypes.INT,
        location=OpenApiParameter.QUERY,
        required=False,
        description="Number of results per page.",
    ),
]


EXPORT_PARAMS = [
    OpenApiParameter(
        name="disable_pagination",
        type=OpenApiTypes.BOOL,
        location=OpenApiParameter.QUERY,
        required=False,
        description=("If true, return all matching annotations in a single response. Intended for export workflows."),
    ),
]

GROUPED_SEARCH_PARAMS = [*SEARCH_PARAMS, *PAGINATION_PARAMS]
LIST_SEARCH_PARAMS = [*SEARCH_PARAMS, *PAGINATION_PARAMS, *EXPORT_PARAMS]


def _obis_validation_error_response(report: ValidationReport) -> Response:
    """Return an actionable problem response without producing a partial archive."""
    return Response(
        {
            "detail": "The matching records failed OBIS archive validation.",
            "validation_report": report,
        },
        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
    )


@extend_schema(tags=["Annotation Search"])
class AnnotationSearchViewSet(GenericViewSet):
    """ViewSet for searching Annotations."""

    queryset = Annotation.objects.none()

    @extend_schema(
        parameters=LIST_SEARCH_PARAMS,
        responses={200: PaginatedSearchResult},
    )
    def list(self, request: Request) -> Response:
        """Search for Annotations based on query parameters.

        Args:
            request (Request): The incoming HTTP request.

        Returns:
            Response: A DRF Response object containing the search results.
        """
        validation_error = self._validate_search_params(request)
        if validation_error is not None:
            return validation_error
        aphia_ids_info = self._get_all_aphia_ids_from_request(request)
        if isinstance(aphia_ids_info, Response):
            return aphia_ids_info
        aphia_ids = list(aphia_ids_info.keys())
        filtered_queryset = self._get_filtered_queryset(aphia_ids=aphia_ids, request=request)
        queryset = self._apply_search_ordering(self._get_search_queryset(filtered_queryset), request)

        add_summary = request.query_params.get("add_summary", "false").lower() == "true"
        summary = self._build_summary(queryset) if add_summary else None
        include_name_info = request.query_params.get("add_info", "false").lower() == "true"
        info = self._build_info(filtered_queryset, aphia_ids_info) if include_name_info else None

        meta = {}
        if summary is not None:
            meta["summary"] = summary
        if info is not None:
            meta["info"] = info

        if self._disable_pagination_requested(request):
            return collection_response(list(queryset), meta=meta)

        page = self.paginate_queryset(queryset)
        if page is None:
            return collection_response(list(queryset), meta=meta)
        response = self.get_paginated_response(page)
        response.data["meta"] = meta
        return response

    @extend_schema(
        parameters=GROUPED_SEARCH_PARAMS,
        responses={200: GroupedSearchResultRow},
    )
    @action(detail=False, methods=["get"], url_path="grouped")
    def list_grouped(self, request: Request) -> Response:
        """Search for Annotations based on query parameters.

        Args:
            request (Request): The incoming HTTP request.

        Returns:
            Response: A DRF Response object containing the search results.
        """
        validation_error = self._validate_search_params(request)
        if validation_error is not None:
            return validation_error
        aphia_ids_info = self._get_all_aphia_ids_from_request(request)
        if isinstance(aphia_ids_info, Response):
            return aphia_ids_info
        aphia_ids = list(aphia_ids_info.keys())

        filtered_queryset = self._get_filtered_queryset(aphia_ids=aphia_ids, request=request)
        queryset = self._apply_search_ordering(self._get_search_queryset(filtered_queryset), request)

        add_summary = request.query_params.get("add_summary", "false").lower() == "true"
        summary = self._build_summary(queryset) if add_summary else None
        include_name_info = request.query_params.get("add_info", "false").lower() == "true"
        info = self._build_info(filtered_queryset, aphia_ids_info) if include_name_info else None

        group_ids = (
            filtered_queryset.order_by("annotation_set_id").values_list("annotation_set_id", flat=True).distinct()
        )
        page = self.paginate_queryset(group_ids)
        paginated = page is not None
        if page is None:
            page = list(group_ids)
        grouped = {str(group_id): [] for group_id in page}
        for row in queryset.filter(annotation_set_id__in=page):
            grouped[str(row["annotation_set_uuid"])].append(row)
        groups = [{"annotation_set_uuid": group_id, "annotations": rows} for group_id, rows in grouped.items()]
        response = self.get_paginated_response(groups) if paginated else collection_response(groups)
        response.data["meta"] = {}
        if summary is not None:
            response.data["meta"]["summary"] = summary
        if info is not None:
            response.data["meta"]["info"] = info
        return response

    @extend_schema(
        parameters=SEARCH_PARAMS,
        responses={200: AnnotationExportData},
    )
    @action(detail=False, methods=["get"], url_path="export")
    def export_data(self, request: Request) -> Response:
        """Return export-oriented data for matching annotation search results."""
        validation_error = self._validate_search_params(request)
        if validation_error is not None:
            return validation_error

        aphia_ids_info = self._get_all_aphia_ids_from_request(request)
        if isinstance(aphia_ids_info, Response):
            return aphia_ids_info

        aphia_ids = list(aphia_ids_info.keys())
        filtered_queryset = self._get_filtered_queryset(aphia_ids=aphia_ids, request=request)

        annotations = list(
            self._apply_search_ordering(self._get_export_annotations_queryset(filtered_queryset), request)
        )
        images = list(self._get_export_images_queryset(filtered_queryset))
        annotation_sets = list(self._get_export_annotation_sets_queryset(filtered_queryset))
        image_sets = list(self._get_export_image_sets_queryset(filtered_queryset))

        annotation_set_ids = list(
            {
                str(annotation_set["annotation_set_uuid"])
                for annotation_set in annotation_sets
                if annotation_set["annotation_set_uuid"] is not None
            }
        )
        image_set_ids = list(
            {str(image_set["image_set_uuid"]) for image_set in image_sets if image_set["image_set_uuid"] is not None}
        )

        annotation_creators_by_set_id = self._get_creators_by_parent_id(
            model=AnnotationSet,
            parent_ids=annotation_set_ids,
        )
        image_creators_by_set_id = self._get_creators_by_parent_id(
            model=ImageSet,
            parent_ids=image_set_ids,
        )

        for annotation_set in annotation_sets:
            annotation_set_id = str(annotation_set.get("annotation_set_uuid"))
            annotation_set["annotation_creators"] = annotation_creators_by_set_id.get(annotation_set_id, [])

        for image_set in image_sets:
            image_set_id = str(image_set.get("image_set_uuid"))
            image_set["image_creators"] = image_creators_by_set_id.get(image_set_id, [])

        return Response(
            {
                "annotations": annotations,
                "images": images,
                "annotation_sets": annotation_sets,
                "image_sets": image_sets,
            }
        )

    @extend_schema(
        parameters=SEARCH_PARAMS,
        responses={
            (200, "application/zip"): OpenApiResponse(
                response=OpenApiTypes.BINARY,
                description="Darwin Core Archive ZIP containing the Event, Occurrence, and eMoF tables.",
            ),
            (422, "application/problem+json"): OpenApiResponse(
                response=ObisValidationErrorResponse,
                description="Validation report for records that prevent archive generation.",
            ),
        },
        description=(
            "Build an OBIS Darwin Core Archive from annotations matching the same filters as search. "
            "Invalid records block the archive and return a validation report."
        ),
    )
    @action(
        detail=False,
        methods=["get"],
        url_path="export/obis",
        renderer_classes=[ZipRenderer, JSONRenderer],
    )
    def export_obis(self, request: Request) -> Response | HttpResponse:
        """Return a validated OBIS Darwin Core Archive for matching annotations."""
        validation_error = self._validate_search_params(request)
        if validation_error is not None:
            return validation_error

        aphia_ids_info = self._get_all_aphia_ids_from_request(request)
        if isinstance(aphia_ids_info, Response):
            return aphia_ids_info

        filtered_queryset = self._get_filtered_queryset(
            aphia_ids=list(aphia_ids_info),
            request=request,
        )
        try:
            tables = build_obis_tables(filtered_queryset)
        except ObisTableBuildError as exc:
            report: ValidationReport = {
                "valid": False,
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
            }
            return _obis_validation_error_response(report)
        try:
            archive, _ = build_obis_archive(tables)
        except ObisArchiveValidationError as exc:
            return _obis_validation_error_response(exc.report)

        response = HttpResponse(archive, content_type="application/zip")
        response["Content-Disposition"] = 'attachment; filename="obis-dwca.zip"'
        return response

    @extend_schema(
        request=ObisArchiveUpload,
        responses={
            200: OpenApiResponse(description="Independent obistools validation report."),
            400: OpenApiResponse(description="The upload is not a safe, complete OBIS archive."),
            502: OpenApiResponse(description="The independent validator is unavailable."),
        },
        description="Submit an OBIS Darwin Core Archive to the independent obistools validator service.",
    )
    @action(
        detail=False,
        methods=["post"],
        url_path="export/obis/validate",
        parser_classes=[MultiPartParser, FormParser],
    )
    def validate_obis(self, request: Request) -> Response:
        """Proxy an uploaded Darwin Core Archive to the obistools service."""
        serializer = ObisArchiveUpload(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["file"]
        try:
            report = validate_obis_archive(upload.read())
        except InvalidObisArchive as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(report)

    def _get_filtered_queryset(self, aphia_ids: list[int], request: Request) -> QuerySet:
        """Get a filtered queryset of Annotation rows for the search request.

        Args:
            aphia_ids (list[int]): List of AphiaIDs to filter the Annotations by.
            request (Request): The incoming HTTP request containing additional query parameters.


        Returns:
            QuerySet: A filtered queryset of Annotation rows.
        """
        filters = self._calculate_filters(aphia_ids, request)
        return Annotation.objects.filter(filters)

    def _apply_search_ordering(self, queryset: QuerySet, request: Request) -> QuerySet:
        """Order annotation rows by a validated field, with stable ties for pagination."""
        order_by = request.query_params.get("order_by")
        if order_by is None:
            return queryset
        return queryset.order_by(F(SEARCH_ORDER_FIELDS[order_by]).asc(nulls_last=True), "id")

    def _get_search_queryset(self, filtered_queryset: QuerySet) -> QuerySet:
        """Build the projected queryset returned by search endpoints.

        Args:
            filtered_queryset (QuerySet): A filtered queryset of Annotation rows.

        Returns:
            QuerySet: A projected queryset with response fields.
        """
        return (
            filtered_queryset.values("id")
            .values(
                "creation_datetime",
                "annotation_platform",
                uuid=F("id"),
                annotation_set_uuid=F("annotation_set__id"),
                annotation_set_name=F("annotation_set__name"),
                image_set_name=F("image__image_set__name"),
                image_set_uuid=F("image__image_set__id"),
                image_filename=Coalesce("image__filename", "image_filename"),
                image_handle=F("image__handle"),
                image_latitude=F("image__latitude"),
                image_longitude=F("image__longitude"),
                image_uuid=F("image__id"),
                label_name=F("label__name"),
                label_aphia_id=F("label__lowest_aphia_id"),
                annotation_creation_datetime=F("creation_datetime"),
                annotation_shape=F("shape"),
                annotation_coordinates=F("coordinates"),
                annotation_dimension_pixels=F("dimension_pixels"),
                annotator_name=F("creator__name"),
            )
            .order_by("annotation_set__name", "image__image_set__name", "id")
        )

    def _get_export_annotations_queryset(self, filtered_queryset: QuerySet) -> QuerySet:
        """Build annotation rows for the export-data endpoint.

        Args:
            filtered_queryset (QuerySet): A filtered queryset of Annotation rows.

        Returns:
            QuerySet: A projected queryset with annotation export fields.
        """
        return (
            filtered_queryset.values("id")
            .values(
                "annotation_platform",
                image_handle=F("image__handle"),
                image_uuid=F("image__id"),
                image_filename=Coalesce("image__filename", "image_filename"),
                annotation_human_creator=F("creator__name"),
                annotation_creation_datetime=F("creation_datetime"),
                annotation_label_name=F("label__name"),
                annotation_shape_name=F("shape"),
                annotation_coordinates=F("coordinates"),
                annotation_set_name=F("annotation_set__name"),
            )
            .order_by(
                "annotation_set__name",
                "image__image_set__name",
                "image__filename",
                "id",
            )
        )

    def _get_export_images_queryset(self, filtered_queryset: QuerySet) -> QuerySet:
        """Build image rows for the export-data endpoint.

        Args:
            filtered_queryset (QuerySet): A filtered queryset of Annotation rows.

        Returns:
            QuerySet: A projected queryset with unique image export fields.
        """
        return (
            filtered_queryset.filter(image__isnull=False)
            .values("id")
            .values(
                image_filename=F("image__filename"),
                image_datetime=F("image__date_time"),
                image_longitude=F("image__longitude"),
                image_latitude=F("image__latitude"),
                image_depth=F("image__altitude_meters"),
                image_uuid=F("image__id"),
                image_hash_sha256=F("image__sha256_hash"),
                image_area_square_meter=F("image__area_square_meters"),
                image_meters_above_ground=F("image__meters_above_ground"),
                image_acquisition_settings=F("image__acquisition_settings"),
                image_set_name=F("image__image_set__name"),
            )
            .distinct()
            .order_by("image_filename", "image_uuid")
        )

    def _get_export_annotation_sets_queryset(self, filtered_queryset: QuerySet) -> QuerySet:
        """Build annotation set rows for the export-data endpoint.

        Args:
            filtered_queryset (QuerySet): A filtered queryset of Annotation rows.

        Returns:
            QuerySet: A projected queryset with unique annotation set export fields.
        """
        return (
            filtered_queryset.values(
                annotation_set_name=F("annotation_set__name"),
                annotation_project_name=F("annotation_set__project__name"),
                annotation_project_uri=F("annotation_set__project__uri"),
                annotation_context_name=F("annotation_set__context__name"),
                annotation_context_uri=F("annotation_set__context__uri"),
                annotation_abstract=F("annotation_set__abstract"),
                annotation_objective=F("annotation_set__objective"),
                annotation_target_environment=F("annotation_set__target_environment"),
                annotation_target_timescale=F("annotation_set__target_timescale"),
                annotation_curation_protocol=Value(None, output_field=CharField()),
                annotation_pi_name=F("annotation_set__pi__name"),
                annotation_pi_uri=F("annotation_set__pi__uri"),
                annotation_license_name=F("annotation_set__license__name"),
                annotation_license_uri=F("annotation_set__license__uri"),
                annotation_copyright=F("annotation_set__copyright"),
                annotation_set_uuid=F("annotation_set__id"),
                annotation_set_handle=F("annotation_set__handle"),
                annotation_set_version=Value(None, output_field=CharField()),
                annotation_image_set_name=F("image__image_set__name"),
                annotation_image_set_uuid=F("image__image_set__id"),
                annotation_image_set_handle=F("image__image_set__handle"),
            )
            .distinct()
            .order_by("annotation_set_name", "annotation_set_uuid")
        )

    def _get_export_image_sets_queryset(self, filtered_queryset: QuerySet) -> QuerySet:
        """Build image set rows for the export-data endpoint.

        Args:
            filtered_queryset (QuerySet): A filtered queryset of Annotation rows.

        Returns:
            QuerySet: A projected queryset with unique image set export fields.
        """
        return (
            filtered_queryset.filter(image__isnull=False)
            .values(
                image_set_name=F("image__image_set__name"),
                image_project_name=F("image__image_set__project__name"),
                image_project_uri=F("image__image_set__project__uri"),
                image_context_name=F("image__image_set__context__name"),
                image_context_uri=F("image__image_set__context__uri"),
                image_abstract=F("image__image_set__abstract"),
                image_event_name=F("image__image_set__event__name"),
                image_event_uri=F("image__image_set__event__uri"),
                image_platform_name=F("image__image_set__platform__name"),
                image_platform_uri=F("image__image_set__platform__uri"),
                image_sensor_name=F("image__image_set__sensor__name"),
                image_sensor_uri=F("image__image_set__sensor__uri"),
                image_set_uuid=F("image__image_set__id"),
                image_set_handle=F("image__image_set__handle"),
                image_pi_name=F("image__image_set__pi__name"),
                image_pi_uri=F("image__image_set__pi__uri"),
                image_license_name=F("image__image_set__license__name"),
                image_license_uri=F("image__image_set__license__uri"),
                image_copyright=F("image__image_set__copyright"),
                image_acquisition=F("image__image_set__acquisition"),
                image_quality=F("image__image_set__quality"),
                image_deployment=F("image__image_set__deployment"),
                image_navigation=F("image__image_set__navigation"),
                image_scale_reference=F("image__image_set__scale_reference"),
                image_illumination=F("image__image_set__illumination"),
                image_resolution=F("image__image_set__pixel_magnitude"),
                image_marine_zone=F("image__image_set__marine_zone"),
                image_spectral_resolution=F("image__image_set__spectral_resolution"),
                image_capture_mode=F("image__image_set__capture_mode"),
                image_spatial_constraints=F("image__image_set__spatial_constraints"),
                image_temporal_constraints=F("image__image_set__temporal_constraints"),
                image_target_environment=F("image__image_set__target_environment"),
                image_objective=F("image__image_set__objective"),
                image_time_synchronisation=F("image__image_set__time_synchronisation"),
                image_item_identification_scheme=F("image__image_set__item_identification_scheme"),
                image_curation_protocol=F("image__image_set__curation_protocol"),
                image_acquisition_settings=F("image__image_set__acquisition_settings"),
                image_set_start_datetime=F("image__image_set__date_time"),
                image_set_lat_min=F("image__image_set__min_latitude_degrees"),
                image_set_lat_max=F("image__image_set__max_latitude_degrees"),
                image_set_long_min=F("image__image_set__min_longitude_degrees"),
                image_set_long_max=F("image__image_set__max_longitude_degrees"),
            )
            .distinct()
            .order_by("image_set_name", "image_set_uuid")
        )

    def _get_creators_by_parent_id(
        self,
        model: type,
        parent_ids: list[str],
    ) -> dict[str, list[dict[str, str | None]]]:
        """Return creators grouped by parent object ID.

        Args:
            model: The parent model to query, either AnnotationSet or ImageSet.
            parent_ids: IDs of parent objects to fetch creators for.

        Returns:
            A dictionary mapping parent IDs to creator name/URI objects.
        """
        if not parent_ids:
            return {}

        rows = (
            model.objects.filter(id__in=parent_ids)
            .values(
                parent_id=F("id"),
                creator_name=F("creators__name"),
                creator_uri=F("creators__uri"),
            )
            .order_by("id", "creators__name", "creators__uri")
        )

        creators_by_parent_id: dict[str, list[dict[str, str | None]]] = {}

        for row in rows:
            parent_id = str(row["parent_id"])
            creator_name = row["creator_name"]
            creator_uri = row["creator_uri"]

            if creator_name is None and creator_uri is None:
                continue

            creators_by_parent_id.setdefault(parent_id, []).append(
                {
                    "name": creator_name,
                    "uri": creator_uri,
                }
            )

        return creators_by_parent_id

    def _calculate_filters(self, aphia_ids: list[int], request: Request) -> Q:  # noqa: PLR0912
        """Calculate the filters to apply to the Annotation queryset based on the query parameters.

        Args:
            aphia_ids (list[int]): List of AphiaIDs to filter the Annotations by.
            request (Request): The incoming HTTP request containing additional query parameters.

        Returns:
            Q: A Django Q object representing the filters to apply to the Annotation queryset.
        """
        name_part = request.query_params.get("name_part")
        if aphia_ids and name_part:
            name_part = name_part.strip()
            filters = Q(Q(label__lowest_aphia_id__in=aphia_ids) | Q(label__name__icontains=name_part))
        else:
            filters = Q()
            if aphia_ids:
                filters &= Q(label__lowest_aphia_id__in=aphia_ids)
            if name_part:
                name_part = name_part.strip()
                filters &= Q(label__name__icontains=name_part)

        map_fields = {
            "image_set_name": "image__image_set__name",
            "project": "image__image_set__project__name",
            "platform": "image__image_set__platform__name",
        }
        for param_name, db_field in map_fields.items():
            value = request.query_params.get(param_name)
            if value:
                value = value.strip()
                filters &= Q(**{f"{db_field}__icontains": value})

        exclude_aphia_ids = self._get_aphia_ids_from_query(request, "exclude_aphia_ids[]")
        exclude_aphia_ids.extend(self._get_aphia_ids_from_query(request, "exclude_aphia_ids"))
        if exclude_aphia_ids:
            filters &= ~Q(label__lowest_aphia_id__in=exclude_aphia_ids)

        exclude_annotation_sets = self._get_uuid_list_query_param(request, "exclude_annotation_set[]")
        if exclude_annotation_sets:
            filters &= ~Q(annotation_set__id__in=exclude_annotation_sets)

        exclude_image_sets = self._get_uuid_list_query_param(request, "exclude_image_set[]")
        if exclude_image_sets:
            filters &= ~Q(image__image_set__id__in=exclude_image_sets)

        filters = self._calculate_fields_filters(filters=filters, request=request)
        return filters

    def _calculate_fields_filters(self, filters: Q, request: Request) -> Q:
        """Calculate filters for the non-taxonomic fields based on the query parameters.

        Args:
            filters (Q): The existing filters to add to.
            request (Request): The incoming HTTP request containing additional query parameters.

        Returns:
            Q: A Django Q object representing the updated filters to apply to the Annotation queryset.
        """
        map_fields = {
            "deployment": "image__image_set__deployment",
            "fauna_attraction": "image__image_set__fauna_attraction",
            "marine_zone": "image__image_set__marine_zone",
        }
        for field_name, db_field in map_fields.items():
            value = request.query_params.get(field_name)
            if value:
                value = value.strip()
                filters &= Q(**{f"{db_field}": value})

        map_location_fields = {
            "min_lat": "image__latitude__gte",
            "max_lat": "image__latitude__lte",
            "min_lon": "image__longitude__gte",
            "max_lon": "image__longitude__lte",
        }
        for param_name, db_field in map_location_fields.items():
            value = self._get_float_query_param(request, param_name)
            if value is not None:
                filters &= Q(**{db_field: float(value)})
        return filters

    def _validate_search_params(self, request: Request) -> Response | None:  # noqa: PLR0912
        """Validate the search query parameters.

        Args:
            request (Request): The incoming HTTP request containing the query parameters.

        Returns:
            Response | None: A DRF Response object with an error message if validation
        fails, or None if validation passes.
        """
        choices_map = {
            "deployment": set(DEPLOYMENT_VALUES),
            "fauna_attraction": set(FAUNA_ATTRACTION_VALUES),
            "marine_zone": set(MARINE_ZONE_VALUES),
        }
        errors = {}
        order_by = request.query_params.get("order_by")
        if order_by is not None and order_by not in SEARCH_ORDER_FIELDS:
            errors["order_by"] = (
                f"Invalid value for 'order_by': '{order_by}'. Allowed values are: {list(SEARCH_ORDER_FIELDS)}"
            )

        for param_name, allowed_values in choices_map.items():
            value = request.query_params.get(param_name)
            if value and value not in allowed_values:
                errors[param_name] = (
                    f"Invalid value for '{param_name}': '{value}'. Allowed values are: {sorted(allowed_values)}"
                )
        aphia_ids = self._get_aphia_ids_from_query(request, "aphia_ids[]")
        name_part = request.query_params.get("name_part")
        if not aphia_ids and not name_part:
            errors["query"] = "At least one of 'aphia_ids[]' or 'name_part' query parameters must be provided."
        length_limit_params = ["name_part", "project", "platform", "image_set_name"]
        for param_name in length_limit_params:
            value = request.query_params.get(param_name)
            if value and len(value.strip()) < MIN_CHARS_FOR_PARTIAL_MATCH:
                errors[param_name] = f"'{param_name}' must contain at least {MIN_CHARS_FOR_PARTIAL_MATCH} characters."

        errors = self._validate_bbox_params(request, errors)

        if errors:
            return Response({"detail": errors}, status=status.HTTP_400_BAD_REQUEST)

        return None

    def _validate_bbox_params(self, request: Request, errors: dict) -> dict:
        """Validate the bounding box query parameters.

        Args:
            request (Request): The incoming HTTP request containing the query parameters.
            errors (dict): The current dictionary of validation errors to add to if any bbox parameters are invalid.

        Returns:
            dict: The updated dictionary of validation errors including any bbox parameter errors.
        """
        bbox_values = {}
        for param_name in ["min_lat", "max_lat", "min_lon", "max_lon"]:
            raw_value = request.query_params.get(param_name)
            if raw_value in (None, ""):
                bbox_values[param_name] = None
                continue
            try:
                bbox_values[param_name] = float(raw_value)
            except (TypeError, ValueError):
                errors[param_name] = f"'{param_name}' must be a valid number."

        min_lat = bbox_values.get("min_lat")
        max_lat = bbox_values.get("max_lat")
        min_lon = bbox_values.get("min_lon")
        max_lon = bbox_values.get("max_lon")

        if min_lat is not None and not (-90 <= min_lat <= 90):  # noqa: PLR2004
            errors["min_lat"] = "'min_lat' must be between -90 and 90."
        if max_lat is not None and not (-90 <= max_lat <= 90):  # noqa: PLR2004
            errors["max_lat"] = "'max_lat' must be between -90 and 90."
        if min_lon is not None and not (-180 <= min_lon <= 180):  # noqa: PLR2004
            errors["min_lon"] = "'min_lon' must be between -180 and 180."
        if max_lon is not None and not (-180 <= max_lon <= 180):  # noqa: PLR2004
            errors["max_lon"] = "'max_lon' must be between -180 and 180."

        if min_lat is not None and max_lat is not None and min_lat > max_lat:
            errors["latitude_range"] = "'min_lat' must be less than or equal to 'max_lat'."
        if min_lon is not None and max_lon is not None and min_lon > max_lon:
            errors["longitude_range"] = "'min_lon' must be less than or equal to 'max_lon'."
        return errors

    def _get_all_aphia_ids_from_request(self, request: Request) -> dict | Response:
        """Extract and validate a list of AphiaIDs from the query parameters, including descendants if requested.

        Args:
            request (Request): The incoming HTTP request.

        Returns:
            dict | Response: A dictionary of valid AphiaIDs extracted from the query parameters or a Response in case of
        an error.
        """
        aphia_ids = self._get_aphia_ids_from_query(request, "aphia_ids[]")
        aphia_ids_info = _get_aphia_ids_info(aphia_ids)
        name_part = request.query_params.get("name_part")
        include_descendants = request.query_params.get("include_descendants", "false").lower() == "true"
        if name_part:
            name_part = name_part.strip()
            aphia_ids_info.update(_get_aphia_ids_by_name_part(name_part) or {})

        if not aphia_ids_info:
            return (
                Response(
                    {"detail": "No valid AphiaIDs found for the provided query parameters."},
                    status=status.HTTP_404_NOT_FOUND,
                )
                if not name_part
                else {}
            )

        if include_descendants:
            descendant_ids_info = _get_descendant_aphia_ids(aphia_ids) or {}
            aphia_ids_info.update(descendant_ids_info)

        return aphia_ids_info

    def _get_float_query_param(self, request: Request, name: str) -> float | None:
        """Extract a float query parameter."""
        value = request.query_params.get(name)
        if value in (None, ""):
            return None
        return float(value)

    def _get_aphia_ids_from_query(self, request: Request, name: str) -> list[int]:
        """Extract and validate a list of integer query parameter values."""
        raw_ids = request.query_params.getlist(name)
        aphia_ids = []
        for value in raw_ids:
            try:
                aphia_ids.append(int(value))
            except (TypeError, ValueError):
                continue
        return aphia_ids

    def _get_uuid_list_query_param(self, request: Request, name: str) -> list[uuid.UUID]:
        """Extract and validate a list of UUID query parameter values."""
        raw_ids = request.query_params.getlist(name)
        uuids = []
        for value in raw_ids:
            try:
                uuids.append(uuid.UUID(str(value)))
            except (TypeError, ValueError, AttributeError):
                continue
        return uuids

    def _build_summary(self, queryset: QuerySet) -> dict:
        """Build summary statistics for a queryset.

        Args:
            queryset (QuerySet): The queryset to build the summary for.

        Returns:
            dict: A dictionary containing summary statistics.
        """
        return {
            "n_annotations": queryset.count(),
            "n_images": queryset.filter(image__isnull=False).values("image__id").distinct().count(),
            "n_annotation_sets": queryset.values("annotation_set__id").distinct().count(),
            "n_image_sets": (queryset.filter(image__isnull=False).values("image__image_set__id").distinct().count()),
        }

    def _build_info(self, queryset: QuerySet, aphia_ids_info: dict) -> dict:
        """Build unique image set, annotation set and Aphia ID info for search results.

        Args:
            queryset (QuerySet): The queryset to build the info for.
            aphia_ids_info (dict): A dictionary mapping AphiaIDs to their details.

        Returns:
            dict: A dictionary containing unique image set, annotation set and Aphia ID info.
        """
        image_sets = list(
            queryset.filter(image__isnull=False)
            .values(
                uuid=F("image__image_set__id"),
                name=F("image__image_set__name"),
            )
            .distinct()
            .order_by("name", "uuid")
        )
        annotation_sets = list(
            queryset.values(
                uuid=F("annotation_set__id"),
                name=F("annotation_set__name"),
            )
            .distinct()
            .order_by("name", "uuid")
        )
        return {
            "image_sets": image_sets,
            "annotation_sets": annotation_sets,
            "aphia_ids": aphia_ids_info.values(),
        }

    def _disable_pagination_requested(self, request: Request) -> bool:
        """Return whether pagination should be disabled for this request."""
        return request.query_params.get("disable_pagination", "false").lower() == "true"


def _get_descendant_aphia_ids(aphia_ids: list[int]) -> dict[dict]:
    """Get descendant AphiaIDs for a list of AphiaIDs.

    Args:
        aphia_ids (list[int]): List of AphiaIDs to get descendants for.

    Returns:
        dict[dict]: A dictionary mapping AphiaIDs to their details.
    """
    client = CachedWoRMSClient()
    return_dict = {}
    details_list = client.descendants_aphia_ids(aphia_ids) or []
    for detail in details_list:
        return_dict[detail["AphiaID"]] = {
            "aphia_id": detail["AphiaID"],
            "scientific_name": detail["scientificname"],
            "rank": detail["rank"],
        }
    return return_dict


def _get_aphia_ids_by_name_part(name_part: str) -> dict[dict]:
    """Get AphiaIDs for a given name part.

    Args:
        name_part (str): The name part to search for.

    Returns:
        dict[dict] | None: A dictionary mapping AphiaIDs to their details.
    """
    client = CachedWoRMSClient()
    return_dict = {}
    details_list = client.aphia_ids_by_name_part(name_part, combine_vernaculars=True, id_only=False) or []
    for detail in details_list:
        return_dict[detail["aphia_id"]] = {
            "aphia_id": detail["aphia_id"],
            "scientific_name": detail["scientific_name"],
            "rank": detail["rank"],
        }
    return return_dict


def _get_aphia_ids_info(aphia_ids: list[int]) -> dict[dict]:
    """Get aphia IDs and their details from the WoRMS API.

    Args:
        aphia_ids (list[int]): List of AphiaIDs to get scientific names for.

    Returns:
        dict[dict]: A dictionary mapping AphiaIDs to their details, including scientific names.
    """
    if not aphia_ids:
        return {}
    client = CachedWoRMSClient()
    return_dict = {}
    details_list = client.get_taxa(aphia_ids) or []
    for detail in details_list:
        return_dict[detail["AphiaID"]] = {
            "aphia_id": detail["AphiaID"],
            "scientific_name": detail["scientificname"],
            "rank": detail["rank"],
        }
    return return_dict
