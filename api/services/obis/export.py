"""Pure transformations for the OBIS Darwin Core export."""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Final, NotRequired, TypedDict
from urllib.parse import urlsplit
from uuid import UUID

from django.db.models import QuerySet

from api.models.annotation import Annotation
from api.models.image import Image
from api.models.image_set import ImageSet

INSTITUTION_CODE: Final = "BODC"
OCCURRENCE_STATUS: Final = "present"
WORMS_LSID_PREFIX: Final = "urn:lsid:marinespecies.org:taxname:"

SQUARE_METRES_UNIT_ID: Final = "http://vocab.nerc.ac.uk/collection/P06/current/UMSQ/"
PIXELS_UNIT_ID: Final = "http://vocab.nerc.ac.uk/collection/P06/current/PIXY/"


class MeasurementRow(TypedDict):
    """One ExtendedMeasurementOrFact row."""

    eventID: str
    occurrenceID: str | None
    measurementType: str
    measurementTypeID: str | None
    measurementValue: float
    measurementUnit: str
    measurementUnitID: str


class EventRow(TypedDict):
    """One parent or child Event row."""

    eventID: str
    type: str
    parentEventID: str | None
    eventDate: datetime | None
    decimalLongitude: float | None
    decimalLatitude: float | None
    minimumDepthInMeters: float | None
    maximumDepthInMeters: float | None
    coordinateUncertaintyInMeters: float | None
    institutionCode: str
    datasetName: str
    footprintWKT: str | None
    dataGeneralizations: str | None
    eventRemarks: str | None
    samplingProtocol: str | None
    locationID: str | None
    locality: str | None


class OccurrenceRow(TypedDict):
    """One Occurrence row."""

    eventID: str
    occurrenceID: str
    basisOfRecord: str
    occurrenceStatus: str
    scientificName: str | None
    scientificNameID: str | None
    identificationQualifier: str | None
    identifiedBy: str | None
    identifiedByID: str | None
    identificationVerificationStatus: str | None
    identificationReferences: str | None
    catalogNumber: str | None
    occurrenceRemarks: str | None
    associatedMedia: str | None
    associatedReferences: str | None


class ObisTables(TypedDict):
    """The three row collections used to construct the OBIS archive."""

    event: list[EventRow]
    occurrence: list[OccurrenceRow]
    extendedmeasurementorfact: list[MeasurementRow]
    omitted_annotation_ids: NotRequired[list[str]]


class ObisTableBuildError(ValueError):
    """Raised when source-record values cannot be transformed into OBIS rows."""

    def __init__(self, record_id: str, field: str, message: str) -> None:
        """Initialize an error for a source record and field.

        Args:
            record_id: The identifier of the source record that failed.
            field: The source field associated with the failure.
            message: A human-readable description of the failure.
        """
        self.record_id = record_id
        self.field = field
        super().__init__(message)


def image_set_event_id(image_set_uuid: UUID | str) -> str:
    """Return the parent Event identifier for an image set.

    Args:
        image_set_uuid: The UUID of the image set.

    Returns:
        A stable parent Event identifier for the image set.
    """
    return str(image_set_uuid)


def image_event_id(image_set_uuid: UUID | str, image_uuid: UUID | str) -> str:
    """Return a stable child Event identifier for an image.

    Args:
        image_set_uuid: The UUID of the parent image set.
        image_uuid: The UUID of the image.

    Returns:
        A stable child Event identifier for the image.
    """
    return f"{image_set_uuid}:{image_uuid}"


def occurrence_id(event_id: str, annotation_uuid: UUID | str) -> str:
    """Return the stable Occurrence identifier for an annotation.

    Args:
        event_id: The stable Event identifier for the image.
        annotation_uuid: The UUID of the annotation.

    Returns:
        A stable Occurrence identifier for the annotation.

    Raises:
        ValueError: The Event identifier is empty.
    """
    if not event_id:
        raise ValueError("event_id must not be empty.")
    return f"{event_id}:{annotation_uuid}"


