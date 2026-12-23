"""Tests for OBIS table validation and Darwin Core Archive serialization."""

import csv
import io
import json
import zipfile
from datetime import UTC, datetime
from uuid import UUID
from xml.etree import ElementTree

from django.test import SimpleTestCase

from api.services.obis.archive import (
    ObisArchiveValidationError,
    build_obis_archive,
    validate_obis_tables,
)
from api.services.obis.export import ObisTables


class ObisArchiveTests(SimpleTestCase):
    """Test archive structure, validation rules, and warning preservation."""

    def test_build_archive_includes_linked_tables_and_warning_report(self) -> None:
        """A valid archive includes three CSVs, DwC-A metadata, and the warning report."""
        tables = _valid_tables()
        archive_bytes, report = build_obis_archive(tables)

        self.assertTrue(report["archive_checks_passed"])
        self.assertEqual(report["summary"]["event_count"], 2)
        self.assertEqual(report["summary"]["occurrence_count"], 1)
        self.assertEqual(report["summary"]["extendedmeasurementorfact_count"], 1)
        self.assertEqual(report["summary"]["warning_count"], 1)

        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            self.assertEqual(
                set(archive.namelist()),
                {
                    "event.csv",
                    "occurrence.csv",
                    "extendedmeasurementorfact.csv",
                    "meta.xml",
                    "validation-report.json",
                },
            )
            report_file = json.loads(archive.read("validation-report.json"))
            self.assertEqual(report_file, report)
            self.assertEqual(report_file["warnings"][0]["field"], "scientificNameID")

            events = list(csv.DictReader(io.StringIO(archive.read("event.csv").decode("utf-8"))))
            self.assertEqual(len(events), 2)
            self.assertEqual(events[1]["parentEventID"], tables["event"][0]["eventID"])
            occurrences = list(csv.DictReader(io.StringIO(archive.read("occurrence.csv").decode("utf-8"))))
            self.assertEqual(occurrences[0]["scientificName"], 'Species, "example"')
            self.assertEqual(
                occurrences[0]["eventID"],
                occurrences[0]["occurrenceID"].rsplit(":", maxsplit=1)[0],
            )

            root = ElementTree.fromstring(archive.read("meta.xml"))
            namespace = "{http://rs.tdwg.org/dwc/text/}"
            core = root.find(f"{namespace}core")
            self.assertIsNotNone(core)
            self.assertEqual(
                core.attrib["rowType"],
                "http://rs.tdwg.org/dwc/terms/Event",
            )
            self.assertEqual(core.find(f"{namespace}id").attrib["index"], "0")
            core_event_id = core.find(f"{namespace}field[@index='0'][@term='http://rs.tdwg.org/dwc/terms/eventID']")
            self.assertIsNotNone(core_event_id)
            extensions = root.findall(f"{namespace}extension")
            self.assertEqual(
                [extension.attrib["rowType"] for extension in extensions],
                [
                    "http://rs.tdwg.org/dwc/terms/Occurrence",
                    "http://rs.iobis.org/obis/terms/ExtendedMeasurementOrFact",
                ],
            )
            self.assertTrue(all(extension.find(f"{namespace}coreid") is not None for extension in extensions))
            occurrence_id_field = extensions[0].find(
                f"{namespace}field[@index='1'][@term='http://rs.tdwg.org/dwc/terms/occurrenceID']"
            )
            emof_measurement_type_id = extensions[1].find(
                f"{namespace}field[@index='3'][@term='http://rs.iobis.org/obis/terms/measurementTypeID']"
            )
            self.assertIsNotNone(occurrence_id_field)
            self.assertIsNotNone(emof_measurement_type_id)

    def test_validator_reports_blocking_record_errors_and_measurement_mismatch(self) -> None:
        """Missing inherited date, invalid coordinates, and unit mismatches block the archive."""
        tables = _valid_tables()
        tables["event"][0]["eventDate"] = None
        tables["event"][1]["eventDate"] = None
        tables["event"][1]["decimalLatitude"] = 91.0
        tables["extendedmeasurementorfact"][0]["measurementUnitID"] = "urn:wrong-unit"

        report = validate_obis_tables(tables)

        self.assertFalse(report["archive_checks_passed"])
        error_codes = {error["code"] for error in report["errors"]}
        self.assertIn("required_event_value_missing", error_codes)
        self.assertIn("invalid_coordinate", error_codes)
        self.assertIn("measurement_unit_mismatch", error_codes)
        with self.assertRaises(ObisArchiveValidationError) as raised:
            build_obis_archive(tables)
        self.assertEqual(raised.exception.report, report)

    def test_validator_rejects_unresolved_or_mismatched_extension_links(self) -> None:
        """Every occurrence and measurement must resolve to its intended Event."""
        tables = _valid_tables()
        tables["occurrence"][0]["eventID"] = "missing-event"
        tables["extendedmeasurementorfact"][0]["eventID"] = tables["event"][0]["eventID"]

        report = validate_obis_tables(tables)

        error_codes = {error["code"] for error in report["errors"]}
        self.assertIn("unresolved_event_reference", error_codes)
        self.assertIn("measurement_event_mismatch", error_codes)

    def test_event_requirements_can_be_inherited_from_parent(self) -> None:
        """Child Events may inherit required OBIS date and position values."""
        tables = _valid_tables()
        child = tables["event"][1]
        child["eventDate"] = None
        child["decimalLongitude"] = None
        child["decimalLatitude"] = None
        child["minimumDepthInMeters"] = None
        child["maximumDepthInMeters"] = None

        report = validate_obis_tables(tables)

        self.assertTrue(report["archive_checks_passed"])

    def test_empty_event_and_occurrence_tables_are_rejected(self) -> None:
        """An empty archive is not a usable OBIS occurrence dataset."""
        tables = _valid_tables()
        tables["event"] = []
        tables["occurrence"] = []
        tables["extendedmeasurementorfact"] = []

        report = validate_obis_tables(tables)

        self.assertFalse(report["archive_checks_passed"])
        self.assertEqual(
            {error["table"] for error in report["errors"] if error["code"] == "required_table_empty"},
            {"event", "occurrence"},
        )


