"""Validation and Darwin Core Archive serialization for OBIS exports."""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Final, Literal, TypedDict
from urllib.parse import urlsplit
from uuid import UUID
from xml.etree import ElementTree

from api.services.obis.export import ObisTables

TableName = Literal["event", "occurrence", "extendedmeasurementorfact"]
TableRow = Mapping[str, object]
OCCURRENCE_ID_PARTS: Final = 3

EVENT_FIELDS: Final = (
    "eventID",
    "type",
    "parentEventID",
    "eventDate",
    "decimalLongitude",
    "decimalLatitude",
    "minimumDepthInMeters",
    "maximumDepthInMeters",
    "coordinateUncertaintyInMeters",
    "institutionCode",
    "datasetName",
    "footprintWKT",
    "dataGeneralizations",
    "eventRemarks",
    "samplingProtocol",
    "locationID",
    "locality",
)
OCCURRENCE_FIELDS: Final = (
    "eventID",
    "occurrenceID",
    "basisOfRecord",
    "occurrenceStatus",
    "scientificName",
    "scientificNameID",
    "identificationQualifier",
    "identifiedBy",
    "identifiedByID",
    "identificationVerificationStatus",
    "identificationReferences",
    "catalogNumber",
    "occurrenceRemarks",
    "associatedMedia",
    "associatedReferences",
)
EMOF_FIELDS: Final = (
    "eventID",
    "occurrenceID",
    "measurementType",
    "measurementTypeID",
    "measurementValue",
    "measurementUnit",
    "measurementUnitID",
)

_TABLE_FIELDS: Final[dict[TableName, tuple[str, ...]]] = {
    "event": EVENT_FIELDS,
    "occurrence": OCCURRENCE_FIELDS,
    "extendedmeasurementorfact": EMOF_FIELDS,
}
_TABLE_FILENAMES: Final[dict[TableName, str]] = {
    "event": "event.csv",
    "occurrence": "occurrence.csv",
    "extendedmeasurementorfact": "extendedmeasurementorfact.csv",
}
_REQUIRED_FIELDS: Final[dict[TableName, tuple[str, ...]]] = {
    "event": ("eventID",),
    "occurrence": (
        "eventID",
        "occurrenceID",
        "basisOfRecord",
        "occurrenceStatus",
        "scientificName",
    ),
    "extendedmeasurementorfact": (
        "eventID",
        "measurementType",
        "measurementValue",
        "measurementUnit",
        "measurementUnitID",
    ),
}
_DWCT = "http://rs.tdwg.org/dwc/terms/"
_DWCTEXT = "http://rs.tdwg.org/dwc/text/"
_OBIST = "http://rs.iobis.org/obis/terms/"
_EVENT_TERMS: Final = {field: f"{_DWCT}{field}" for field in EVENT_FIELDS if field != "type"}
_EVENT_TERMS["type"] = "http://purl.org/dc/terms/type"
_OCCURRENCE_TERMS: Final = {field: f"{_DWCT}{field}" for field in OCCURRENCE_FIELDS}
_EMOF_TERMS: Final = {
    field: f"{_DWCT}{field}"
    for field in EMOF_FIELDS
    if field not in {"eventID", "measurementTypeID", "measurementUnitID"}
}
_EMOF_TERMS["measurementTypeID"] = f"{_OBIST}measurementTypeID"
_EMOF_TERMS["measurementUnitID"] = f"{_OBIST}measurementUnitID"

_UNITS_BY_MEASUREMENT: Final = {
    "image area": (
        "Square metres",
        "http://vocab.nerc.ac.uk/collection/P06/current/UMSQ/",
    ),
    "annotation dimension": (
        "Pixels",
        "http://vocab.nerc.ac.uk/collection/P06/current/PIXY/",
    ),
}
_BASIS_OF_RECORD: Final = {"HumanObservation", "MachineObservation"}


class ValidationIssue(TypedDict):
    """One actionable validation finding."""

    table: TableName
    record_id: str | None
    field: str
    code: str
    message: str


class ValidationSummary(TypedDict):
    """Record and issue counts for a generated archive."""

    event_count: int | None
    occurrence_count: int | None
    extendedmeasurementorfact_count: int | None
    error_count: int
    warning_count: int


class ValidationReport(TypedDict):
    """Machine-readable validation results for the archive."""

    archive_checks_passed: bool
    summary: ValidationSummary
    errors: list[ValidationIssue]
    warnings: list[ValidationIssue]
    metadata_warnings: list[str]
    publication_ready: bool | None
    obis_tool_validation: dict[str, object]


class ObisArchiveValidationError(ValueError):
    """Raised when validation prevents an archive from being generated."""

    def __init__(self, report: ValidationReport) -> None:
        """Initialize the error with its validation report.

        Args:
            report: The report containing the blocking validation errors.
        """
        self.report = report
        super().__init__("The OBIS archive contains blocking validation errors.")


