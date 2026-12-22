# OBIS export mapping contract

This document expands the four-tab OBIS mapping workbook into the agreed
contract for the planned Darwin Core Archive. It records source fields,
transformations, workbook corrections, missing-value handling, and decisions
that remain deferred. The implementation builds the three table row
collections from an already-filtered annotation queryset, validates their
required values and links, and serializes valid tables as a Darwin Core Archive.

The export will be a separate feature. It will not change the ordinary search
response or existing JSON export. The first archive iteration will contain
`event.csv`, `occurrence.csv`, `extendedmeasurementorfact.csv`, and
`meta.xml`, plus `validation-report.json`. EML dataset metadata will be added in
a later step.

The workbook's recommendation ranks are retained below as guidance. They do
not override the agreed transformations and corrections in this document.

## Identifier hierarchy

| Record | Identifier | Parent |
| --- | --- | --- |
| Image-set Event | Image-set UUID | None |
| Image Event | `{image-set-uuid}:{image-uuid}` | Image-set UUID |
| Occurrence | `{image-eventID}:{annotation-uuid}` | Image Event |

Use canonical UUID text and a colon separator. The parent Event represents the
image set; each child Event represents an image. Occurrence and eMoF rows point
to the child image Event. These identifiers are stable for the lifetime of the
corresponding database records.

## Event core

The workbook contains one image-set row followed by image rows. Preserve that
hierarchy with one parent Event and one child Event per image. Keep the parent
row's date, location, depth, and uncertainty at image-set level; put
image-specific values on each child. Repeat `institutionCode` and `datasetName`
on parent and child rows so each event row remains interpretable on its own.

| Darwin Core term | Workbook rank | Source and mapping | Rule or qualification |
| --- | --- | --- | --- |
| `eventID` | Mandatory | `image-set-uuid`; image UUID | Parent: image-set UUID. Child: `{image-set-uuid}:{image-uuid}`. |
| `type` | Mandatory if `parentEventID` exists | Event/image media type | Parent: `Event`. Child: `StillImage`, matching the workbook and the API's per-image records. Exporting a whole video resource as `MovingImage` is outside the current per-image mapping. |
| `parentEventID` | Mandatory if it exists | `image-set-uuid` | Blank on the parent; image-set UUID on each child. |
| `eventDate` | Mandatory | `image-set-start-datetime`; `image-datetime` | Parent: image-set start date/time. Child: image date/time. Serialize as ISO 8601. |
| `decimalLatitude` | Mandatory | `image-set-latitude`; `image-latitude` | Parent: image-set latitude. Child: image latitude. Never swap with longitude. |
| `decimalLongitude` | Mandatory | `image-set-longitude`; `image-longitude` | Parent: image-set longitude. Child: image longitude. Never swap with latitude. |
| `minimumDepthInMeters` | Mandatory | `image-altitude-meters` | Convert a below-sea-level camera Z-coordinate to positive-down depth; use the same value for minimum and maximum. |
| `maximumDepthInMeters` | Mandatory | `image-altitude-meters` | Same converted value as `minimumDepthInMeters`; this source is a camera-center Z-coordinate, not a sampled depth range. |
| `coordinateUncertaintyInMeters` | Highly recommended | `image-coordinate-uncertainty-meters` | Use the corresponding image-set or image value. Keep blank when unknown; zero is invalid. |
| `institutionCode` | Mandatory | Workbook constant `BODC` | `BODC` is approved as the institution code. |
| `datasetName` | Mandatory | `image-set-name` | Use the image-set name on both parent and child rows. |
| `footprintWKT` | Recommendable | Image-set min/max latitude and longitude | Put the image-set bounding box on the parent as WKT, using longitude as x and latitude as y. Do not emit a malformed polygon if bounds are incomplete or cross the antimeridian. |
| `dataGeneralizations` | Highly recommended | Workbook proposes `image-quality` | Do not map image quality here: it does not describe data intentionally made less specific. Leave blank unless a real generalization is recorded. |
| `eventRemarks` | Highly recommended | Image-set project, acquisition, quality, scale reference; workbook also lists annotation-set context | Include available image-set values as labeled text. Annotation-set context is annotation metadata and should go in dataset metadata or an occurrence reference, not be attached to an Event where multiple annotation sets may differ. |
| `samplingProtocol` | Highly recommended | Platform, sensor, acquisition settings, deployment, fauna attraction | Include available values as labeled text. Serialize acquisition settings as JSON within its labeled value. |
| `locationID` | Highly recommended | Workbook example: Greater Haig Fras Marine Conservation Zone | The example is not a global constant. Leave blank unless a reliable location identifier is available. |
| `locality` | Highly recommended | Workbook example: Northeast Atlantic | The example is not a global constant. Leave blank unless a reliable locality value is available. |

