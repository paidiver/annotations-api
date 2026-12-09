"""Tests for AnnotationViewSet."""

import uuid

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.urls import reverse
from rest_framework import status

from api.models import Annotation, Creator, Label, LabelSet
from api.models.annotation_set import AnnotationSet, AnnotationSetModel
from api.models.image_set import ImageSet
from api.tests.utils.auth_utils import AuthenticatedAPITestCase


class AnnotationModelTests(SimpleTestCase):
    """Tests for annotation model validation."""

    def test_clean_requires_models_with_score_types_for_confidence(self) -> None:
        """Both confidence fields require a model with a score type."""
        annotation = Annotation(detection_confidence=0.0, classification_confidence=0.8)
        for model, expected_message in (
            (None, "required"),
            (AnnotationSetModel(), "must define score_type"),
        ):
            with self.subTest(model=model), self.assertRaises(ValidationError) as error:
                annotation.detection_model = model
                annotation.classification_model = model
                annotation.clean()
            self.assertEqual(set(error.exception.message_dict), {"detection_model", "classification_model"})
            for messages in error.exception.message_dict.values():
                self.assertIn(expected_message, messages[0])

        annotation.detection_model = AnnotationSetModel(score_type="probability")
        annotation.classification_model = AnnotationSetModel(score_type="probability")
        annotation.clean()

    def test_mask_field_validates_coco_rle_structure(self) -> None:
        """Reject malformed masks and accept both supported counts types."""
        annotation = Annotation()
        field = Annotation._meta.get_field("mask")
        mask = {"encoding": "rle", "width": 2, "height": 3, "counts": [0, 6]}
        for value in (None, mask, {**mask, "counts": "06"}):
            with self.subTest(value=value):
                self.assertEqual(field.clean(value, annotation), value)

        for value in (
            "mask",
            {"encoding": "rle"},
            {**mask, "encoding": ""},
            {**mask, "width": True},
            {**mask, "height": 0},
            {**mask, "counts": 6},
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError) as error:
                field.clean(value, annotation)
            self.assertEqual(error.exception.error_list[0].code, "invalid_mask")