class _IssueCollector:
    """Collect structured validation findings."""

    def __init__(self) -> None:
        """Initialize an empty finding collection."""
        self.items: list[ValidationIssue] = []

    def add(
        self,
        table: TableName,
        record_id: str | None,
        field: str,
        finding: tuple[str, str],
    ) -> None:
        """Append one validation finding.

        Args:
            table: The table containing the finding.
            record_id: The affected record identifier, when available.
            field: The affected field or table marker.
            finding: The machine-readable code and human-readable message.
        """
        code, message = finding
        self.items.append(
            {
                "table": table,
                "record_id": record_id,
                "field": field,
                "code": code,
                "message": message,
            }
        )


def validate_obis_tables(tables: ObisTables) -> ValidationReport:
    """Validate required values and links across the three OBIS tables.

    Args:
        tables: The Event, Occurrence, and eMoF rows to validate.

    Returns:
        A structured report containing validation findings and record counts.
    """
    errors = _IssueCollector()
    warnings = _IssueCollector()
    table_rows: dict[TableName, Sequence[TableRow]] = {table: tables.get(table, []) for table in _TABLE_FIELDS}

    _validate_required_values(tables, table_rows, errors)
    event_ids = _validate_event_rows(table_rows["event"], errors)
    _validate_event_hierarchy(table_rows["event"], event_ids, errors)
    occurrence_ids = _validate_occurrence_rows(table_rows["occurrence"], errors, warnings)
    _validate_occurrence_event_links(table_rows["occurrence"], event_ids, errors)
    _validate_measurement_rows(table_rows["extendedmeasurementorfact"], errors)
    _validate_measurement_links(
        table_rows["extendedmeasurementorfact"],
        event_ids,
        occurrence_ids,
        errors,
    )
    for annotation_id in tables.get("omitted_annotation_ids", []):
        warnings.add(
            "occurrence",
            annotation_id,
            "scientificNameID",
            (
                "annotation_omitted_missing_aphia_id",
                "Annotation omitted from Occurrence and annotation-level eMoF rows because its label has no AphiaID.",
            ),
        )

    error_count = len(errors.items)
    warning_count = len(warnings.items)
    summary: ValidationSummary = {
        "event_count": len(table_rows["event"]),
        "occurrence_count": len(table_rows["occurrence"]),
        "extendedmeasurementorfact_count": len(table_rows["extendedmeasurementorfact"]),
        "error_count": error_count,
        "warning_count": warning_count,
    }
    return {
        "archive_checks_passed": error_count == 0,
        "summary": summary,
        "errors": errors.items,
        "warnings": warnings.items,
        "metadata_warnings": [],
        "publication_ready": None,
        "obis_tool_validation": {"status": "not_run", "checks_passed": None, "warning": None, "report": None},
    }


def _validate_required_values(
    tables: ObisTables,
    table_rows: Mapping[TableName, Sequence[TableRow]],
    errors: _IssueCollector,
) -> None:
    """Check that every table and required field is present.

    Args:
        tables: The original OBIS table mapping.
        table_rows: Rows normalized for each required table.
        errors: The collector to which validation errors are added.
    """
    for table, rows in table_rows.items():
        if table not in tables:
            errors.add(
                table,
                None,
                "$table",
                ("required_table_missing", f"The '{table}' table is required for this archive."),
            )
        if table == "event" and not rows:
            errors.add(
                table,
                None,
                "$table",
                ("required_table_empty", f"The '{table}' table must contain at least one record."),
            )
        if table == "occurrence" and not rows and not tables.get("omitted_annotation_ids"):
            errors.add(
                table,
                None,
                "$table",
                ("required_table_empty", f"The '{table}' table must contain at least one record."),
            )
        for row in rows:
            for field in _REQUIRED_FIELDS[table]:
                if not _has_value(row.get(field)):
                    errors.add(
                        table,
                        _record_id(table, row),
                        field,
                        ("required_value_missing", f"Required field '{field}' must have a value."),
                    )


def _validate_event_rows(
    rows: Sequence[TableRow],
    errors: _IssueCollector,
) -> dict[str, TableRow]:
    """Validate Event values and return the unique Event lookup.

    Args:
        rows: Event rows to validate.
        errors: The collector to which validation errors are added.

    Returns:
        Event rows keyed by their unique event identifiers.
    """
    event_ids: dict[str, TableRow] = {}
    for row in rows:
        record_id = _record_id("event", row)
        event_id = _text_value(row.get("eventID"))
        if event_id and not _valid_event_id(event_id):
            errors.add(
                "event",
                record_id,
                "eventID",
                ("invalid_identifier", "eventID must be a UUID or '{image-set-UUID}:{image-UUID}'."),
            )
        if event_id in event_ids:
            errors.add(
                "event",
                record_id,
                "eventID",
                ("duplicate_identifier", f"eventID '{event_id}' is not unique."),
            )
        elif event_id:
            event_ids[event_id] = row
        location_id = _text_value(row.get("locationID"))
        if location_id and not _valid_uri(location_id):
            errors.add(
                "event",
                record_id,
                "locationID",
                ("invalid_uri", "locationID must be an absolute URI when provided."),
            )
        _validate_event(row, record_id, errors)
    return event_ids