The model defines altitude as the camera-center Z-coordinate, positive above sea
level and negative below it. Negate a negative value to produce positive-down
depth. Do not export positive altitude as water depth. If a required depth is
unavailable, report the affected event rather than inventing a value. Missing
optional values remain blank.

For `eventRemarks` and `samplingProtocol`, serialize only known values as
labeled components separated by semicolons. Do not create labels with empty
values. The source fields include:

- Event remarks: project, acquisition type, image quality, and scale reference.
- Sampling protocol: platform and sensor name/URI, acquisition settings,
  deployment method, and fauna attraction.
- Annotation-set context: retained for the dataset/annotation metadata stage,
  rather than copied onto each image Event.

## Occurrence extension

There is one Occurrence row per annotation. Names and identifiers describe the
assigned taxon; reviewer and model fields describe how that identification was
made or verified.

| Darwin Core term | Workbook rank | Source and mapping | Rule or qualification |
| --- | --- | --- | --- |
| `eventID` | Mandatory | Image UUID | Child image Event identifier. |
| `occurrenceID` | Mandatory | Event ID and annotation UUID | `{eventID}:{annotation-uuid}`. |
| `basisOfRecord` | Mandatory | `annotation-human-or-machine` | `human` → `HumanObservation`; `algorithm` and `combination` → `MachineObservation`. A reviewer is represented separately as verification. |
| `occurrenceStatus` | Mandatory | Workbook value “Presence” | Emit the Darwin Core value `present`. |
| `scientificName` | Mandatory | `label-lowest-taxonomic-name` | Use the taxonomic name, not the AphiaID and not the operational label name. Keep the qualifier separate. Missing name is an error. |
| `scientificNameID` | Mandatory in workbook | `label-lowest-AphiaID` | Format as a WoRMS LSID (`urn:lsid:marinespecies.org:taxname:{AphiaID}`). Missing AphiaID is allowed with a warning, as agreed. |
| `identificationQualifier` | Not explicitly listed | `label-identification-qualifier` | Preserve separately; do not append it to `scientificName`. |
| `identifiedBy` | Highly recommended | Human reviewer; otherwise annotation creator | Image-set and annotation-set creators are not assumed to be taxon identifiers. Dataset creators belong in EML metadata unless they also identified the taxon. |
| `identifiedByID` | Additional useful term | Reviewer/creator URI | Include the corresponding URI when available. |
| `identificationVerificationStatus` | Highly recommended | Reviewer and annotation origin | Reviewer present → `ValidatedByHuman`; unreviewed algorithm/combination → `PredictedByMachine`; human without reviewer → blank. Numeric confidence is not a verification status. |
| `identificationReferences` | Recommendable | Detection/classification model ID, name, version, handle; label-set catalogue | Include available model provenance and catalogue URI as references. Multiple references use `|`. |
| `catalogNumber` | Highly recommended | Workbook proposes label-set catalogue | Do not use the label-set catalogue as a catalog number. Leave blank unless an actual occurrence record/catalog number exists. |
| `occurrenceRemarks` | Recommendable | `annotation-additional-info` | Copy when present. |
| `associatedMedia` | Recommendable | Image handle | Link to the image when a usable handle exists. |
| `associatedReferences` | Additional term agreed in discussion | Annotation-set related materials | Use related-material URIs, not `associatedMedia`. Multiple references use `|`. |

The workbook's occurrence examples appear to swap `scientificName` and
`scientificNameID`; this contract corrects that. `scientificName` contains the
name, and `scientificNameID` contains its identifier. The workbook's sample
capitalization `Presence` is normalized to `present`.

## ExtendedMeasurementOrFact extension

Use numeric measurements, not source-field names or identifier strings, in
`measurementValue`. Image-level measurements have an empty `occurrenceID`;
annotation-level measurements link to both the image Event and the Occurrence.

| Darwin Core term | Workbook rank | Source and mapping | Rule or qualification |
| --- | --- | --- | --- |
| `eventID` | Highly recommended | Image UUID | Child image Event identifier. |
| `occurrenceID` | Mandatory if it exists | Annotation UUID | Blank for image area; annotation's Occurrence ID for annotation dimension. |
| `measurementType` | Highly recommended | Image area or annotation dimension | Use `image area` and `annotation dimension`. The workbook's “annotation size” is refined because the model stores a length/diameter in pixels, not area. |
| `measurementTypeID` | Mandatory if it exists | Workbook candidate vocabulary identifiers | Leave blank until a term that describes the measurement type is verified. P06 identifiers below describe units and must not go here. The workbook lists P01 `LGPIXEL1` as an annotation-size candidate; verify its definition before adopting it. No image-area type identifier is established in the workbook. |
| `measurementValue` | Highly recommended | `image-area-square-meter`; `annotation-measurement` | Use the actual numeric `image.area_square_meters` or `annotation.dimension_pixels` value. Omit the row when the value is missing. |
| `measurementUnit` | Mandatory if a value exists | Measurement type | Image area: `Square metres`. Annotation dimension: `Pixels`. |
| `measurementUnitID` | Mandatory if a unit exists | NERC P06 | Image area: `http://vocab.nerc.ac.uk/collection/P06/current/UMSQ/`. Pixels: `http://vocab.nerc.ac.uk/collection/P06/current/PIXY/`. |

