"""Regression tests for public routes and their Swagger groupings."""

from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import Resolver404, resolve, reverse
from drf_spectacular.generators import SchemaGenerator
from rest_framework.test import APIClient


class RouteOrganizationTests(SimpleTestCase):
    """Check canonical routes, removed aliases, and query validation."""

    def test_schema_tags(self) -> None:
        """Document canonical endpoints under the intended tags."""
        paths = SchemaGenerator().get_schema(request=None, public=True)["paths"]
        routes = [
            ("/api/taxonomy/worms/taxa/", "get", "Taxonomy", False),
            ("/api/ingest/image-sets/", "post", "Ingest", False),
            ("/api/ingest/annotation-sets/", "post", "Ingest", False),
            ("/api/ingest/label-sets/", "post", "Ingest", False),
            ("/api/annotations/search/", "get", "Annotation Search", False),
            ("/api/annotations/search/grouped/", "get", "Annotation Search", False),
            ("/api/annotations/search/export/", "get", "Annotation Search", False),
            ("/api/annotations/search/export/obis/", "get", "Annotation Search", False),
            ("/api/annotations/search/export/obis/validate/", "post", "Annotation Search", False),
        ]
        for path, method, tag, deprecated in routes:
            with self.subTest(path=path):
                operation = paths[path][method]
                self.assertEqual(operation["tags"], [tag])
                self.assertEqual(operation.get("deprecated", False), deprecated)
        obis_responses = paths["/api/annotations/search/export/obis/"]["get"]["responses"]
        self.assertEqual(
            obis_responses["200"]["content"]["application/zip"]["schema"],
            {"type": "string", "format": "binary"},
        )
        self.assertIn("application/problem+json", obis_responses["422"]["content"])
        self.assertEqual(
            obis_responses["422"]["content"]["application/problem+json"]["schema"]["$ref"],
            "#/components/schemas/ObisValidationErrorResponse",
        )
        parameters = paths["/api/taxonomy/worms/taxa/"]["get"]["parameters"]
        name_part = next(parameter for parameter in parameters if parameter["name"] == "name_part")
        self.assertEqual(name_part["in"], "query")
        self.assertTrue(name_part["required"])

    def test_export_reverse_uses_canonical_url(self) -> None:
        """Keep the existing reverse name pointing at the new export URL."""
        self.assertEqual(reverse("search-export-data"), "/api/annotations/search/export/")
        self.assertEqual(reverse("search-export-obis"), "/api/annotations/search/export/obis/")
        self.assertEqual(reverse("search-validate-obis"), "/api/annotations/search/export/obis/validate/")

    def test_removed_routes_do_not_resolve(self) -> None:
        """Removed aliases must neither resolve nor appear in the schema."""
        paths = SchemaGenerator().get_schema(request=None, public=True)["paths"]
        for path in [
            "/api/ingest/image-set",
            "/api/annotations/upload_annotation/",
            "/api/annotations/worms_cache/ajax_by_name_part/{name_part}/",
            "/api/annotations/search/export-data/",
        ]:
            with self.subTest(path=path):
                self.assertNotIn(path, paths)
                with self.assertRaises(Resolver404):
                    resolve(path.replace("{name_part}", "lophi"))

    def test_taxonomy_requires_nonblank_name_part(self) -> None:
        """Invalid filters must not trigger an upstream lookup."""
        with patch("api.views.worms_cache.CachedWoRMSClient") as mocked:
            for params in [{}, {"name_part": ""}, {"name_part": "   "}]:
                response = APIClient().get(reverse("worms-taxa-list"), params)
                self.assertEqual(response.status_code, 400)
            mocked.assert_not_called()