def _validate_event_hierarchy(  # noqa: C901, PLR0912
    rows: Sequence[TableRow],
    event_ids: Mapping[str, TableRow],
    errors: _IssueCollector,
) -> None:
    """Check the one-level image-set to image Event hierarchy and reject cycles.

    Args:
        rows: Event rows to validate.
        event_ids: Event rows keyed by their identifiers.
        errors: The collector to which validation errors are added.
    """
    parent_by_id: dict[str, str] = {}
    for row in rows:
        parent_id = _text_value(row.get("parentEventID"))
        event_id = _text_value(row.get("eventID"))
        record_id = _record_id("event", row)
        event_type = _text_value(row.get("type"))
        if not parent_id and event_type != "Event":
            errors.add(
                "event", record_id, "type", ("invalid_event_type", "A root image-set Event must have type 'Event'.")
            )
        if not parent_id:
            continue
        parent_by_id[event_id or ""] = parent_id
        if not _valid_event_id(parent_id):
            errors.add(
                "event",
                record_id,
                "parentEventID",
                ("invalid_identifier", "parentEventID must use the exported Event identifier format."),
            )
        if parent_id not in event_ids:
            errors.add(
                "event",
                record_id,
                "parentEventID",
                (
                    "unresolved_event_reference",
                    f"parentEventID '{parent_id}' does not identify an Event.",
                ),
            )
        elif parent_id == _text_value(row.get("eventID")):
            errors.add(
                "event",
                record_id,
                "parentEventID",
                ("self_referencing_event", "An Event cannot be its own parent."),
            )
        else:
            if event_type != "StillImage":
                errors.add(
                    "event",
                    record_id,
                    "type",
                    ("invalid_event_type", "A child image Event must have type 'StillImage'."),
                )
            parent = event_ids[parent_id]
            if _text_value(parent.get("parentEventID")):
                errors.add(
                    "event",
                    record_id,
                    "parentEventID",
                    ("invalid_event_hierarchy", "Image Events must link directly to a root image-set Event."),
                )
            if _text_value(parent.get("type")) != "Event":
                errors.add(
                    "event",
                    record_id,
                    "parentEventID",
                    ("invalid_event_hierarchy", "A child image Event must have a parent of type 'Event'."),
                )
            elif event_id.partition(":")[0] != parent_id:
                errors.add(
                    "event",
                    record_id,
                    "parentEventID",
                    ("event_parent_id_mismatch", "A child Event identifier must begin with its parent image-set UUID."),
                )
    for event_id in parent_by_id:
        if event_id not in event_ids:
            continue
        current = event_id
        visited: set[str] = set()
        while current in parent_by_id:
            if current in visited:
                errors.add(
                    "event",
                    _record_id("event", event_ids[event_id]),
                    "parentEventID",
                    ("cyclic_event_hierarchy", "Event parent links must not contain a cycle."),
                )
                break
            visited.add(current)
            current = parent_by_id[current]


def _validate_occurrence_rows(  # noqa: C901
    rows: Sequence[TableRow],
    errors: _IssueCollector,
    warnings: _IssueCollector,
) -> dict[str, TableRow]:
    """Validate Occurrence values and return the unique Occurrence lookup.

    Args:
        rows: Occurrence rows to validate.
        errors: The collector to which validation errors are added.
        warnings: The collector to which validation warnings are added.

    Returns:
        Occurrence rows keyed by their unique occurrence identifiers.
    """
    occurrence_ids: dict[str, TableRow] = {}
    for row in rows:
        record_id = _record_id("occurrence", row)
        occurrence_id = _text_value(row.get("occurrenceID"))
        if occurrence_id and not _valid_occurrence_id(occurrence_id):
            errors.add(
                "occurrence",
                record_id,
                "occurrenceID",
                ("invalid_identifier", "occurrenceID must be '{image-set-UUID}:{image-UUID}:{annotation-UUID}'."),
            )
        if occurrence_id in occurrence_ids:
            errors.add(
                "occurrence",
                record_id,
                "occurrenceID",
                ("duplicate_identifier", f"occurrenceID '{occurrence_id}' is not unique."),
            )
        elif occurrence_id:
            occurrence_ids[occurrence_id] = row
        if not _has_value(row.get("scientificNameID")):
            warnings.add(
                "occurrence",
                record_id,
                "scientificNameID",
                (
                    "taxon_identifier_missing",
                    "No AphiaID/WoRMS identifier is available for this scientific name.",
                ),
            )
        else:
            scientific_name_id = _text_value(row.get("scientificNameID"))
            if scientific_name_id and not _valid_uri(scientific_name_id):
                errors.add(
                    "occurrence",
                    record_id,
                    "scientificNameID",
                    ("invalid_uri", "scientificNameID must be an absolute URI when provided."),
                )
        for field in ("identifiedByID", "associatedMedia", "associatedReferences"):
            raw_value = _text_value(row.get(field))
            if raw_value:
                for uri in raw_value.split("|"):
                    if not _valid_uri(uri.strip()):
                        errors.add(
                            "occurrence",
                            record_id,
                            field,
                            ("invalid_uri", f"{field} must contain only absolute URIs separated by '|'."),
                        )
        _validate_occurrence(row, record_id, errors)
    return occurrence_ids


