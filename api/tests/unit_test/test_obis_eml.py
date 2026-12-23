"""Tests for EML metadata generation and optional taxonomy enrichment."""

from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase

from api.services.obis.eml import EML_NS, build_obis_eml


class ObisEmlTests(SimpleTestCase):
    """Verify EML defaults, optional metadata, and WoRMS taxonomy behavior."""

    def setUp(self) -> None:
        """Create empty Darwin Core tables for each metadata test."""
        self.tables = {
            "event": [],
            "occurrence": [],
            "extendedmeasurementorfact": [],
        }

    def test_emits_fallback_metadata_and_warnings(self) -> None:
        """Missing citation, abstract, and creator metadata use documented fallbacks."""
        xml, warnings = build_obis_eml(self.tables, title="Search export")
        root = ET.fromstring(xml)
        dataset = root.find(f"{{{EML_NS}}}dataset")

        self.assertIsNotNone(dataset)
        self.assertEqual(dataset.findtext(f"{{{EML_NS}}}title"), "Search export")
        self.assertEqual(dataset.findtext(f"{{{EML_NS}}}language"), "eng")
        self.assertEqual(
            dataset.findtext(f"{{{EML_NS}}}creator/{{{EML_NS}}}organizationName"),
            "British Oceanographic Data Centre (BODC)",
        )
        self.assertEqual(len(dataset.findall(f"{{{EML_NS}}}publisher")), 1)
        self.assertEqual(len(dataset.findall(f"{{{EML_NS}}}contact")), 1)
        self.assertEqual(len(dataset.findall(f"{{{EML_NS}}}intellectualRights")), 0)
        self.assertTrue(any("citation" in warning for warning in warnings))
        self.assertTrue(any("abstract" in warning for warning in warnings))
        self.assertTrue(any("creator" in warning for warning in warnings))

    @patch("api.services.obis.eml.CachedWoRMSClient")
    def test_emits_optional_metadata_and_deduplicated_taxonomic_coverage(self, client_class: Mock) -> None:
        """Optional project, method, licence, and taxonomy metadata are serialized."""
        self.tables["occurrence"] = [
            {"scientificNameID": "urn:lsid:marinespecies.org:taxname:123"},
            {"scientificNameID": "urn:lsid:marinespecies.org:taxname:123"},
            {"scientificNameID": None},
        ]
        client_class.return_value.bulk_classification.return_value = [
            {
                "aphia_id": 123,
                "scientific_name": "Example species",
                "rank": "Species",
                "classification": [{"scientific_name": "Example family", "rank": "Family"}],
            }
        ]

        xml, warnings = build_obis_eml(
            self.tables,
            title="AnnotationSet export",
            abstract="Source abstract",
            creators=[{"name": "Project creator", "uri": "https://orcid.org/0000-0000-0000-0001"}],
            license_name="CC BY 4.0",
            license_uri="https://creativecommons.org/licenses/by/4.0/",
            citation="Source citation",
            project_names=["Project B", "Project A", "Project A"],
            funding="Funding statement",
            method_descriptions=["Imaging", "Imaging", "Annotation"],
        )
        root = ET.fromstring(xml)
        dataset = root.find(f"{{{EML_NS}}}dataset")

        client_class.return_value.bulk_classification.assert_called_once_with([123])
        self.assertEqual(warnings, [])
        rights = dataset.find(f"{{{EML_NS}}}intellectualRights/{{{EML_NS}}}para/{{{EML_NS}}}ulink")
        self.assertEqual(rights.attrib["url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(
            [node.text for node in dataset.findall(f"{{{EML_NS}}}project/{{{EML_NS}}}title")],
            ["Project A", "Project B"],
        )
        self.assertEqual(
            [
                node.findtext(f".//{{{EML_NS}}}para")
                for node in dataset.findall(f"{{{EML_NS}}}methods/{{{EML_NS}}}methodStep")
            ],
            ["Annotation", "Imaging"],
        )
        coverage = dataset.find(f"{{{EML_NS}}}coverage/{{{EML_NS}}}taxonomicCoverage")
        self.assertIsNotNone(coverage)
        self.assertEqual(len(coverage.findall(f"{{{EML_NS}}}taxonomicClassification")), 2)

    @patch("api.services.obis.eml.CachedWoRMSClient")
    def test_taxonomy_service_failure_adds_warning_but_keeps_eml(self, client_class: Mock) -> None:
        """Unavailable WoRMS enrichment leaves valid EML and adds a warning."""
        self.tables["occurrence"] = [{"scientificNameID": "urn:lsid:marinespecies.org:taxname:123"}]
        client_class.return_value.bulk_classification.side_effect = RuntimeError("offline")

        xml, warnings = build_obis_eml(
            self.tables,
            title="Dataset",
            citation="Citation",
            abstract="Abstract",
            creators=[{"name": "Creator"}],
        )

        self.assertIsNotNone(ET.fromstring(xml))
        self.assertEqual(len(warnings), 1)
        self.assertIn("WoRMS taxonomy lookup was unavailable", warnings[0])

    @patch("api.services.obis.eml.CachedWoRMSClient")
    def test_no_taxon_ids_skip_worms_lookup(self, client_class: Mock) -> None:
        """Taxonomy enrichment is skipped when there are no usable scientificNameIDs."""
        self.tables["occurrence"] = [{"scientificNameID": None}, {"scientificNameID": "invalid"}]

        _, warnings = build_obis_eml(
            self.tables,
            title="Dataset",
            citation="Citation",
            abstract="Abstract",
            creators=[{"name": "Creator"}],
        )

        client_class.assert_not_called()
        self.assertEqual(warnings, [])
