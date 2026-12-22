"""Validation and Darwin Core Archive serialization for OBIS exports."""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Final, Literal, TypedDict
from xml.etree import ElementTree

from api.services.obis_export import ObisTables

TableName = Literal["event", "occurrence", "extendedmeasurementorfact"]
TableRow = Mapping[str, object]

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

    valid: bool
    summary: ValidationSummary
    errors: list[ValidationIssue]
    warnings: list[ValidationIssue]


class ObisArchiveValidationError(ValueError):
    """Raised when validation prevents an archive from being generated."""

    def __init__(self, report: ValidationReport) -> None:
        self.report = report
        super().__init__("The OBIS archive contains blocking validation errors.")


class _IssueCollector:
    """Collect structured validation findings."""

    def __init__(self) -> None:
        self.items: list[ValidationIssue] = []

    def add(
        self,
        table: TableName,
        record_id: str | None,
        field: str,
        finding: tuple[str, str],
    ) -> None:
        """Append one validation finding."""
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
    """Validate required values and links across the three OBIS tables."""
    errors = _IssueCollector()
    warnings = _IssueCollector()
    table_rows: dict[TableName, Sequence[TableRow]] = {table: tables.get(table, []) for table in _TABLE_FIELDS}

    _validate_required_values(tables, table_rows, errors)
    event_ids = _validate_event_rows(table_rows["event"], errors)
    _validate_event_parent_links(table_rows["event"], event_ids, errors)
    occurrence_ids = _validate_occurrence_rows(table_rows["occurrence"], errors, warnings)
    _validate_occurrence_event_links(table_rows["occurrence"], event_ids, errors)
    _validate_measurement_rows(table_rows["extendedmeasurementorfact"], errors)
    _validate_measurement_links(
        table_rows["extendedmeasurementorfact"],
        event_ids,
        occurrence_ids,
        errors,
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
        "valid": error_count == 0,
        "summary": summary,
        "errors": errors.items,
        "warnings": warnings.items,
    }


def _validate_required_values(
    tables: ObisTables,
    table_rows: Mapping[TableName, Sequence[TableRow]],
    errors: _IssueCollector,
) -> None:
    """Check that every table and required field is present."""
    for table, rows in table_rows.items():
        if table not in tables:
            errors.add(
                table,
                None,
                "$table",
                ("required_table_missing", f"The '{table}' table is required for this archive."),
            )
        if table in {"event", "occurrence"} and not rows:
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
    """Validate Event values and return the unique Event lookup."""
    event_ids: dict[str, TableRow] = {}
    for row in rows:
        record_id = _record_id("event", row)
        event_id = _text_value(row.get("eventID"))
        if event_id in event_ids:
            errors.add(
                "event",
                record_id,
                "eventID",
                ("duplicate_identifier", f"eventID '{event_id}' is not unique."),
            )
        elif event_id:
            event_ids[event_id] = row
        _validate_event(row, record_id, errors)
    return event_ids


def _validate_event_parent_links(
    rows: Sequence[TableRow],
    event_ids: Mapping[str, TableRow],
    errors: _IssueCollector,
) -> None:
    """Check that each parentEventID resolves and is not self-referential."""
    for row in rows:
        parent_id = _text_value(row.get("parentEventID"))
        if not parent_id:
            continue
        record_id = _record_id("event", row)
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


def _validate_occurrence_rows(
    rows: Sequence[TableRow],
    errors: _IssueCollector,
    warnings: _IssueCollector,
) -> dict[str, TableRow]:
    """Validate Occurrence values and return the unique Occurrence lookup."""
    occurrence_ids: dict[str, TableRow] = {}
    for row in rows:
        record_id = _record_id("occurrence", row)
        occurrence_id = _text_value(row.get("occurrenceID"))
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
        _validate_occurrence(row, record_id, errors)
    return occurrence_ids


def _validate_occurrence_event_links(
    rows: Sequence[TableRow],
    event_ids: Mapping[str, TableRow],
    errors: _IssueCollector,
) -> None:
    """Ensure every Occurrence references an image-level Event."""
    for row in rows:
        event_id = _text_value(row.get("eventID"))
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
    """Resolve an Event value through its parent hierarchy without looping."""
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
    """Validate the numeric value and unit mapping of every eMoF row."""
    for row in rows:
        _validate_measurement(row, _record_id("extendedmeasurementorfact", row), errors)