def basis_of_record(human_or_machine: str) -> str:
    """Map the annotation origin to a Darwin Core BasisOfRecord value.

    Args:
        human_or_machine: The annotation origin, e.g. "human", "algorithm", or "combination".

    Returns:
        A Darwin Core BasisOfRecord value, e.g. "HumanObservation" or "MachineObservation".

    Raises:
        ValueError: The annotation origin is not supported.
    """
    values = {
        "human": "HumanObservation",
        "algorithm": "MachineObservation",
        "combination": "MachineObservation",
    }
    value = human_or_machine.strip().lower()
    if value not in values:
        raise ValueError(f"Unsupported human_or_machine value: {human_or_machine!r}.")
    return values[value]


def identification_verification_status(
    human_or_machine: str,
    has_human_reviewer: bool,
) -> str | None:
    """Return the verification status when the source provides enough evidence.

    Args:
        human_or_machine: The annotation origin, e.g. "human", "algorithm", or "combination".
        has_human_reviewer: True when a human reviewer has verified the annotation.

    Returns:
        A Darwin Core identificationVerificationStatus value, e.g. "ValidatedByHuman" or
        "PredictedByMachine", or None when the status is unknown.

    Raises:
        ValueError: The annotation origin is not supported.
    """
    basis_of_record(human_or_machine)
    if has_human_reviewer:
        return "ValidatedByHuman"
    if human_or_machine.strip().lower() in {"algorithm", "combination"}:
        return "PredictedByMachine"
    return None


def scientific_name_id(aphia_id: int | None) -> str | None:
    """Convert an AphiaID to its WoRMS LSID, or return None when it is absent.

    Args:
        aphia_id: The AphiaID of the taxon, or None when it is unknown.

    Returns:
        The WoRMS LSID for the taxon, or None when the AphiaID is absent or invalid.

    Raises:
        ValueError: The AphiaID is not a positive integer.
    """
    if aphia_id is None:
        return None
    if aphia_id <= 0:
        raise ValueError("aphia_id must be a positive integer.")
    return f"{WORMS_LSID_PREFIX}{aphia_id}"


def depth_from_altitude(altitude_meters: float | None) -> float | None:
    """Convert a below-sea-level camera Z-coordinate to positive-down depth.

    Args:
        altitude_meters: The camera altitude in meters, or None when it is unknown.

    Returns:
        The depth in meters below sea level, or None when the altitude is above sea level or unknown.

    Raises:
        ValueError: The altitude is not finite.
    """
    if altitude_meters is None:
        return None
    if not math.isfinite(altitude_meters):
        raise ValueError("altitude_meters must be finite.")
    if altitude_meters > 0:
        return None
    return -altitude_meters


def image_area_measurement(event_id: str, area_square_meters: float | None) -> MeasurementRow | None:
    """Build an image-area eMoF row when an area value is available.

    Args:
        event_id: The stable Event identifier for the image.
        area_square_meters: The image area in square meters, or None when it is unknown.

    Returns:
        A MeasurementRow dictionary containing the image area, or None when the area is absent.

    Raises:
        ValueError: The area is negative or non-finite.
    """
    if area_square_meters is None:
        return None
    value = _measurement_value(area_square_meters)
    return {
        "eventID": event_id,
        "occurrenceID": None,
        "measurementType": "image area",
        "measurementTypeID": None,
        "measurementValue": value,
        "measurementUnit": "Square metres",
        "measurementUnitID": SQUARE_METRES_UNIT_ID,
    }


def annotation_dimension_measurement(
    event_id: str,
    occurrence_id_value: str,
    dimension_pixels: float | None,
) -> MeasurementRow | None:
    """Build an annotation-dimension eMoF row when a dimension is available.

    Args:
        event_id: The stable Event identifier for the image.
        occurrence_id_value: The stable Occurrence identifier for the annotation.
        dimension_pixels: The annotation dimension in pixels, or None when it is unknown.

    Returns:
        A MeasurementRow dictionary containing the annotation dimension, or None when the dimension is absent.

    Raises:
        ValueError: The dimension is negative or non-finite.
    """
    if dimension_pixels is None:
        return None
    value = _measurement_value(dimension_pixels)
    return {
        "eventID": event_id,
        "occurrenceID": occurrence_id_value,
        "measurementType": "annotation dimension",
        "measurementTypeID": None,
        "measurementValue": value,
        "measurementUnit": "Pixels",
        "measurementUnitID": PIXELS_UNIT_ID,
    }


