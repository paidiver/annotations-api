"""Unit tests for OBIS export transformations."""

import math
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

from django.test import SimpleTestCase

from api.services.obis.export import (
    PIXELS_UNIT_ID,
    SQUARE_METRES_UNIT_ID,
    annotation_dimension_measurement,
    basis_of_record,
    build_obis_tables,
    depth_from_altitude,
    identification_verification_status,
    image_area_measurement,
    image_event_id,
    image_set_event_id,
    occurrence_id,
    scientific_name_id,
)


class RelatedMaterials:
    """Minimal related-manager stand-in for the iterable table-builder tests."""

    def __init__(self, materials: list[SimpleNamespace]) -> None:
        self.materials = materials

    def all(self) -> list[SimpleNamespace]:
        """Return the related material objects."""
        return self.materials


class FakeAnnotationQuerySet(list):
    """Small QuerySet stand-in that records the builder's eager-loading plan."""

    def select_related(self, *fields: str) -> "FakeAnnotationQuerySet":
        """Record the selected foreign-key relations."""
        self.selected_fields = fields
        return self

    def prefetch_related(self, *fields: str) -> "FakeAnnotationQuerySet":
        """Record the prefetched many-to-many relations."""
        self.prefetched_fields = fields
        return self

    def order_by(self, *fields: str) -> "FakeAnnotationQuerySet":
        """Record deterministic ordering fields."""
        self.ordering_fields = fields
        return self


class ObisExportTransformationTests(SimpleTestCase):
    """Tests for stable IDs, controlled values, and eMoF transformations."""

    image_set_uuid = UUID("12345678-1234-5678-1234-567812345678")
    image_uuid = UUID("22345678-1234-5678-1234-567812345678")
    annotation_uuid = UUID("32345678-1234-5678-1234-567812345678")

    def test_event_and_occurrence_ids_are_stable_and_linked(self) -> None:
        """Child Event and Occurrence IDs follow the agreed colon-delimited format."""
        parent_event_id = image_set_event_id(self.image_set_uuid)
        child_event_id = image_event_id(self.image_set_uuid, self.image_uuid)

        self.assertEqual(parent_event_id, str(self.image_set_uuid))
        self.assertEqual(child_event_id, f"{self.image_set_uuid}:{self.image_uuid}")
        self.assertEqual(
            occurrence_id(child_event_id, self.annotation_uuid),
            f"{child_event_id}:{self.annotation_uuid}",
        )

    def test_occurrence_id_rejects_empty_event_id(self) -> None:
        """An Occurrence cannot be linked without its parent Event identifier."""
        with self.assertRaisesRegex(ValueError, "event_id must not be empty"):
            occurrence_id("", self.annotation_uuid)

    def test_basis_of_record_maps_supported_annotation_origins(self) -> None:
        """Application origin values map to accepted Darwin Core terms."""
        self.assertEqual(basis_of_record("human"), "HumanObservation")
        self.assertEqual(basis_of_record("ALGORITHM"), "MachineObservation")
        self.assertEqual(basis_of_record(" combination "), "MachineObservation")

    def test_basis_of_record_rejects_unknown_origin(self) -> None:
        """Unexpected source values are surfaced instead of silently mapped."""
        with self.assertRaisesRegex(ValueError, "Unsupported human_or_machine"):
            basis_of_record("unknown")

    def test_verification_status_uses_reviewer_provenance(self) -> None:
        """A reviewer overrides prediction status; unreviewed human records stay unknown."""
        self.assertEqual(
            identification_verification_status("algorithm", has_human_reviewer=False),
            "PredictedByMachine",
        )
        self.assertEqual(
            identification_verification_status("combination", has_human_reviewer=True),
            "ValidatedByHuman",
        )
        self.assertIsNone(identification_verification_status("human", has_human_reviewer=False))

    def test_scientific_name_id_formats_worms_lsid_and_allows_missing_aphia_id(self) -> None:
        """AphiaIDs become WoRMS LSIDs while missing identifiers remain absent."""
        self.assertEqual(
            scientific_name_id(123456),
            "urn:lsid:marinespecies.org:taxname:123456",
        )
        self.assertIsNone(scientific_name_id(None))

    def test_scientific_name_id_rejects_non_positive_aphia_id(self) -> None:
        """Invalid AphiaIDs cannot produce malformed LSIDs."""
        with self.assertRaisesRegex(ValueError, "positive integer"):
            scientific_name_id(0)

    def test_depth_conversion_preserves_missing_and_surface_values(self) -> None:
        """Missing depth stays missing, below-sea-level Z is inverted, and above is omitted."""
        self.assertIsNone(depth_from_altitude(None))
        self.assertEqual(depth_from_altitude(-125.5), 125.5)
        self.assertEqual(depth_from_altitude(0.0), 0.0)
        self.assertIsNone(depth_from_altitude(2.0))

    def test_depth_conversion_rejects_non_finite_altitude(self) -> None:
        """Non-finite source coordinates are reported rather than exported."""
        with self.assertRaisesRegex(ValueError, "must be finite"):
            depth_from_altitude(math.nan)

    def test_image_area_measurement_uses_numeric_value_and_unit_identifier(self) -> None:
        """Image area goes into measurementValue and the P06 identifier into measurementUnitID."""
        event_id = str(self.image_uuid)
        row = image_area_measurement(event_id, 12.5)

        self.assertEqual(
            row,
            {
                "eventID": event_id,
                "occurrenceID": None,
                "measurementType": "image area",
                "measurementTypeID": None,
                "measurementValue": 12.5,
                "measurementUnit": "Square metres",
                "measurementUnitID": SQUARE_METRES_UNIT_ID,
            },
        )
        self.assertIsNone(image_area_measurement(event_id, None))

    def test_annotation_dimension_measurement_is_occurrence_linked(self) -> None:
        """Pixel dimensions are measurements on an annotation occurrence, not image area."""
        event_id = str(self.image_uuid)
        annotation_id = occurrence_id(event_id, self.annotation_uuid)
        row = annotation_dimension_measurement(event_id, annotation_id, 42)

        self.assertEqual(
            row,
            {
                "eventID": event_id,
                "occurrenceID": annotation_id,
                "measurementType": "annotation dimension",
                "measurementTypeID": None,
                "measurementValue": 42.0,
                "measurementUnit": "Pixels",
                "measurementUnitID": PIXELS_UNIT_ID,
            },
        )
        self.assertIsNone(annotation_dimension_measurement(event_id, annotation_id, None))

    def test_measurement_transformations_reject_negative_and_non_finite_values(self) -> None:
        """Invalid physical measurements are not converted into valid-looking rows."""
        with self.assertRaisesRegex(ValueError, "must not be negative"):
            image_area_measurement(str(self.image_uuid), -1.0)
        with self.assertRaisesRegex(ValueError, "must be finite"):
            annotation_dimension_measurement(str(self.image_uuid), "occurrence-id", math.inf)