def _valid_tables() -> ObisTables:
    """Return a representative valid archive dataset with one missing AphiaID."""
    parent_id = str(UUID("12345678-1234-5678-1234-567812345678"))
    image_id = str(UUID("22345678-1234-5678-1234-567812345678"))
    event_id = f"{parent_id}:{image_id}"
    occurrence_id = f"{event_id}:{UUID('32345678-1234-5678-1234-567812345678')}"
    timestamp = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
    common_event_values = {
        "eventDate": timestamp,
        "decimalLongitude": -4.0,
        "decimalLatitude": 49.0,
        "minimumDepthInMeters": 10.0,
        "maximumDepthInMeters": 10.0,
        "coordinateUncertaintyInMeters": 2.0,
        "institutionCode": "BODC",
        "datasetName": "Survey set",
        "footprintWKT": None,
        "dataGeneralizations": None,
        "eventRemarks": None,
        "samplingProtocol": None,
        "locationID": None,
        "locality": None,
    }
    return {
        "event": [
            {
                **common_event_values,
                "eventID": parent_id,
                "type": "Event",
                "parentEventID": None,
            },
            {
                **common_event_values,
                "eventID": event_id,
                "type": "StillImage",
                "parentEventID": parent_id,
            },
        ],
        "occurrence": [
            {
                "eventID": event_id,
                "occurrenceID": occurrence_id,
                "basisOfRecord": "HumanObservation",
                "occurrenceStatus": "present",
                "scientificName": 'Species, "example"',
                "scientificNameID": None,
                "identificationQualifier": None,
                "identifiedBy": "Observer",
                "identifiedByID": None,
                "identificationVerificationStatus": None,
                "identificationReferences": None,
                "catalogNumber": None,
                "occurrenceRemarks": None,
                "associatedMedia": "https://example.org/image",
                "associatedReferences": None,
            }
        ],
        "extendedmeasurementorfact": [
            {
                "eventID": event_id,
                "occurrenceID": occurrence_id,
                "measurementType": "annotation dimension",
                "measurementTypeID": None,
                "measurementValue": 42.0,
                "measurementUnit": "Pixels",
                "measurementUnitID": "http://vocab.nerc.ac.uk/collection/P06/current/PIXY/",
            }
        ],
    }
