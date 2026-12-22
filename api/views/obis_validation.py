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
    """Validate an uploaded Darwin Core Archive with the independent validator."""

    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        request=ObisArchiveUpload,
        responses={
            200: OpenApiResponse(description="Independent obistools validation report."),
            400: OpenApiResponse(description="The upload is not a safe, complete OBIS archive."),
            502: OpenApiResponse(description="The independent validator is unavailable."),
        },
        description="Submit an OBIS Darwin Core Archive to the independent obistools validator service.",
    )
    def post(self, request: Request) -> Response:
        """Proxy an uploaded Darwin Core Archive to the obistools service."""
        serializer = ObisArchiveUpload(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["file"]
        try:
            report = validate_obis_archive(upload.read())
        except InvalidObisArchive as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except requests.RequestException:
            return Response(
                {"detail": "The independent OBIS validator is unavailable."},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(report)
