"""Standalone OBIS archive validation endpoint."""

import requests
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from api.serializers.export import ObisArchiveUpload
from api.services.obis.validator_client import InvalidObisArchive, validate_obis_archive


@extend_schema(tags=["OBIS"])
class ObisValidationView(APIView):
    """Validate an uploaded Darwin Core Archive with the OBIS tool service."""

    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        request=ObisArchiveUpload,
        responses={
            200: OpenApiResponse(description="OBIS tool validation report."),
            400: OpenApiResponse(description="The upload is not a safe, complete OBIS archive."),
            502: OpenApiResponse(description="The OBIS tool validation service is unavailable."),
        },
        description="Submit a Darwin Core Archive to the OBIS tool validation service.",
    )
    def post(self, request: Request) -> Response:
        """Submit an uploaded Darwin Core Archive for OBIS tool checks."""
        serializer = ObisArchiveUpload(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["file"]
        try:
            report = validate_obis_archive(upload.read())
        except InvalidObisArchive as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except requests.RequestException:
            return Response(
                {"detail": "The OBIS tool validation service is unavailable."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(report)
