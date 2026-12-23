# OBIS archive validator

The Annotations API has an internal OBIS tool validation service. It runs
selected checks from the official
[`iobis/obistools`](https://github.com/iobis/obistools) R package, together
with additional checks tailored to this project's Event, Occurrence, and eMoF
structure.

The service checks a ZIP that already passed the API's archive checks. It
is used in two places:

- During export, after the API has built and passed its archive checks.
- Through the API upload endpoint `POST /api/obis-validation/`.

The OBIS tool validator is an internal service. The Django API calls it over the cluster
network, as this services is not public available.

## What is validated

Validation has three layers, each with a different purpose.

### 1. Request and ZIP safety in Python

The HTTP service checks the request before starting R:

1. The request must use `Content-Type: application/zip` and include a positive
   content length within `VALIDATOR_MAX_UPLOAD_BYTES`.
2. The body is written to a temporary archive file.
3. ZIP member names are checked for absolute paths and `..` path traversal so
   extraction cannot write outside the temporary directory.
4. The total uncompressed size must not exceed `VALIDATOR_MAX_EXPANDED_BYTES`.
5. The required archive members must exist: `event.csv`, `occurrence.csv`,
   `extendedmeasurementorfact.csv`, and `meta.xml`.
6. R is run with a timeout. A timeout returns HTTP 504. A malformed/incomplete
   request returns HTTP 400. An R execution or report parsing failure returns
   HTTP 500.

These are safety and completeness checks. They do not decide if the data meets
OBIS recommendations.

### 2. Official obistools checks in R

The R script loads the three CSV tables and runs these package checks:

| Check | Input | Why it is run |
| --- | --- | --- |
| `check_eventids` | Event | Confirms Event identifiers and parent links can be resolved by obistools. |
| `check_extension_eventids` | Event + Occurrence | Confirms Occurrences refer to Events. |
| `check_extension_eventids` | Event + eMoF | Confirms measurements refer to Events. |
| `check_fields` | Occurrences joined to Event date/location/depth fields | Checks OBIS field conventions and recommendation-level completeness. Parent Event values are first inherited by child Events for this check. |
| `check_eventdate` | Occurrences joined to Event date | Checks date values associated with occurrences. |

Before archive validation, the API omits annotations whose labels have no AphiaID from the Occurrence table and from annotation-level eMoF rows. Their image Events and image-area eMoF rows remain. The archive validation report records each omitted annotation as a warning. As a result, the R validator receives only exported Occurrences; any `scientificNameID` it sees is present and is checked normally. A supplied but invalid identifier remains an error.

### 3. Project-specific semantic checks in R

The script adds checks that are not fully covered by the package calls:

- **Absolute URI fields:** populated `locationID`, `scientificNameID`,
  `identifiedByID`, `associatedMedia`, `associatedReferences`,
  `measurementTypeID`, and `measurementUnitID` values must look like absolute
  URIs. Multi-value reference fields are split on `|` and each value is
  checked.
- **Event type and hierarchy:** root Events should use `type=Event`; image
  children should use `type=StillImage`; child Events must link directly to a
  root Event, not to another child. The current code reports type convention
  mismatches as warnings, and a nested child relationship as an error.
- **Inherited Event values:** missing date, coordinates, and depth values on
  child Events can be inherited from parent Events before Occurrence field and
  date checks. The archive rows themselves are not changed.
- **eMoF values and units:** `measurementValue` must be numeric, finite, and
  non-negative. `image area` must use `Square metres` and the P06 UMSQ URI;
  `annotation dimension` must use `Pixels` and the P06 PIXY URI. Unsupported
  measurement types are errors.
- **eMoF links:** image-area rows must not identify an Occurrence.
  Annotation-dimension rows must identify an existing Occurrence and use the
  same Event as that Occurrence.

### Checks deliberately outside this validator

The R report lists `check_onland`, `check_depth`, `match_taxa`, and
`metadata_xsd_validation` as excluded checks. The selected package checks do
not perform those tasks here. In particular, this service does not look up
names against live WoRMS, certify that a coordinate is offshore, or validate
EML against an external XSD. The API's archive checks validate generated
`meta.xml` and `eml.xml` structure, but do not claim full XSD validation.

In the tool report, `checks_passed` is true when no finding has severity
`error`. Warnings can
remain. It means this validator's selected checks passed: the tool found no
errors. It is not a
publication-readiness certificate. The response includes a `scope` object
listing checks and exclusions so consumers can interpret the result.

## Validation response

A successful request returns a JSON report with:

- `checks_passed`: whether the selected OBIS tool checks found errors;
- `publication_ready`: `null`, because this service does not certify
  publication readiness;
- `tool` and `tool_version`: validator identity and pinned obistools source
  reference when configured;
- `scope`: checks run, checks excluded, and notes about severity handling;
- `summary`: Event, Occurrence, and eMoF row counts plus error and warning
  counts;
- `issues`: one entry per finding, including check, table, severity, field,
  row, and message.

Row numbers are R's one-based data row positions after the CSV header. A
finding without one specific row can have a null row value.

## Service endpoints and deployment

The internal service provides:

- `GET /healthz` for container health checks;
- `POST /validate` for a raw `application/zip` archive.

### Limits

| Setting | Default | Purpose |
| --- | ---: | --- |
| `VALIDATOR_PORT` | `8080` | Internal HTTP port. |
| `VALIDATOR_MAX_UPLOAD_BYTES` | `52428800` | Maximum compressed archive size (50 MiB). |
| `VALIDATOR_MAX_EXPANDED_BYTES` | `262144000` | Maximum total uncompressed ZIP size (250 MiB). |
| `VALIDATOR_TIMEOUT_SECONDS` | `120` | Maximum duration of the R process. |

The Django API has corresponding `OBIS_VALIDATOR_*` settings for upload size,
expanded size, and timeout. Keep both sides aligned when overriding limits.

## How export uses the OBIS tool checks

The export endpoint runs archive checks first. If they pass, the API attempts
OBIS tool validation. If the service is unavailable or returns a request
error, the API still returns the archive that passed its archive checks. Its
`validation-report.json` records
`obis_tool_validation.status: unavailable`, leaves
`obis_tool_validation.checks_passed` unset, and includes a warning. A
completed report is recorded under `obis_tool_validation.report` with
`status: completed`.

The upload endpoint reports an unavailable OBIS tool service as a gateway error
because the caller explicitly requested those checks.

## Development

Docker Compose builds the validator from `docker/Dockerfile.obis-validator` and
keeps it on the shared service network:

```bash
docker compose -f docker/docker-compose.yml up --build obis-validator api
```

From the API container, check its health endpoint with:

```bash
docker compose -f docker/docker-compose.yml exec api \
  curl --fail http://obis-validator:8080/healthz
```

The published image uses the `obis-latest`, `obis-v*`, and
`obis-<commit-sha>` tag families.