def _validate_occurrence_event_links(
    rows: Sequence[TableRow],
    event_ids: Mapping[str, TableRow],
    errors: _IssueCollector,
) -> None:
    """Ensure every Occurrence references an image-level Event.

    Args:
        rows: Occurrence rows to validate.
        event_ids: Event rows keyed by their identifiers.
        errors: The collector to which validation errors are added.
    """
    for row in rows:
        event_id = _text_value(row.get("eventID"))
        occurrence_id = _text_value(row.get("occurrenceID"))
        if not event_id:
            continue
        record_id = _record_id("occurrence", row)
        event = event_ids.get(event_id)
        if event is None:
            errors.add(
                "occurrence",
                record_id,
                "eventID",
                ("unresolved_event_reference", f"eventID '{event_id}' does not identify an Event."),
            )
        elif not _text_value(event.get("parentEventID")):
            errors.add(
                "occurrence",
                record_id,
                "eventID",
                ("occurrence_event_not_child", "Occurrences must reference an image-level child Event."),
            )
        elif occurrence_id and not occurrence_id.startswith(f"{event_id}:"):
            errors.add(
                "occurrence",
                record_id,
                "occurrenceID",
                ("occurrence_event_id_mismatch", "occurrenceID must begin with its referenced Event ID."),
            )
        else:
            for field in ("eventDate", "decimalLatitude", "decimalLongitude"):
                if not _has_value(_inherited_event_value(event, event_ids, field)):
                    errors.add(
                        "occurrence",
                        record_id,
                        "eventID",
                        (
                            "required_event_value_missing",
                            f"The referenced Event or its ancestors must provide '{field}'.",
                        ),
                    )


def _inherited_event_value(
    event: TableRow,
    event_ids: Mapping[str, TableRow],
    field: str,
) -> object | None:
    """Resolve an Event value through its parent hierarchy without looping.

    Args:
        event: The Event row at which to start the lookup.
        event_ids: Event rows keyed by their identifiers.
        field: The field whose inherited value should be resolved.

    Returns:
        The first populated field value, or None if no value can be resolved.
    """
    current = event
    visited: set[str] = set()
    while True:
        value = current.get(field)
        if _has_value(value):
            return value
        current_id = _text_value(current.get("eventID"))
        if current_id:
            if current_id in visited:
                return None
            visited.add(current_id)
        parent_id = _text_value(current.get("parentEventID"))
        if not parent_id or parent_id not in event_ids:
            return None
        current = event_ids[parent_id]


def _validate_measurement_rows(
    rows: Sequence[TableRow],
    errors: _IssueCollector,
) -> None:
    """Validate the numeric value and unit mapping of every eMoF row.

    Args:
        rows: eMoF rows to validate.
        errors: The collector to which validation errors are added.
    """
    for row in rows:
        _validate_measurement(row, _record_id("extendedmeasurementorfact", row), errors)


def _validate_measurement_links(
    rows: Sequence[TableRow],
    event_ids: Mapping[str, TableRow],
    occurrence_ids: Mapping[str, TableRow],
    errors: _IssueCollector,
) -> None:
    """Ensure eMoF references resolve and occurrence measurements share an Event.

    Args:
        rows: eMoF rows to validate.
        event_ids: Event rows keyed by their identifiers.
        occurrence_ids: Occurrence rows keyed by their identifiers.
        errors: The collector to which validation errors are added.
    """
    for row in rows:
        record_id = _record_id("extendedmeasurementorfact", row)
        event_id = _text_value(row.get("eventID"))
        occurrence_id = _text_value(row.get("occurrenceID"))
        if not event_id:
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "eventID",
                ("required_value_missing", "Every eMoF row must reference an Event."),
            )
        elif event_id not in event_ids:
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "eventID",
                ("unresolved_event_reference", f"eventID '{event_id}' does not identify an Event."),
            )
        elif not _text_value(event_ids[event_id].get("parentEventID")):
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "eventID",
                ("measurement_event_not_child", "Measurements must reference an image-level child Event."),
            )
        measurement_type = _text_value(row.get("measurementType"))
        if measurement_type == "image area" and occurrence_id:
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "occurrenceID",
                ("unexpected_occurrence_reference", "Image-area measurements must not reference an Occurrence."),
            )
        elif measurement_type == "annotation dimension" and not occurrence_id:
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "occurrenceID",
                ("required_occurrence_reference", "Annotation-dimension measurements must reference an Occurrence."),
            )
        if occurrence_id:
            occurrence = occurrence_ids.get(occurrence_id)
            if occurrence is None:
                errors.add(
                    "extendedmeasurementorfact",
                    record_id,
                    "occurrenceID",
                    (
                        "unresolved_occurrence_reference",
                        f"occurrenceID '{occurrence_id}' does not identify an Occurrence.",
                    ),
                )
            elif _text_value(occurrence.get("eventID")) != event_id:
                errors.add(
                    "extendedmeasurementorfact",
                    record_id,
                    "occurrenceID",
                    (
                        "measurement_event_mismatch",
                        "The measurement and Occurrence must reference the same Event.",
                    ),
                )