class AnnotationViewSetTests(AuthenticatedAPITestCase):
    """Integration tests for AnnotationViewSet endpoints."""

    def setUp(self) -> None:
        """Set up test data and common variables."""
        super().setUp()
        self.annotation_set = AnnotationSet.objects.create(name="Test Set")
        self.label_set = LabelSet.objects.create(name="Test Label Set")
        self.annotation_set.label_sets.add(self.label_set)
        self.label = Label.objects.create(name="Test Label", label_set=self.label_set)
        self.creator = Creator.objects.create(name="Test Creator")
        self.image_set = ImageSet.objects.create(name="Test ImageSet")
        self.annotation_set.image_sets.set([self.image_set])
        self.image_a = self.image_set.images.create(filename="test_image.jpg", image_set=self.image_set)
        self.image_b = self.image_set.images.create(filename="test_image2.jpg", image_set=self.image_set)

        self.annotation_data = {
            "annotation_platform": "Test Platform",
            "shape": "rectangle",
            "coordinates": [[10, 10], [20, 20]],
            "label": self.label,
            "human_or_machine": "human",
            "creator": self.creator,
        }
        self.annotation_payload = {
            "annotation_platform": "Test Platform",
            "shape": "rectangle",
            "coordinates": [[10, 10], [20, 20]],
            "label_id": self.label.pk,
            "human_or_machine": "human",
            "creator_id": self.creator.pk,
        }

    def list_url(self) -> str:
        """Helper to get the list URL for AnnotationViewSet."""
        return reverse("annotation-list")

    def detail_url(self, pk: uuid) -> str:
        """Helper to get the detail URL for a specific Annotation."""
        return reverse("annotation-detail", kwargs={"pk": pk})

    def test_list_annotations(self) -> None:
        """Test listing Annotations."""
        annotation_data_b = {**self.annotation_data, "annotation_platform": "Another Platform"}
        Annotation.objects.create(annotation_set=self.annotation_set, image=self.image_a, **self.annotation_data)
        Annotation.objects.create(annotation_set=self.annotation_set, image=self.image_b, **annotation_data_b)
        self.client.force_authenticate(user=None)  # ensure endpoint works for anonymous users

        resp = self.client.get(self.list_url())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        data = resp.data
        self.assertEqual(set(data.keys()), {"count", "next", "previous", "results"})
        self.assertEqual(data["count"], 2)
        self.assertEqual(len(data["results"]), 2)
        names = sorted([item["annotation_platform"] for item in data["results"]])
        self.assertEqual(names, ["Another Platform", "Test Platform"])

    def test_retrieve_annotation(self) -> None:
        """Test retrieving a specific Annotation."""
        annotation = Annotation.objects.create(
            annotation_set=self.annotation_set, image=self.image_a, **self.annotation_data
        )
        self.client.force_authenticate(user=None)  # ensure endpoint works for anonymous users

        resp = self.client.get(self.detail_url(annotation.pk))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["id"], str(annotation.pk))
        self.assertEqual(resp.data["annotation_platform"], "Test Platform")
        self.assertEqual(annotation.__str__(), f"Annotation({annotation.pk})")

    def test_create_annotation_with_image_that_does_not_exist(self) -> None:
        """Test that creating an Annotation with an image that does not exist is rejected."""
        payload = {
            **self.annotation_payload,
            "image_id": uuid.uuid4(),
            "annotation_set_id": str(self.annotation_set.pk),
        }

        resp = self.client.post(self.list_url(), payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(any(error["field"].split(".")[0] == "image_id" for error in resp.data["errors"]))

    def test_create_annotation_with_valid_shape(self) -> None:
        """Test that creating an Annotation with a valid shape is accepted."""
        valid_shapes_mappings = [
            ("single-pixel", "single-pixel"),
            ("Single-Pixel", "single-pixel"),
            ("polyline", "polyline"),
            ("polygon", "polygon"),
            ("circle", "circle"),
            ("rectangle", "rectangle"),
            ("ellipse", "ellipse"),
            ("whole-image", "whole-image"),
            ("point", "single-pixel"),
            ("line", "polyline"),
            ("bounding box", "rectangle"),
            ("bounding_box", "rectangle"),
            ("bounding-box", "rectangle"),
            ("whole_image", "whole-image"),
        ]

        for input_value, mapped_value in valid_shapes_mappings:
            with self.subTest(input_value=input_value, mapped_value=mapped_value):
                payload = {
                    **self.annotation_payload,
                    "shape": input_value,
                    "image_id": self.image_a.id,
                    "annotation_set_id": self.annotation_set.id,
                }

                resp = self.client.post(self.list_url(), payload, format="json")
                self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
                self.assertIn("shape", resp.data)
                self.assertEqual(resp.data["shape"], mapped_value)

    def test_create_annotation_with_invalid_shape_is_rejected(self) -> None:
        """Test that an Annotation can't be created with an invalid shape."""
        invalid_shapes = ["starfish", 123]
        for invalid_shape in invalid_shapes:
            with self.subTest(invalid_shape=invalid_shape):
                payload = {
                    **self.annotation_payload,
                    "shape": invalid_shape,
                    "image_id": self.image_a.id,
                    "annotation_set_id": self.annotation_set.id,
                }

                resp = self.client.post(self.list_url(), payload, format="json")
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertTrue(any(error["field"].split(".")[0] == "shape" for error in resp.data["errors"]))
                self.assertIn(
                    "is not a valid shape",
                    next(error["message"] for error in resp.data["errors"] if error["field"] == "shape"),
                )

    def test_patch_annotation(self) -> None:
        """Test that PATCHing an Annotation."""
        annotation = Annotation.objects.create(
            image=self.image_a, annotation_set=self.annotation_set, **self.annotation_data
        )
        payload = {
            "annotation_platform": "Updated Platform",
        }

        resp = self.client.patch(self.detail_url(annotation.pk), payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        annotation.refresh_from_db()
        self.assertEqual(annotation.annotation_platform, "Updated Platform")

    def test_delete_annotation(self) -> None:
        """Test deleting an Annotation."""
        annotation = Annotation.objects.create(
            annotation_set=self.annotation_set, image=self.image_a, **self.annotation_data
        )

        resp = self.client.delete(self.detail_url(annotation.pk))
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Annotation.objects.filter(pk=annotation.pk).exists())

    def test_anonymous_user_cannot_patch_annotation(self) -> None:
        """Test that an Annotation can't be PATCHed by an anonymous user."""
        annotation = Annotation.objects.create(
            image=self.image_a, annotation_set=self.annotation_set, **self.annotation_data
        )
        payload = {
            "annotation_platform": "Updated Platform",
        }
        self.client.force_authenticate(user=None)

        resp = self.client.patch(self.detail_url(annotation.pk), payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

        annotation.refresh_from_db()
        self.assertEqual(annotation.annotation_platform, "Test Platform")