class ObisTableBuilderTests(SimpleTestCase):
    """Tests for constructing linked OBIS rows from filtered annotation records."""

    def setUp(self) -> None:
        """Create lightweight related records with repeated image/model references."""
        self.image_set_id = UUID("12345678-1234-5678-1234-567812345678")
        self.image_id = UUID("22345678-1234-5678-1234-567812345678")
        self.second_image_id = UUID("42345678-1234-5678-1234-567812345678")
        self.image_set = SimpleNamespace(
            pk=self.image_set_id,
            name="Survey set",
            date_time=datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC),
            latitude=49.0,
            longitude=-4.0,
            altitude_meters=-100.0,
            coordinate_uncertainty_meters=7.0,
            min_latitude_degrees=48.0,
            max_latitude_degrees=50.0,
            min_longitude_degrees=-5.0,
            max_longitude_degrees=-3.0,
            acquisition="photo",
            quality="processed",
            deployment="mapping",
            fauna_attraction="none",
            scale_reference="laser marker",
            acquisition_settings={"iso": 200},
            project=SimpleNamespace(name="Project X", uri="https://example.org/project-x"),
            context=SimpleNamespace(name="Cruise Y", uri="https://example.org/cruise-y"),
            platform=SimpleNamespace(name="ROV", uri="https://example.org/platform/rov"),
            sensor=SimpleNamespace(name="Camera", uri="https://example.org/sensor/camera"),
        )
        self.image = SimpleNamespace(
            pk=self.image_id,
            image_set=self.image_set,
            handle="https://example.org/images/image-1",
            date_time=datetime(2025, 1, 2, 3, 5, tzinfo=UTC),
            latitude=49.1,
            longitude=-4.1,
            altitude_meters=-120.0,
            coordinate_uncertainty_meters=3.0,
            area_square_meters=12.5,
        )
        self.second_image = SimpleNamespace(
            pk=self.second_image_id,
            image_set=self.image_set,
            handle=None,
            date_time=datetime(2025, 1, 2, 3, 6, tzinfo=UTC),
            latitude=49.2,
            longitude=-4.2,
            altitude_meters=2.0,
            coordinate_uncertainty_meters=None,
            area_square_meters=None,
        )
        label = SimpleNamespace(
            lowest_taxonomic_name="Caryophyllia smithii",
            lowest_aphia_id=135144,
            identification_qualifier="cf.",
            label_set=SimpleNamespace(catalogue="https://example.org/catalogue"),
        )
        self.creator = SimpleNamespace(name="Annotator", uri="https://orcid.org/0000-0000-0000-0001")
        self.reviewer = SimpleNamespace(name="Reviewer", uri="https://orcid.org/0000-0000-0000-0002")
        self.detection_model = SimpleNamespace(
            model_id="detector-v1",
            name="Detector",
            version="1.0",
            handle="https://example.org/models/detector",
            score_type="objectness",
        )
        self.related_materials = RelatedMaterials([SimpleNamespace(uri="https://example.org/paper")])
        annotation_set = SimpleNamespace(related_materials=self.related_materials)
        self.annotation_1 = SimpleNamespace(
            pk=UUID("32345678-1234-5678-1234-567812345678"),
            image=self.image,
            annotation_set=annotation_set,
            label=label,
            creator=self.creator,
            human_reviewer=self.reviewer,
            human_reviewer_id=UUID("52345678-1234-5678-1234-567812345678"),
            human_or_machine="combination",
            detection_model=self.detection_model,
            classification_model=None,
            additional_info="Observed on transect.",
            dimension_pixels=42.0,
        )
        self.annotation_2 = SimpleNamespace(
            pk=UUID("62345678-1234-5678-1234-567812345678"),
            image=self.image,
            annotation_set=annotation_set,
            label=label,
            creator=self.creator,
            human_reviewer=None,
            human_reviewer_id=None,
            human_or_machine="algorithm",
            detection_model=None,
            classification_model=None,
            additional_info=None,
            dimension_pixels=None,
        )
        self.annotation_3 = SimpleNamespace(
            pk=UUID("72345678-1234-5678-1234-567812345678"),
            image=self.second_image,
            annotation_set=annotation_set,
            label=label,
            creator=self.creator,
            human_reviewer=None,
            human_reviewer_id=None,
            human_or_machine="human",
            detection_model=None,
            classification_model=None,
            additional_info=None,
            dimension_pixels=18.0,
        )
        self.queryset = FakeAnnotationQuerySet([self.annotation_1, self.annotation_2, self.annotation_3])

    def test_build_obis_tables_creates_parent_and_child_events(self) -> None:
        """The builder emits one parent Event and deduplicated image child Events."""
        tables = build_obis_tables(self.queryset)

        self.assertEqual(len(tables["event"]), 3)
        parent_event = tables["event"][0]
        self.assertEqual(parent_event["eventID"], str(self.image_set_id))
        self.assertEqual(parent_event["type"], "Event")
        self.assertIsNone(parent_event["parentEventID"])
        self.assertEqual(parent_event["decimalLatitude"], 49.0)
        self.assertEqual(parent_event["decimalLongitude"], -4.0)
        self.assertEqual(parent_event["minimumDepthInMeters"], 100.0)
        self.assertEqual(parent_event["maximumDepthInMeters"], 100.0)
        self.assertEqual(parent_event["institutionCode"], "BODC")
        self.assertEqual(
            parent_event["footprintWKT"],
            "POLYGON ((-5 48, -3 48, -3 50, -5 50, -5 48))",
        )
        self.assertIn("project:", parent_event["eventRemarks"])
        self.assertIn('"iso": 200', parent_event["samplingProtocol"])

        child_events = tables["event"][1:]
        first_child = next(row for row in child_events if row["parentEventID"] == str(self.image_set_id))
        self.assertEqual(first_child["eventID"], f"{self.image_set_id}:{self.image_id}")
        self.assertEqual(first_child["type"], "StillImage")
        self.assertEqual(first_child["decimalLatitude"], 49.1)
        self.assertEqual(first_child["decimalLongitude"], -4.1)
        self.assertEqual(first_child["minimumDepthInMeters"], 120.0)
        above_sea_level_child = next(row for row in child_events if row["eventID"].endswith(str(self.second_image_id)))
        self.assertIsNone(above_sea_level_child["minimumDepthInMeters"])

    def test_associated_references_include_only_absolute_uris(self) -> None:
        """Plain text related materials are omitted instead of failing archive validation."""
        self.related_materials.materials = [
            SimpleNamespace(uri="Supplementary habitat notes"),
            SimpleNamespace(uri="https://example.org/paper"),
            SimpleNamespace(uri=" https://example.org/paper "),
            SimpleNamespace(uri="mailto:curator@example.org"),
            SimpleNamespace(uri=""),
        ]

        tables = build_obis_tables(self.queryset)

        self.assertEqual(
            tables["occurrence"][0]["associatedReferences"],
            "https://example.org/paper|mailto:curator@example.org",
        )

    def test_annotations_without_aphia_id_are_omitted_from_occurrences(self) -> None:
        """Annotations without WoRMS identifiers remain visible in the export report only."""
        self.annotation_2.label = SimpleNamespace(
            lowest_taxonomic_name=None,
            lowest_aphia_id=None,
            identification_qualifier=None,
            label_set=SimpleNamespace(catalogue=None),
        )

        tables = build_obis_tables(self.queryset)

        self.assertEqual(len(tables["occurrence"]), 2)
        self.assertEqual(tables["omitted_annotation_ids"], [str(self.annotation_2.pk)])
        self.assertFalse(
            any(
                (row.get("occurrenceID") or "").endswith(str(self.annotation_2.pk))
                for row in tables["extendedmeasurementorfact"]
            )
        )

    def test_build_obis_tables_creates_occurrence_and_measurement_rows(self) -> None:
        """Occurrences and measurements link to the expected child Event and record."""
        tables = build_obis_tables(self.queryset)

        self.assertEqual(len(tables["occurrence"]), 3)
        self.assertEqual(len(tables["extendedmeasurementorfact"]), 3)
        image_event = next(row for row in tables["event"] if row["parentEventID"] is not None)
        occurrence = next(
            row for row in tables["occurrence"] if row["occurrenceID"].endswith(str(self.annotation_1.pk))
        )
        self.assertEqual(occurrence["eventID"], image_event["eventID"])
        self.assertEqual(occurrence["basisOfRecord"], "MachineObservation")
        self.assertEqual(occurrence["occurrenceStatus"], "present")
        self.assertEqual(occurrence["scientificName"], "Caryophyllia smithii")
        self.assertEqual(occurrence["scientificNameID"], "urn:lsid:marinespecies.org:taxname:135144")
        self.assertEqual(occurrence["identificationQualifier"], "cf.")
        self.assertEqual(occurrence["identifiedBy"], "Reviewer")
        self.assertEqual(occurrence["identifiedByID"], "https://orcid.org/0000-0000-0000-0002")
        self.assertEqual(occurrence["identificationVerificationStatus"], "ValidatedByHuman")
        self.assertIn("https://example.org/catalogue", occurrence["identificationReferences"])
        self.assertIn("model ID: detector-v1", occurrence["identificationReferences"])
        self.assertEqual(occurrence["occurrenceRemarks"], "Observed on transect.")
        self.assertEqual(occurrence["associatedMedia"], "https://example.org/images/image-1")
        self.assertEqual(occurrence["associatedReferences"], "https://example.org/paper")
        unreviewed_occurrence = next(
            row for row in tables["occurrence"] if row["occurrenceID"].endswith(str(self.annotation_2.pk))
        )
        self.assertEqual(unreviewed_occurrence["basisOfRecord"], "MachineObservation")
        self.assertEqual(unreviewed_occurrence["identificationVerificationStatus"], "PredictedByMachine")
        self.assertEqual(unreviewed_occurrence["identifiedBy"], "Annotator")

        image_area_rows = [row for row in tables["extendedmeasurementorfact"] if row["occurrenceID"] is None]
        annotation_rows = [row for row in tables["extendedmeasurementorfact"] if row["occurrenceID"] is not None]
        self.assertEqual(len(image_area_rows), 1)
        self.assertEqual(image_area_rows[0]["measurementValue"], 12.5)
        self.assertEqual(image_area_rows[0]["measurementUnitID"], SQUARE_METRES_UNIT_ID)
        self.assertEqual(image_area_rows[0]["eventID"], image_event["eventID"])
        self.assertEqual(len(annotation_rows), 2)
        self.assertTrue(all(row["measurementType"] == "annotation dimension" for row in annotation_rows))
        self.assertTrue(all(row["measurementUnitID"] == PIXELS_UNIT_ID for row in annotation_rows))

    def test_build_obis_tables_requests_eager_loading_for_relations(self) -> None:
        """The queryset projection loads foreign keys and related materials in batches."""
        build_obis_tables(self.queryset)

        self.assertIn("image__image_set__project", self.queryset.selected_fields)
        self.assertIn("label__label_set", self.queryset.selected_fields)
        self.assertEqual(self.queryset.prefetched_fields, ("annotation_set__related_materials",))
        self.assertEqual(self.queryset.ordering_fields, ("image__image_set_id", "image_id", "id"))

    def test_build_obis_tables_rejects_annotations_without_an_image(self) -> None:
        """An annotation without an image cannot be linked to an Event."""
        annotation_without_image = SimpleNamespace(
            pk=UUID("82345678-1234-5678-1234-567812345678"),
            image=None,
        )

        with self.assertRaisesRegex(ValueError, "has no image"):
            build_obis_tables(FakeAnnotationQuerySet([annotation_without_image]))