def build_obis_archive(
    tables: ObisTables,
    eml_xml: str | None = None,
    metadata_warnings: list[str] | None = None,
) -> tuple[bytes, ValidationReport]:
    """Validate tables and return a DwC-A ZIP with its validation report.

    Args:
        tables: The Event, Occurrence, and eMoF rows to serialize.
        eml_xml: Optional EML dataset metadata document to include in the archive.
        metadata_warnings: Non-blocking EML metadata warnings to add to the report.

    Returns:
        The ZIP archive bytes and their successful validation report.

    Raises:
        ObisArchiveValidationError: The supplied tables contain blocking errors.
    """
    report = validate_obis_tables(tables)
    report["metadata_warnings"] = metadata_warnings or []
    xml_errors = validate_obis_xml(_meta_xml(include_eml=eml_xml is not None), eml_xml)
    for error in xml_errors:
        report["errors"].append(
            {
                "table": "event",
                "record_id": None,
                "field": "$xml",
                "code": "invalid_archive_metadata",
                "message": error,
            }
        )
    report["summary"]["error_count"] = len(report["errors"])
    report["archive_checks_passed"] = not report["errors"]
    if not report["archive_checks_passed"]:
        raise ObisArchiveValidationError(report)

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as output:
        for table, filename in _TABLE_FILENAMES.items():
            output.writestr(filename, _csv_content(table_rows=tables[table], fields=_TABLE_FIELDS[table]))
        output.writestr("meta.xml", _meta_xml(include_eml=eml_xml is not None))
        if eml_xml is not None:
            output.writestr("eml.xml", eml_xml)
        output.writestr("validation-report.json", json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return archive.getvalue(), report


def validate_obis_xml(meta_xml: str, eml_xml: str | None) -> list[str]:  # noqa: C901, PLR0912, PLR0915
    """Validate generated DwC-A metadata XML structure and required EML fields.

    Args:
        meta_xml: Darwin Core Archive descriptor XML.
        eml_xml: EML metadata XML, or None when no EML is included.

    Returns:
        Human-readable XML metadata validation errors.
    """
    errors: list[str] = []
    try:
        root = ElementTree.fromstring(meta_xml)
    except ElementTree.ParseError as exc:
        return [f"meta.xml is not well-formed XML: {exc}."]

    if root.tag != f"{{{_DWCTEXT}}}archive":
        errors.append("meta.xml root element must be a Darwin Core Text archive.")
    table_nodes = [node for node in root if node.tag.endswith("}core") or node.tag.endswith("}extension")]
    declared_files = [node.attrib.get("rowType") for node in table_nodes]
    if not declared_files or declared_files[0] != "http://rs.tdwg.org/dwc/terms/Event":
        errors.append("meta.xml must declare Event as the core row type.")
    if "http://rs.tdwg.org/dwc/terms/Occurrence" not in declared_files:
        errors.append("meta.xml must declare the Occurrence extension.")
    if "http://rs.iobis.org/obis/terms/ExtendedMeasurementOrFact" not in declared_files:
        errors.append("meta.xml must declare the OBIS ExtendedMeasurementOrFact extension.")
    expected_rows = {
        "http://rs.tdwg.org/dwc/terms/Event": ("event.csv", EVENT_FIELDS),
        "http://rs.tdwg.org/dwc/terms/Occurrence": ("occurrence.csv", OCCURRENCE_FIELDS),
        "http://rs.iobis.org/obis/terms/ExtendedMeasurementOrFact": ("extendedmeasurementorfact.csv", EMOF_FIELDS),
    }
    for table in table_nodes:
        row_type = table.attrib.get("rowType")
        expected = expected_rows.get(row_type or "")
        if expected is None:
            errors.append(f"meta.xml declares unsupported row type '{row_type}'.")
            continue
        file_nodes = table.findall(f"{{{_DWCTEXT}}}files/{{{_DWCTEXT}}}location")
        if len(file_nodes) != 1 or (file_nodes and (file_nodes[0].text or "").strip() != expected[0]):
            errors.append(f"meta.xml row type '{row_type}' must point to '{expected[0]}'.")
        field_nodes = table.findall(f"{{{_DWCTEXT}}}field")
        id_node = table.find(f"{{{_DWCTEXT}}}id")
        core_id_node = table.find(f"{{{_DWCTEXT}}}coreid")
        if row_type == "http://rs.tdwg.org/dwc/terms/Event":
            if len(field_nodes) != len(expected[1]):
                errors.append(f"meta.xml row type '{row_type}' must map all {len(expected[1])} table fields.")
            if id_node is None or id_node.attrib.get("index") != "0":
                errors.append("meta.xml Event core identifier must use column index 0.")
        else:
            expected_extension_fields = len(expected[1]) - 1
            if len(field_nodes) != expected_extension_fields:
                errors.append(
                    f"meta.xml extension '{row_type}' must map all {expected_extension_fields} non-core fields."
                )
            if core_id_node is None or core_id_node.attrib.get("index") != "0":
                errors.append(f"meta.xml extension '{row_type}' must link to core column index 0.")

    if eml_xml is not None:
        try:
            eml = ElementTree.fromstring(eml_xml)
        except ElementTree.ParseError as exc:
            errors.append(f"eml.xml is not well-formed XML: {exc}.")
        else:
            if eml.tag != "{eml://ecoinformatics.org/eml-2.2.0}eml":
                errors.append("eml.xml root element must use the EML 2.2 namespace.")
            dataset = eml.find("{eml://ecoinformatics.org/eml-2.2.0}dataset")
            if dataset is None:
                errors.append("eml.xml must contain a dataset element.")
            else:
                for required in ("title", "creator", "metadataProvider", "pubDate", "language", "abstract", "contact"):
                    element = dataset.find(f"{{eml://ecoinformatics.org/eml-2.2.0}}{required}")
                    if element is None:
                        errors.append(f"eml.xml dataset is missing required {required} metadata.")
                    elif (
                        required not in {"creator", "metadataProvider", "contact"}
                        and not "".join(element.itertext()).strip()
                    ):
                        errors.append(f"eml.xml dataset {required} must not be empty.")
            if root.attrib.get("metadata") != "eml.xml":
                errors.append("meta.xml must reference eml.xml when EML metadata is included.")
    elif "metadata" in root.attrib:
        errors.append("meta.xml references EML metadata but eml.xml was not supplied.")
    return errors


def _validate_event(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate Event coordinates, dates, depth, and uncertainty.

    Args:
        row: The Event row to validate.
        record_id: The Event identifier, when available.
        errors: The collector to which validation errors are added.
    """
    _validate_event_date(row, record_id, errors)
    _validate_event_coordinates(row, record_id, errors)
    _validate_event_depth(row, record_id, errors)
    _validate_event_uncertainty(row, record_id, errors)


def _validate_event_date(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate an Event date as an ISO date or date/time.

    Args:
        row: The Event row to validate.
        record_id: The Event identifier, when available.
        errors: The collector to which validation errors are added.
    """
    event_date = row.get("eventDate")
    if _has_value(event_date) and not _is_iso_date(event_date):
        errors.add(
            "event",
            record_id,
            "eventDate",
            ("invalid_date", "eventDate must be a date or ISO 8601 date/time."),
        )


def _validate_event_coordinates(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate latitude and longitude ranges.

    Args:
        row: The Event row to validate.
        record_id: The Event identifier, when available.
        errors: The collector to which validation errors are added.
    """
    for field, minimum, maximum in (
        ("decimalLatitude", -90.0, 90.0),
        ("decimalLongitude", -180.0, 180.0),
    ):
        value = row.get(field)
        if not _has_value(value):
            continue
        number = _numeric_value(value)
        if number is None or not minimum <= number <= maximum:
            errors.add(
                "event",
                record_id,
                field,
                (
                    "invalid_coordinate",
                    f"{field} must be a finite number between {minimum:g} and {maximum:g}.",
                ),
            )


def _validate_event_depth(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate non-negative depth values and their range.

    Args:
        row: The Event row to validate.
        record_id: The Event identifier, when available.
        errors: The collector to which validation errors are added.
    """
    minimum_depth = _validate_depth_value(row.get("minimumDepthInMeters"), "minimumDepthInMeters", record_id, errors)
    maximum_depth = _validate_depth_value(row.get("maximumDepthInMeters"), "maximumDepthInMeters", record_id, errors)
    if minimum_depth is not None and maximum_depth is not None and minimum_depth > maximum_depth:
        errors.add(
            "event",
            record_id,
            "minimumDepthInMeters",
            ("invalid_depth_range", "minimumDepthInMeters cannot exceed maximumDepthInMeters."),
        )


def _validate_depth_value(
    value: object,
    field: str,
    record_id: str | None,
    errors: _IssueCollector,
) -> float | None:
    """Return a valid depth value or add a validation error.

    Args:
        value: The candidate depth value.
        field: The Darwin Core depth field name.
        record_id: The Event identifier, when available.
        errors: The collector to which validation errors are added.

    Returns:
        The finite non-negative depth, or None when absent or invalid.
    """
    if not _has_value(value):
        return None
    number = _numeric_value(value)
    if number is None or number < 0:
        errors.add(
            "event",
            record_id,
            field,
            ("invalid_depth", f"{field} must be a finite non-negative number of metres."),
        )
        return None
    return number


def _validate_event_uncertainty(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate optional coordinate uncertainty when present.

    Args:
        row: The Event row to validate.
        record_id: The Event identifier, when available.
        errors: The collector to which validation errors are added.
    """
    uncertainty = row.get("coordinateUncertaintyInMeters")
    if _has_value(uncertainty):
        number = _numeric_value(uncertainty)
        if number is None or number <= 0:
            errors.add(
                "event",
                record_id,
                "coordinateUncertaintyInMeters",
                (
                    "invalid_coordinate_uncertainty",
                    "coordinateUncertaintyInMeters must be a finite number greater than zero.",
                ),
            )


def _validate_occurrence(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate Darwin Core controlled fields on an Occurrence row.

    Args:
        row: The Occurrence row to validate.
        record_id: The Occurrence identifier, when available.
        errors: The collector to which validation errors are added.
    """
    basis = row.get("basisOfRecord")
    if _has_value(basis) and (not isinstance(basis, str) or basis not in _BASIS_OF_RECORD):
        errors.add(
            "occurrence",
            record_id,
            "basisOfRecord",
            ("invalid_basis_of_record", "basisOfRecord must be HumanObservation or MachineObservation."),
        )
    status = row.get("occurrenceStatus")
    if _has_value(status) and status not in ("present", "absent"):
        errors.add(
            "occurrence",
            record_id,
            "occurrenceStatus",
            ("invalid_occurrence_status", "occurrenceStatus must be 'present' or 'absent'."),
        )


def _validate_measurement(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate numeric eMoF values and the agreed type/unit pairings.

    Args:
        row: The eMoF row to validate.
        record_id: The associated record identifier, when available.
        errors: The collector to which validation errors are added.
    """
    value = row.get("measurementValue")
    if _has_value(value):
        number = _numeric_value(value)
        if number is None or number < 0:
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "measurementValue",
                ("invalid_measurement_value", "measurementValue must be a finite non-negative number."),
            )
    measurement_type = _text_value(row.get("measurementType"))
    measurement_type_id = _text_value(row.get("measurementTypeID"))
    if measurement_type_id and not _valid_uri(measurement_type_id):
        errors.add(
            "extendedmeasurementorfact",
            record_id,
            "measurementTypeID",
            ("invalid_uri", "measurementTypeID must be an absolute URI when provided."),
        )
    unit_id = _text_value(row.get("measurementUnitID"))
    if unit_id and not _valid_uri(unit_id):
        errors.add(
            "extendedmeasurementorfact",
            record_id,
            "measurementUnitID",
            ("invalid_uri", "measurementUnitID must be an absolute URI when provided."),
        )
    expected_unit = _UNITS_BY_MEASUREMENT.get(measurement_type or "")
    if expected_unit is not None and (
        row.get("measurementUnit") != expected_unit[0] or row.get("measurementUnitID") != expected_unit[1]
    ):
        errors.add(
            "extendedmeasurementorfact",
            record_id,
            "measurementUnitID",
            (
                "measurement_unit_mismatch",
                f"Measurement type '{measurement_type}' requires unit '{expected_unit[0]}' "
                f"and unit ID '{expected_unit[1]}'.",
            ),
        )
    elif measurement_type and expected_unit is None:
        errors.add(
            "extendedmeasurementorfact",
            record_id,
            "measurementType",
            (
                "unsupported_measurement_type",
                f"Measurement type '{measurement_type}' has no approved unit mapping.",
            ),
        )


def _csv_content(table_rows: Sequence[TableRow], fields: tuple[str, ...]) -> str:
    """Serialize a table with a stable header and RFC 4180-compatible quoting.

    Args:
        table_rows: Rows to serialize.
        fields: Ordered field names for the header and row values.

    Returns:
        The serialized CSV text.
    """
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(fields)
    for row in table_rows:
        writer.writerow([_csv_value(row.get(field)) for field in fields])
    return buffer.getvalue()


def _meta_xml(include_eml: bool = False) -> str:
    """Describe the Event core and its Occurrence and OBIS eMoF extensions.

    Returns:
        The Darwin Core Archive metadata XML.
    """
    xsi = "http://www.w3.org/2001/XMLSchema-instance"
    ElementTree.register_namespace("", _DWCTEXT)
    ElementTree.register_namespace("xsi", xsi)
    attributes = {f"{{{xsi}}}schemaLocation": (f"{_DWCTEXT} http://rs.tdwg.org/dwc/text/tdwg_dwc_text.xsd")}
    if include_eml:
        attributes["metadata"] = "eml.xml"
    root = ElementTree.Element(
        f"{{{_DWCTEXT}}}archive",
        attributes,
    )
    core = _table_element(root, "core", "http://rs.tdwg.org/dwc/terms/Event", "event.csv")
    ElementTree.SubElement(core, f"{{{_DWCTEXT}}}id", {"index": "0"})
    _add_fields(core, EVENT_FIELDS, _EVENT_TERMS)

    occurrence = _table_element(
        root,
        "extension",
        "http://rs.tdwg.org/dwc/terms/Occurrence",
        "occurrence.csv",
    )
    ElementTree.SubElement(occurrence, f"{{{_DWCTEXT}}}coreid", {"index": "0"})
    _add_fields(occurrence, OCCURRENCE_FIELDS, _OCCURRENCE_TERMS, start=1)

    emof = _table_element(
        root,
        "extension",
        "http://rs.iobis.org/obis/terms/ExtendedMeasurementOrFact",
        "extendedmeasurementorfact.csv",
    )
    ElementTree.SubElement(emof, f"{{{_DWCTEXT}}}coreid", {"index": "0"})
    _add_fields(emof, EMOF_FIELDS, _EMOF_TERMS, start=1)
    return ElementTree.tostring(root, encoding="unicode", xml_declaration=True)


def _table_element(
    root: ElementTree.Element,
    element_name: str,
    row_type: str,
    filename: str,
) -> ElementTree.Element:
    """Add a core/extension table declaration and its CSV settings.

    Args:
        root: The archive element to which the declaration is added.
        element_name: The declaration element name, such as core or extension.
        row_type: The URI identifying the row type.
        filename: The table's CSV filename.

    Returns:
        The newly created table declaration element.
    """
    table = ElementTree.SubElement(
        root,
        f"{{{_DWCTEXT}}}{element_name}",
        {
            "rowType": row_type,
            "encoding": "UTF-8",
            "fieldsTerminatedBy": ",",
            "linesTerminatedBy": r"\n",
            "fieldsEnclosedBy": '"',
            "ignoreHeaderLines": "1",
        },
    )
    files = ElementTree.SubElement(table, f"{{{_DWCTEXT}}}files")
    ElementTree.SubElement(files, f"{{{_DWCTEXT}}}location").text = filename
    return table


def _add_fields(
    table: ElementTree.Element,
    fields: tuple[str, ...],
    terms: Mapping[str, str],
    *,
    start: int = 0,
) -> None:
    """Map table columns to their Darwin Core or OBIS terms.

    Args:
        table: The table declaration to update.
        fields: Ordered field names in the CSV table.
        terms: Term URIs keyed by field name.
        start: The first field index to include.
    """
    for index, field in enumerate(fields[start:], start=start):
        term = terms.get(field)
        if term is not None:
            ElementTree.SubElement(
                table,
                f"{{{_DWCTEXT}}}field",
                {"index": str(index), "term": term},
            )


def _record_id(table: TableName, row: TableRow) -> str | None:
    """Return the most useful source identifier for a validation issue.

    Args:
        table: The table containing the row.
        row: The row for which an identifier is needed.

    Returns:
        The row's preferred identifier, or None when it has no usable identifier.
    """
    if table == "event":
        field = "eventID"
    elif table == "occurrence":
        field = "occurrenceID"
    else:
        field = "occurrenceID" if _has_value(row.get("occurrenceID")) else "eventID"
    return _text_value(row.get(field))


def _has_value(value: object) -> bool:
    """Return whether a value is present and not an empty string.

    Args:
        value: The value to inspect.

    Returns:
        True when the value is present; otherwise False.
    """
    return value is not None and not (isinstance(value, str) and not value.strip())


def _text_value(value: object) -> str | None:
    """Return a stripped non-empty string value.

    Args:
        value: The candidate string value.

    Returns:
        The stripped string, or None when the value is not usable text.
    """
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _numeric_value(value: object) -> float | None:
    """Convert supported numeric values while rejecting booleans and non-finite data.

    Args:
        value: The candidate numeric value.

    Returns:
        A finite float, or None when the value is unsupported or non-finite.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _valid_event_id(value: str) -> bool:
    """Check an exported Event ID: one UUID or two UUIDs joined by a colon."""
    parts = value.split(":")
    if len(parts) not in {1, 2}:
        return False
    try:
        return all(str(UUID(part)) == part.lower() for part in parts)
    except (ValueError, AttributeError):
        return False


def _valid_occurrence_id(value: str) -> bool:
    """Check the exporter Occurrence ID format, including its Annotation UUID."""
    parts = value.split(":")
    if len(parts) != OCCURRENCE_ID_PARTS:
        return False
    try:
        return all(str(UUID(part)) == part.lower() for part in parts)
    except (ValueError, AttributeError):
        return False


def _valid_uri(value: str) -> bool:
    """Return whether a value is a syntactically absolute URI reference."""
    try:
        parsed = urlsplit(value.strip())
        return bool(parsed.scheme and (parsed.netloc or parsed.path))
    except ValueError:
        return False


def _is_iso_date(value: object) -> bool:
    """Check that the value is a date/datetime or parseable ISO 8601 text.

    Args:
        value: The candidate date value.

    Returns:
        True when the value is a supported ISO date or date/time; otherwise False.
    """
    if isinstance(value, datetime | date):
        return True
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
    return True


def _csv_value(value: object) -> str:
    """Convert values to CSV text using OBIS-compatible date formats.

    Args:
        value: The value to serialize.

    Returns:
        The value formatted for an OBIS CSV cell.
    """
    if value is None:
        return ""

    if isinstance(value, datetime):
        if value.utcoffset() is not None:
            return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        return value.isoformat(timespec="seconds")

    if isinstance(value, date):
        return value.isoformat()

    return str(value)