def build_obis_tables(annotations: QuerySet) -> ObisTables:
    """Build the Event, Occurrence, and eMoF rows from filtered annotations.

    Args:
        annotations: A QuerySet of Annotation instances to export.

    Returns:
        An ObisTables dictionary containing the three row collections.

    Raises:
        ObisTableBuildError: One or more annotations or images are missing required metadata.
    """
    rows = (
        annotations.select_related(
            "annotation_set",
            "creator",
            "human_reviewer",
            "detection_model",
            "classification_model",
            "image",
            "image__image_set",
            "image__image_set__project",
            "image__image_set__context",
            "image__image_set__platform",
            "image__image_set__sensor",
            "label",
            "label__label_set",
        )
        .prefetch_related("annotation_set__related_materials")
        .order_by("image__image_set_id", "image_id", "id")
    )

    events: dict[str, EventRow] = {}
    occurrences: list[OccurrenceRow] = []
    measurements: list[MeasurementRow] = []
    measured_image_ids: set[str] = set()
    omitted_annotation_ids: list[str] = []

    for annotation in rows:
        _append_annotation_rows(
            annotation,
            events,
            occurrences,
            measurements,
            measured_image_ids,
            omitted_annotation_ids,
        )

    return {
        "event": list(events.values()),
        "occurrence": occurrences,
        "extendedmeasurementorfact": measurements,
        "omitted_annotation_ids": omitted_annotation_ids,
    }


def _append_annotation_rows(  # noqa: PLR0913, PLR0917
    annotation: Annotation,
    events: dict[str, EventRow],
    occurrences: list[OccurrenceRow],
    measurements: list[MeasurementRow],
    measured_image_ids: set[str],
    omitted_annotation_ids: list[str],
) -> None:
    """Map one annotation and its image into the accumulated archive tables.

    Args:
        annotation: The Annotation instance to serialize.
        events: A dictionary of Event rows keyed by eventID.
        occurrences: A list of Occurrence rows to append to.
        measurements: A list of eMoF rows to append to.
        measured_image_ids: A set of image IDs that have already been measured.
        omitted_annotation_ids: Annotation UUIDs omitted for missing AphiaIDs.

    Raises:
        ObisTableBuildError: The annotation or its image is missing required metadata.
    """
    image = annotation.image
    if image is None:
        raise ObisTableBuildError(
            str(annotation.pk),
            "image",
            f"Annotation {annotation.pk} has no image and cannot be exported to OBIS.",
        )

    try:
        image_set = image.image_set
        parent_id = image_set_event_id(image_set.pk)
        child_id = image_event_id(image_set.pk, image.pk)

        if parent_id not in events:
            events[parent_id] = _image_set_event_row(image_set, parent_id)
        if child_id not in events:
            events[child_id] = _image_event_row(image, child_id, parent_id)

        if str(image.pk) not in measured_image_ids:
            area_row = image_area_measurement(child_id, image.area_square_meters)
            if area_row is not None:
                measurements.append(area_row)
            measured_image_ids.add(str(image.pk))

        if annotation.label.lowest_aphia_id is None:
            omitted_annotation_ids.append(str(annotation.pk))
            return

        annotation_id = occurrence_id(child_id, annotation.pk)
        occurrences.append(_occurrence_row(annotation, child_id, annotation_id))

        dimension_row = annotation_dimension_measurement(
            child_id,
            annotation_id,
            annotation.dimension_pixels,
        )
        if dimension_row is not None:
            measurements.append(dimension_row)
    except ValueError as exc:
        raise ObisTableBuildError(str(annotation.pk), "record", str(exc)) from exc


def _image_set_event_row(image_set: ImageSet, event_id: str) -> EventRow:
    """Build a parent Event row from image-set metadata.

    Args:
        image_set: The ImageSet instance to serialize.
        event_id: The stable Event identifier for the image set.

    Returns:
        An EventRow dictionary containing the serialized image-set metadata.
    """
    depth = depth_from_altitude(image_set.altitude_meters)
    return {
        "eventID": event_id,
        "type": "Event",
        "parentEventID": None,
        "eventDate": image_set.date_time,
        "decimalLongitude": image_set.longitude,
        "decimalLatitude": image_set.latitude,
        "minimumDepthInMeters": depth,
        "maximumDepthInMeters": depth,
        "coordinateUncertaintyInMeters": image_set.coordinate_uncertainty_meters,
        "institutionCode": INSTITUTION_CODE,
        "datasetName": image_set.name,
        "footprintWKT": _image_set_footprint(image_set),
        "dataGeneralizations": None,
        "eventRemarks": _event_remarks(image_set),
        "samplingProtocol": _sampling_protocol(image_set),
        "locationID": None,
        "locality": None,
    }