def _validate_measurement_links(
    rows: Sequence[TableRow],
    event_ids: Mapping[str, TableRow],
    occurrence_ids: Mapping[str, TableRow],
    errors: _IssueCollector,
) -> None:
    """Ensure eMoF references resolve and occurrence measurements share an Event."""
    for row in rows:
        record_id = _record_id("extendedmeasurementorfact", row)
        event_id = _text_value(row.get("eventID"))
        occurrence_id = _text_value(row.get("occurrenceID"))
        if event_id and event_id not in event_ids:
            errors.add(
                "extendedmeasurementorfact",
                record_id,
                "eventID",
                ("unresolved_event_reference", f"eventID '{event_id}' does not identify an Event."),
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


def build_obis_archive(tables: ObisTables) -> tuple[bytes, ValidationReport]:
    """Validate tables and return a DwC-A ZIP with its validation report."""
    report = validate_obis_tables(tables)
    if not report["valid"]:
        raise ObisArchiveValidationError(report)

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as output:
        for table, filename in _TABLE_FILENAMES.items():
            output.writestr(filename, _csv_content(table_rows=tables[table], fields=_TABLE_FIELDS[table]))
        output.writestr("meta.xml", _meta_xml())
        output.writestr(
            "validation-report.json",
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
        )
    return archive.getvalue(), report


def _validate_event(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate Event coordinates, dates, depth, and uncertainty."""
    _validate_event_date(row, record_id, errors)
    _validate_event_coordinates(row, record_id, errors)
    _validate_event_depth(row, record_id, errors)
    _validate_event_uncertainty(row, record_id, errors)


def _validate_event_date(
    row: TableRow,
    record_id: str | None,
    errors: _IssueCollector,
) -> None:
    """Validate an Event date as an ISO date or date/time."""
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
    """Validate latitude and longitude ranges."""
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
    """Validate non-negative depth values and their range."""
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
    """Return a valid depth value or add a validation error."""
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
    """Validate optional coordinate uncertainty when present."""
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
    """Validate Darwin Core controlled fields on an Occurrence row."""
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
    """Validate numeric eMoF values and the agreed type/unit pairings."""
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
    """Serialize a table with a stable header and RFC 4180-compatible quoting."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(fields)
    for row in table_rows:
        writer.writerow([_csv_value(row.get(field)) for field in fields])
    return buffer.getvalue()


def _meta_xml() -> str:
    """Describe the Event core and its Occurrence and OBIS eMoF extensions."""
    xsi = "http://www.w3.org/2001/XMLSchema-instance"
    ElementTree.register_namespace("", _DWCTEXT)
    ElementTree.register_namespace("xsi", xsi)
    root = ElementTree.Element(
        f"{{{_DWCTEXT}}}archive",
        {f"{{{xsi}}}schemaLocation": (f"{_DWCTEXT} http://rs.tdwg.org/dwc/text/tdwg_dwc_text.xsd")},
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
    """Add a core/extension table declaration and its CSV settings."""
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
    """Map table columns to their Darwin Core or OBIS terms."""
    for index, field in enumerate(fields[start:], start=start):
        term = terms.get(field)
        if term is not None:
            ElementTree.SubElement(
                table,
                f"{{{_DWCTEXT}}}field",
                {"index": str(index), "term": term},
            )


def _record_id(table: TableName, row: TableRow) -> str | None:
    """Return the most useful source identifier for a validation issue."""
    if table == "event":
        field = "eventID"
    elif table == "occurrence":
        field = "occurrenceID"
    else:
        field = "occurrenceID" if _has_value(row.get("occurrenceID")) else "eventID"
    return _text_value(row.get(field))


def _has_value(value: object) -> bool:
    """Return whether a value is present and not an empty string."""
    return value is not None and not (isinstance(value, str) and not value.strip())


def _text_value(value: object) -> str | None:
    """Return a stripped non-empty string value."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _numeric_value(value: object) -> float | None:
    """Convert supported numeric values while rejecting booleans and non-finite data."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _is_iso_date(value: object) -> bool:
    """Check that the value is a date/datetime or parseable ISO 8601 text."""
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
    """Convert values to CSV text using OBIS-compatible date formats."""
    if value is None:
        return ""

    if isinstance(value, datetime):
        if value.utcoffset() is not None:
            return (
                value.astimezone(timezone.utc)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )
        return value.isoformat(timespec="seconds")

    if isinstance(value, date):
        return value.isoformat()

    return str(value)
