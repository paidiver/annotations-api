"""Tests for LabelSetViewSet."""

from django.urls import reverse
from rest_framework import status

from api.models import Creator, LabelSet, RelatedMaterial
from api.tests.utils.auth_utils import AuthenticatedAPITestCase


class LabelSetViewSetTests(AuthenticatedAPITestCase):
    """Integration tests for LabelSetViewSet endpoints."""

    def test_patch_label_set_replaces_nested_relationships(self) -> None:
        """PATCH replaces creators and related materials with the supplied objects."""
        label_set = LabelSet.objects.create(name="Original")
        label_set.creators.add(Creator.objects.create(name="Old Creator"))
        label_set.related_materials.add(RelatedMaterial.objects.create(uri="https://example.com/old"))

        response = self.client.patch(
            reverse("label_set-detail", kwargs={"pk": label_set.pk}),
            {
                "name": "Updated",
                "creators": [{"name": "New Creator", "uri": "https://example.com/creator"}],
                "related_materials": [{"uri": "https://example.com/new", "title": "New Material"}],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        label_set.refresh_from_db()
        self.assertEqual(label_set.name, "Updated")
        self.assertEqual(list(label_set.creators.values_list("name", flat=True)), ["New Creator"])
        self.assertEqual(list(label_set.related_materials.values_list("uri", flat=True)), ["https://example.com/new"])