Measurement values must be finite and non-negative. The P06 identifiers in the
workbook are unit identifiers, so they belong in `measurementUnitID`, not
`measurementTypeID`.

### Confidence scores

The Occurrence tab maps detection and classification confidence to
`identificationVerificationStatus`. That is not semantically appropriate:
confidence is numeric, while verification status is categorical. The initial
export will derive status from reviewer/origin information as described above
and will not export confidence scores as eMoF rows until their measurement
types, units, and any vocabulary identifiers have been agreed.

## Workbook mappings not emitted as direct fields

| Workbook proposal | Contract treatment |
| --- | --- |
| `image-quality` → `dataGeneralizations` | Not equivalent; leave `dataGeneralizations` blank unless the data was actually generalized. |
| `label-set-catalogue` → `catalogNumber` | Not equivalent; use the catalogue URI in `identificationReferences`. |
| Annotation-set related materials → `associatedMedia` | Use `associatedReferences`; `associatedMedia` identifies the image. |
| Image-set creators and annotation-set creators → `identifiedBy` | Do not imply they identified the taxon. Put dataset creators in EML; use annotation reviewer/creator for taxon identification provenance. |
| Confidence scores → `identificationVerificationStatus` | Keep numeric confidence separate from categorical verification status; eMoF mapping is deferred. |
| Image-set example locality/location values | Do not hard-code; populate only from reliable record-specific metadata. |
| `P06/UMSQ` and `P06/PIXY` → `measurementTypeID` | These identify measurement units; write them to `measurementUnitID`. |

## Missing values and validation

- Missing `scientificNameID` is allowed and reported as a warning.
- Missing required `scientificName` prevents archive generation and is reported
  with the affected record and field.
- Event date, latitude, and longitude may be inherited through `parentEventID`.
  Every Event referenced by an Occurrence must provide these values itself or
  through an ancestor. Depth remains strongly recommended rather than required.
- Missing optional values remain blank; unknown values are never represented as
  zero. Zero coordinate uncertainty is invalid.
- Unsupported annotation-origin values, invalid coordinates, malformed dates,
  and non-finite or negative measurements are errors.
- Event/Occurrence/eMoF identifiers must be unique as appropriate, and every
  extension reference must resolve to an Event or Occurrence.
- eMoF measurement values must be numeric, and each approved measurement type
  must use its matching unit label and P06 unit identifier.

The Python archive service validates these conditions before producing a ZIP.
Blocking findings raise a structured validation error rather than emitting a
partial archive. A successful archive contains the full validation report,
including record counts and warnings such as missing AphiaIDs. The DwC-A
metadata declares Event as the core, Occurrence as an Event extension, and the
OBIS ExtendedMeasurementOrFact extension linked to Events and Occurrences.
The report summary contains row and issue counts; each finding includes its
table, record identifier when available, field, stable code, and message.
When source transformation fails before all rows have been built, the row
counts are `null` because the full table counts are not available.

The public endpoint is `GET /api/annotations/search/export/obis/`. It shares
the normal search validation and filtered queryset, and returns a ZIP download
when validation succeeds. On blocking validation errors it returns
`422 Unprocessable Entity` with an RFC 9457 problem response containing the full
`validation_report`; no partial archive is sent.

Independent validation is available at
`POST /api/annotations/search/export/obis/validate/`. It accepts a multipart
`file` containing the complete ZIP and forwards the raw archive to the isolated
Docker `obis-validator` service. That service runs the official R `obistools`
package's identifier, extension-link, required-field, and date checks. It is a
separate operation rather than part of export so validator downtime or slow
external-quality checks cannot prevent archive generation.

See the [OBIS validator service documentation](OBIS_VALIDATOR.md) for its
internal endpoints, safety limits, container workflow, and Helm configuration.

## References and next steps

- [OBIS data mapping](https://manual.obis.org/data_map.html)
- [OBIS multimedia data](https://manual.obis.org/other_data_types.html#multimedia-data-acoustic-imaging)
- [Darwin Core terms](https://dwc.tdwg.org/terms/)

Dataset-level EML and external OBIS or GBIF validation remain follow-up work.
The R `obistools` package runs only in the independent validator container; it
is not a dependency of the main API process. Checks requiring live taxonomy,
land masks, or bathymetry remain follow-up quality-control steps.