def _image_event_row(image: Image, event_id: str, parent_event_id: str) -> EventRow:
    """Build a child Event row from image-specific metadata.

    Args:
        image: The Image instance to serialize.
        event_id: The stable Event identifier for the image.
        parent_event_id: The stable Event identifier for the parent image set.

    Returns:
        An EventRow dictionary containing the serialized image metadata.
    """
    depth = depth_from_altitude(image.altitude_meters)
    return {
        "eventID": event_id,
        "type": "StillImage",
        "parentEventID": parent_event_id,
        "eventDate": image.date_time,
        "decimalLongitude": image.longitude,
        "decimalLatitude": image.latitude,
        "minimumDepthInMeters": depth,
        "maximumDepthInMeters": depth,
        "coordinateUncertaintyInMeters": image.coordinate_uncertainty_meters,
        "institutionCode": INSTITUTION_CODE,
        "datasetName": image.image_set.name,
        "footprintWKT": None,
        "dataGeneralizations": None,
        "eventRemarks": None,
        "samplingProtocol": None,
        "locationID": None,
        "locality": None,
    }


def _occurrence_row(annotation: Annotation, event_id: str, record_id: str) -> OccurrenceRow:
    """Build an Occurrence row from annotation, label, and provenance metadata.

    Args:
        annotation: The Annotation instance to serialize.
        event_id: The stable Event identifier for the image.
        record_id: The stable Occurrence identifier for the annotation.

    Returns:
        An OccurrenceRow dictionary containing the serialized annotation metadata.
    """
    identifier = annotation.human_reviewer or annotation.creator
    return {
        "eventID": event_id,
        "occurrenceID": record_id,
        "basisOfRecord": basis_of_record(annotation.human_or_machine),
        "occurrenceStatus": OCCURRENCE_STATUS,
        "scientificName": annotation.label.lowest_taxonomic_name,
        "scientificNameID": scientific_name_id(annotation.label.lowest_aphia_id),
        "identificationQualifier": annotation.label.identification_qualifier,
        "identifiedBy": identifier.name if identifier else None,
        "identifiedByID": (identifier.uri or None) if identifier else None,
        "identificationVerificationStatus": identification_verification_status(
            annotation.human_or_machine,
            annotation.human_reviewer_id is not None,
        ),
        "identificationReferences": _identification_references(annotation),
        "catalogNumber": None,
        "occurrenceRemarks": annotation.additional_info,
        "associatedMedia": annotation.image.handle or None,
        "associatedReferences": _related_material_references(annotation),
    }


def _event_remarks(image_set: ImageSet) -> str | None:
    """Format available set-level project and annotation context as event remarks.

    Args:
        image_set: The ImageSet instance whose project and context are to be serialized.

    Returns:
        A string containing the project and context metadata separated by '; ', or None when there are no valid values.
    """
    project = image_set.project
    context = image_set.context
    return _join_labeled_values(
        [
            ("project", _named_uri(project)),
            ("context", _named_uri(context)),
            ("acquisition", image_set.acquisition),
            ("quality", image_set.quality),
            ("scale reference", image_set.scale_reference),
        ]
    )


def _sampling_protocol(image_set: ImageSet) -> str | None:
    """Format the available image-set acquisition and deployment metadata.

    Args:
        image_set: The ImageSet instance whose sampling protocol is to be serialized.

    Returns:
        A string containing the sampling protocol metadata separated by '; ', or None when there are no valid values.
    """
    settings = image_set.acquisition_settings
    settings_value = json.dumps(settings, sort_keys=True) if settings is not None else None
    platform = _named_uri(image_set.platform)
    sensor = _named_uri(image_set.sensor)
    return _join_labeled_values(
        [
            ("platform", platform),
            ("sensor", sensor),
            ("acquisition settings", settings_value),
            ("deployment", image_set.deployment),
            ("fauna attraction", image_set.fauna_attraction),
        ]
    )


