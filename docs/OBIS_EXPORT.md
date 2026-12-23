# OBIS export: structure, mappings, and assumptions

This guide describes the Darwin Core Archive (DwC-A) produced by the
Annotations API. It explains the structure, mappings, assumptions used in
the export, and what a warning or validation error means.

The first mapping reference is the project workbook
[`OBIS_Mapping_V2.xlsx`](OBIS_Mapping_V2.xlsx). It has four tabs:

- **Event**: proposed Event columns and example parent/image rows.
- **Occurrence**: proposed Occurrence columns and example annotation rows.
- **eMoF**: proposed ExtendedMeasurementOrFact columns for image area and
  annotation size.
- **DwC Term definitions&Recommenda**: definitions, OBIS recommendation
  ranks, and the proposed source-field mapping notes.

The workbook is a mapping proposal, not the generated archive. The export
contains CSV tables plus DwC-A and EML metadata. Where the workbook examples
conflict with Darwin Core meaning or the application data model, this guide
calls out the correction and the implemented rule.

## What the export represents

The export turns a filtered set of annotations (or an specific annotations-set)
into three related tables:

1. **Event** records where and when image collection happened. One Event
   represents the image set, and one child Event represents each image.
2. **Occurrence** records the taxon annotation made on an image. Each
   annotation creates one Occurrence.
3. **ExtendedMeasurementOrFact (eMoF)** records image-level or
   annotation-level measurements when a numeric value exists.

The structure follows the project mapping described by Jen:

- image-set-level information is represented by a parent Event.
- image-level information is represented by its child Events.
- annotations information is represented by Occurrences
- eMoF rows describe measurements that belong to an image or an annotation.

The API creates this structure from its database records. It does not copy the
spreadsheet template rows. Event and Occurrence IDs are built from database
UUIDs and must be kept intact to preserve the links between tables.

## Endpoints and dataset identity

The OBIS export is available from two endpoints. Both return a Darwin Core Archive ZIP, but they differ in which annotations they include and where dataset metadata comes from.

### Search export

Exports the annotations matching the supplied search filters. Results can include annotations from one or more AnnotationSets.

```text
GET /api/annotations/search/export/obis/
```

Because a search result may combine records from different sets, it has no single source dataset identity or licence. Its metadata describes the generated search export.

### AnnotationSet export

Exports all annotations belonging to the specified AnnotationSet and uses that set's available metadata to describe the dataset.

```text
GET /api/annotation_sets/{uuid}/export/obis/
```

The AnnotationSet UUID identifies the source set. It does not identify a permanent version of the exported archive.

Both exports are point-in-time snapshots. The API does not register a publication, mint a DOI or archive UUID, or guarantee that a later export will contain the same data.

The export applies two validation scopes:

- Archive checks validate table content, links, and generated XML. Blocking
  findings prevent archive creation and return a structured report.