def _image_set_footprint(image_set: ImageSet) -> str | None:
    """Create a WKT bounding rectangle when all four bounds are finite and ordered.

    Args:
        image_set: The ImageSet instance whose bounding rectangle is to be serialized.

    Returns:
        A WKT POLYGON string for the bounding rectangle, or None when bounds are missing, non-finite, or inverted.
    """
    min_longitude = image_set.min_longitude_degrees
    min_latitude = image_set.min_latitude_degrees
    max_longitude = image_set.max_longitude_degrees
    max_latitude = image_set.max_latitude_degrees
    if min_longitude is None or min_latitude is None or max_longitude is None or max_latitude is None:
        return None
    if not all(math.isfinite(value) for value in (min_longitude, min_latitude, max_longitude, max_latitude)):
        return None
    if min_longitude >= max_longitude or min_latitude >= max_latitude:
        return None

    return (
        f"POLYGON (({min_longitude:g} {min_latitude:g}, "
        f"{max_longitude:g} {min_latitude:g}, "
        f"{max_longitude:g} {max_latitude:g}, "
        f"{min_longitude:g} {max_latitude:g}, "
        f"{min_longitude:g} {min_latitude:g}))"
    )


def _named_uri(value: object | None) -> str | None:
    """Format an optional named-URI model instance for a metadata value.

    Args:
        value: The named-URI model instance to format, or None.

    Returns:
        A string of named-URI components separated by '; ', or None if no valid components are available.
    """
    if value is None:
        return None
    name = getattr(value, "name", None)
    uri = getattr(value, "uri", None)
    return _join_labeled_values([("name", name), ("URI", uri)])


def _join_labeled_values(values: list[tuple[str, object | None]]) -> str | None:
    """Join non-empty metadata values as semicolon-separated labeled components.

    Args:
        values: A list of (label, value) pairs to join.

    Returns:
        A string containing the non-empty labeled values separated by '; ', or None when there are no valid values.
    """
    components = [f"{label}: {value}" for label, value in values if value is not None and value != ""]
    return "; ".join(components) or None


def _identification_references(annotation: Annotation) -> str | None:
    """Serialize label catalogue and registered model provenance references.

    Args:
        annotation: The Annotation instance whose identification references are to be serialized.

    Returns:
        A string containing the identification references separated by '|', or None if there are no valid references.
    """
    references = []
    catalogue = annotation.label.label_set.catalogue
    if catalogue:
        references.append(catalogue)

    for model in (annotation.detection_model, annotation.classification_model):
        if model is None:
            continue
        reference = _join_labeled_values(
            [
                ("model ID", model.model_id),
                ("name", model.name),
                ("version", model.version),
                ("handle", model.handle),
                ("score type", model.score_type),
            ]
        )
        if reference and reference not in references:
            references.append(reference)

    return "|".join(references) or None


def _related_material_references(annotation: Annotation) -> str | None:
    """Serialize only absolute annotation-set related-material URIs.

    Args:
        annotation: The Annotation instance whose related materials are to be serialized.

    Returns:
        A string containing valid absolute related-material URIs separated by '|',
        or None when no valid URI is available.
    """
    references = []
    for material in annotation.annotation_set.related_materials.all():
        uri = str(material.uri or "").strip()
        try:
            parsed_uri = urlsplit(uri)
            valid_uri = bool(parsed_uri.scheme and (parsed_uri.netloc or parsed_uri.path))
        except ValueError:
            valid_uri = False
        if valid_uri and uri not in references:
            references.append(uri)
    return "|".join(references) or None


def _measurement_value(value: float) -> float:
    """Validate a non-negative finite measurement and return it as a float.

    Args:
        value: The measurement value to validate.

    Returns:
        The validated measurement value as a float.

    Raises:
        ValueError: The measurement value is not finite or is negative.
    """
    if not math.isfinite(value):
        raise ValueError("Measurement values must be finite.")
    if value < 0:
        raise ValueError("Measurement values must not be negative.")
    return float(value)