- OBIS tool checks run in the internal service using selected
  [`iobis/obistools`](https://github.com/iobis/obistools) checks plus
  project-specific Event and eMoF checks. Their results and warnings are added
  to `validation-report.json`.

## Files in the ZIP

The export ZIP contains three data tables and three files that describe or report on the archive.

### Data tables

| File | What it contains |
| --- | --- |
| `event.csv` | The Event hierarchy: one parent row for each represented image set, followed by one child row for each image in that set. |
| `occurrence.csv` | One row per exported annotation. Each row points to the child Event for the image on which the annotation appears. |
| `extendedmeasurementorfact.csv` | Measurements with available numeric values: image area and annotation dimension. Image area links to an Event; annotation dimension links to both an Event and its Occurrence. |

### Archive metadata and report

| File | What it does |
| --- | --- |
| `meta.xml` | Describes how the tables fit together. It declares `event.csv` as the core table, identifies the row type of each table, names each CSV file, and maps columns to Darwin Core or OBIS terms. |
| `eml.xml` | Provides dataset-level metadata in EML 2.2 format, including the title, abstract, creator, publisher, licence when available, and taxonomic coverage when available. |
| `validation-report.json` | Records archive-check results and warnings, row counts, metadata warnings, and the outcome of OBIS tool checks. |

### CSV format and links

The CSV files are UTF-8, comma-separated, and include a header row. Values that contain commas or quotes are quoted and escaped using standard CSV rules. Optional values that are missing or unknown are left blank. The exporter does not substitute zero or use a default value. Dates use ISO 8601 text. Coordinates, depths, and measurements are written as numeric text.

The Event table is the archive's **core**. The first column in
`occurrence.csv` and `extendedmeasurementorfact.csv` is `eventID`, which links
each extension row to an Event. In `meta.xml`, that first extension column is
declared as `coreid`, which is directly related to the core Event table.
For annotation-dimension measurements, `occurrenceID`
provides an additional link to the matching Occurrence.

`meta.xml` and `eml.xml` describe different things and use different XML
formats. The DwC-A structure is documented in `meta.xml`. Dataset-level
descriptive metadata is recorded in `eml.xml`.

## DwC-A descriptor (`meta.xml`)

`meta.xml` is the Darwin Core Text descriptor for the archive. It is not a
table of observations and does not contain the dataset's title, abstract, or
creator information. It tells DwC-A software how to read the CSV files and
connect their rows.

The descriptor declares:

- `event.csv` as the **core** file, with row type Darwin Core `Event`;
- the Event identifier at column index `0`;
- `occurrence.csv` as an `Occurrence` extension;
- `extendedmeasurementorfact.csv` as the OBIS
  `ExtendedMeasurementOrFact` extension;
- each file's location and CSV settings, including UTF-8 encoding, comma
  delimiters, quoted fields, newline records, and one header row to ignore;
- the Darwin Core or OBIS term for each mapped CSV column.

For each extension, `coreid` points at column index `0`, the `eventID` field.
That value must match an Event identifier from `event.csv`. Extension fields
after `eventID` are mapped starting at index `1`. `eventID` is used as the
link to the core rather than repeated as an ordinary extension field mapping.
The Occurrence extension also contains `occurrenceID`, which eMoF rows use to
refer to a specific annotation measurement.

Because the `eml.xml` is also included in the exported files, `meta.xml` also has a `metadata="eml.xml"`
attribute. This connects the archive descriptor to its EML dataset metadata.

## Record identity and links

IDs use canonical UUID strings from the database and a colon separator:

| Record | `eventID` or `occurrenceID` | Parent/link |
| --- | --- | --- |
| Image-set Event | Image-set UUID | No parent. |
| Image Event | `{image-set-uuid}:{image-uuid}` | `parentEventID` is the image-set UUID. |
| Occurrence | `{image-eventID}:{annotation-uuid}` | `eventID` is the image Event ID. |
| Image-area eMoF | No separate ID | `eventID` is the image Event; `occurrenceID` is blank. |
| Annotation-dimension eMoF | No separate ID | `eventID` is the image Event; `occurrenceID` is the matching annotation Occurrence ID. |

A parent Event groups the images from one image set. Every image Event points
directly to that parent. Occurrences and measurements point to the image
Event. These links make it possible to follow a measurement or annotation back to its image and image set.

## Event table mapping

The Event table has the 17 columns declared in `meta.xml`:

```text
eventID,type,parentEventID,eventDate,decimalLongitude,decimalLatitude,
minimumDepthInMeters,maximumDepthInMeters,coordinateUncertaintyInMeters,
institutionCode,datasetName,footprintWKT,dataGeneralizations,eventRemarks,
samplingProtocol,locationID,locality
```

The workbook's Event tab proposes a parent row and image rows. The export
implements that parent/child pattern as follows:

| Field | Image-set parent Event | Image child Event | Mapping assumption |
| --- | --- | --- | --- |
| `eventID` | Image-set UUID | `{image-set-uuid}:{image-uuid}` | Stable source-record identifiers. |
| `type` | `Event` | `StillImage` | Each child represents one stored image, even if the broader collection may include video or another media source. |
| `parentEventID` | Blank | Image-set UUID | Child links directly to its image-set Event. |
| `eventDate` | Image-set date/time | Image date/time | ISO-formatted date/time. Child value may be blank and inherit through its parent during validation. |
| `decimalLongitude` | Image-set longitude | Image longitude | Decimal degrees, east positive. |
| `decimalLatitude` | Image-set latitude | Image latitude | Decimal degrees, north positive. |
| `minimumDepthInMeters` | Converted image-set altitude, if below sea level | Converted image altitude, if below sea level | The source is camera-centre altitude, with some transformation: negative altitude becomes positive-down depth; positive altitude and missing altitude are left blank; the same point depth is written as minimum and maximum. |
| `maximumDepthInMeters` | Same as minimum depth | Same as minimum depth | No sampled depth range is inferred from one camera-centre coordinate. |
| `coordinateUncertaintyInMeters` | Image-set uncertainty | Image uncertainty | Leave blank when not known. Archive checks reject zero uncertainty. |
| `institutionCode` | `BODC` | `BODC` | Project-approved constant. |
| `datasetName` | Image-set name | Image-set name | Repeated on both parent and child to make each row understandable on its own. |
| `footprintWKT` | Bounding rectangle, if all four bounds are finite and ordered | Blank | WKT polygon uses longitude as x and latitude as y. Invalid, incomplete, or inverted bounds do not produce a polygon. |
| `dataGeneralizations` | Blank | Blank | The workbook suggests image quality, but quality is not a generalization of data precision or completeness. I suggest to not include it here unless actual generalization is available. |
| `eventRemarks` | Labeled project, context, acquisition, quality, and scale reference values | Blank | Include available values only, that are joined together using semicolons. For the export process from the search endpoint, annotation-set context is not copied here because it belongs to the annotation dataset and may vary within a search export. |
| `samplingProtocol` | Labeled platform, sensor, acquisition settings, deployment, and fauna-attraction values | Blank | Available values only, and acquisition settings are serialized as JSON. |
| `locationID` | Blank | Blank | The workbook uses "Greater Haig Fras Marine Conservation Zone" as an example. However, the correct mapping was not defined in the file. Because of that, this fiels was omitted. |
| `locality` | Blank | Blank | The workbook uses "Northeast Atlantic" as an example. However, the correct mapping was not defined in the file. Because of that, this fiels was omitted. |

The workbook marks terms with OBIS recommendation ranks such as Mandatory,
Highly Recommended, and Recommendable. Those labels describe the term's OBIS
recommendation level. They do not by themselves mean the archive checks reject a
row. For example, the workbook labels depth Mandatory, but depth is optional
in the exporter because the camera altitude may be unknown or above sea
level. Missing depth is left blank and may be reported as an OBIS tool
recommendation warning.

Likewise, the workbook's mapping cells written in red
identify unmapped or unresolved proposals. In these cases, the export does not use any default values for it, leaving it blank.

The API currently emits a parent Event for each image set represented by at least
one exported annotation. An image set with no matching annotation is not added
to the archive by this export path.

## Occurrence table mapping

The Occurrence table has 15 columns:

```text
eventID,occurrenceID,basisOfRecord,occurrenceStatus,scientificName,
scientificNameID,identificationQualifier,identifiedBy,identifiedByID,
identificationVerificationStatus,identificationReferences,catalogNumber,
occurrenceRemarks,associatedMedia,associatedReferences
```

There is one Occurrence row per included organism annotation. An annotation
whose label has no AphiaID is omitted from Occurrence and annotation-level
measurement rows. Its image Event and any image-area measurement remain in
the archive, and the annotation is identified in the validation report.

| Field | Source and transformation | Assumption |
| --- | --- | --- |
| `eventID` | Image Event ID | Links the annotation to the image on which it appears. |
| `occurrenceID` | `{eventID}:{annotation-uuid}` | Unique stable identifier for this annotation record. |
| `basisOfRecord` | `human` is mapped to `HumanObservation` and `algorithm` or `combination` are mapped to `MachineObservation` | Unsupported origin values block export. A combined human/machine process maps to MachineObservation. |
| `occurrenceStatus` | Constant `present` | Every row represents a detected/annotated taxon. Absence records are not currently created. |
| `scientificName` | Label's lowest taxonomic name | The identification qualifier remains a separate field. Missing name is a blocking error. |
| `scientificNameID` | AphiaID formatted as `urn:lsid:marinespecies.org:taxname:{AphiaID}` | A supplied ID must be a positive AphiaID and an absolute URI. An annotation with no AphiaID is omitted from `occurrence.csv` and its annotation-level eMoF rows; the omission is reported as a warning. |
| `identificationQualifier` | Label's identification qualifier, such as `cf.` or `aff.` | Describes uncertainty or qualification of the taxon identification. Kept separate from `scientificName`. |
| `identifiedBy` | Human reviewer, otherwise annotation creator | Image-set and AnnotationSet creators are not automatically taxon identifiers. |
| `identifiedByID` | URI of the selected reviewer/creator, when present | Must be an absolute URI when populated. |
| `identificationVerificationStatus` | If a reviewer is present, the value is `ValidatedByHuman`. If unreviewed algorithm/combination, the value is `PredictedByMachine`. It is left blank if neither applies | The workbook suggests to use the confidence scores. However, these values are numeric and do not establish a categorical verification status. |
| `identificationReferences` | Label-set catalogue URI plus available detection/classification model ID, name, version, handle, and score type | Labeled model provenance is joined with `|`. It is not treated as one URI because some components are descriptive text. |
| `catalogNumber` | Blank | This field identifies an occurrence record in a collection or dataset. A label-set catalogue identifies a taxonomic reference source, so it is included in `identificationReferences` instead. |
| `occurrenceRemarks` | Annotation additional information | Copied when present. |
| `associatedMedia` | Image handle | Identifies the image media when a handle exists. In the workbook, this has been mapped to the related material columns, although we consider the data to be more associated with the `associatedReferences` column. |
| `associatedReferences` | Absolute URIs from the AnnotationSet's related-material entries | Related literature or material references are not media files. Multiple valid URIs are separated with `|`. Blank or non-URI entries are omitted because this optional field accepts URI references only. |

## eMoF table mapping

The ExtendedMeasurementOrFact (eMoF) table has seven columns. Each row
describes one measurement associated with an image Event, and optionally with
an Occurrence:

```text
eventID,occurrenceID,measurementType,measurementTypeID,measurementValue,
measurementUnit,measurementUnitID
```

| Field | Source and transformation | Assumption |
| --- | --- | --- |
| `eventID` | ID of the image Event | Every measurement belongs to the image where the area or annotation was recorded. |
| `occurrenceID` | Blank for image area; matching Occurrence ID for annotation dimension | Only a measurement about a particular annotation links to that Occurrence. |
| `measurementType` | `image area` or `annotation dimension` | These names identify the two measurement kinds currently supported by the exporter. |
| `measurementTypeID` | Blank | No approved identifier for either measurement type has been agreed. The workbook's P01 `LGPIXEL1` candidate is not used until its meaning is confirmed. |
| `measurementValue` | Image area in square metres or annotation dimension in pixels | Emit a row only when a source value exists. The value must be numeric, finite, and non-negative. |
| `measurementUnit` | `Square metres` for image area; `Pixels` for annotation dimension | The label must match the measurement type. |
| `measurementUnitID` | P06 `UMSQ` for image area; P06 `PIXY` for annotation dimension | These P06 identifiers describe units, so they belong here rather than in `measurementTypeID`. |

### Measurement rows currently produced

| Measurement | Source value | `occurrenceID` | Output unit |
| --- | --- | --- | --- |
| Image area | Image area in square metres | Blank | `Square metres`; `http://vocab.nerc.ac.uk/collection/P06/current/UMSQ/` |
| Annotation dimension | Annotation dimension in pixels | Matching Occurrence ID | `Pixels`; `http://vocab.nerc.ac.uk/collection/P06/current/PIXY/` |

The workbook calls the second measurement "annotation size". The exporter uses
"annotation dimension" because the source field stores a pixel dimension and
does not establish an area measurement. An image-area row links only to its
image Event. An annotation-dimension row links to both its image Event and
matching Occurrence.

### Confidence measurements

The table can also represent numeric confidence, but the exporter does not yet
create confidence rows. A future mapping could use a `measurementType` such as
`classification confidence`, put the numeric score in `measurementValue`, and
link the row to the annotation's Event and Occurrence. Before adding this, the
project needs to confirm what the score means, its scale (for example, 0–1 or
0–100), the unit label, and whether an approved `measurementTypeID` or
`measurementUnitID` exists. Detection and classification confidence should be
separate rows if both are exported, because they describe different scores.


## EML dataset metadata (`eml.xml`)

`eml.xml` is an EML 2.2 document describing the dataset as a whole. It contains
dataset-level information, not Event, Occurrence, or eMoF rows. Both export
routes create it, and `meta.xml` references it as described above.

The document has an EML `dataset` element. The generated dataset metadata
includes `title`, `creator`, `metadataProvider`, `pubDate`, `language`,
`abstract`, `citation`, `contact`, and `publisher`. It can also include
`intellectualRights` for a licence, `project` for project/funding details,
`methods` for known method descriptions, and `coverage` for taxonomy returned
by the WoRMS cache. These describe the exported dataset as a whole, and do not
replace the row-level records in the CSV tables.

Related to the generated `eml.xml`, there are some important assumptions descrived below:

- For Annotation-set export, it uses the set name as title and uses available set
  abstract/objective, creators, project, funding, and licence metadata.
- For the obis export from the search endpoint outputs, it has a generated title/citation and a short generated
  abstract because the result may combine multiple sets and is not a persistent
  dataset publication.
- **Citation** uses available source citation text (`copyright` when that is
  the only source text). Otherwise a dated generated citation is written and a
  metadata warning is reported. It does not imply a DOI or persistent archive
  identity.
- **Publisher, metadata provider, and fallback contact/creator** use BODC for
  now. The publisher and metadata-provider roles do not assert that BODC
  collected the data. The BODC contact details are used as fallback contact
  metadata, and source contact details are not required for export.
- **Language** defaults to English (`xml:lang="en"`, EML language `eng`).
- **Licence** comes from the AnnotationSet for a set export. A search export
  does not select one licence if matched sets may have different licences. In this case,
  it is left empty and a metadata warning is reported.
- **Taxonomic coverage** is built from distinct AphiaIDs in the Occurrences.
  The API sends the unique IDs in one bulk request to the `worms-cache` service and adds
  returned taxa and higher classifications. If the `worms-cache` service is unavailable,
  the archive still builds, the section is omitted, and a metadata warning is
  included.
- **Methods** use distinct non-empty sampling protocol descriptions. No
  unrecorded sampling or quality-control method is added as default.

No separate publication table currently records a registered DOI, citation,
or immutable export version. Those can be added if a future repository
publication workflow requires persistent metadata.

## Validation during export

Export has two validation layers:

1. **Table and mapping checks in Python** confirm required fields, valid types
   and identifiers, unique IDs, Event parent relationships, Event inheritance,
   URI syntax, measurement values/units, and Event/Occurrence/eMoF links.
2. **Generated XML checks in Python** parse `meta.xml` and `eml.xml`, confirm
   the expected DwC-A core and extensions, filenames and field mappings,
   identifier/coreid indexes, EML 2.2 root and namespace, required non-empty
   dataset metadata, and the link from `meta.xml` to `eml.xml`.
3. **OBIS tool checks in R** run after the Python archive checks pass. The
   service runs selected `obistools` checks plus project-specific Event and
   eMoF checks. Its result is embedded in `validation-report.json`. If the
   service is unavailable, the API still returns an archive that passed its
   archive checks, but the report records `obis_tool_validation.status: unavailable`
   and a warning.

The Python XML check is a structural contract check, not full XML Schema (XSD)
validation. The OBIS tool service documentation also lists checks it excludes.
See [OBIS validator](OBIS_VALIDATOR.md) for the full sequence and scope.

`archive_checks_passed` means the archive passed the API's record and generated
metadata checks. `obis_tool_validation.checks_passed` reports whether the
selected OBIS tool checks found errors. They have different scopes, and neither
field alone means that the dataset is ready for OBIS publication. Publication
readiness also requires curation and metadata decisions beyond the checks
implemented here.

## Validation report contents

`validation-report.json` includes:

- `archive_checks_passed`: whether blocking archive checks passed;
- `summary`: Event, Occurrence, and eMoF row counts and archive-check error/warning
  counts;
- `errors`: blocking findings with table, row identifier, field, code, and
  message;
- `warnings`: non-blocking record findings, including annotation IDs omitted because their labels have no AphiaID;
- `metadata_warnings`: EML assumptions or unavailable optional taxonomy
  enrichment;
- `obis_tool_validation`: `status`, `checks_passed`, `warning`, and the
  returned OBIS tool report when available;
- `publication_ready`: left unset because the implemented checks do not certify
  publication readiness.

When source transformation fails before complete tables exist, row counts may
be `null`. Archive-check errors prevent the ZIP from being created. Missing
optional values are represented as blank and do not become invented defaults.
