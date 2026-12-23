suppressPackageStartupMessages({
  library(dplyr)
  library(jsonlite)
  library(stringr)
})

# Load the individual obistools checks from the pinned package source. Keeping
# these calls explicit makes the report's validation scope easy to audit.
source("/opt/obistools/util.R")
source("/opt/obistools/check_eventids.R")
source("/opt/obistools/check_fields.R")
source("/opt/obistools/check_eventdate.R")

args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 1) stop("Expected one Darwin Core Archive path.")

# The HTTP service has already checked the archive path and ZIP member names.
# Extract to a private temporary directory so the checks can read ordinary CSVs.
archive <- normalizePath(args[[1]], mustWork = TRUE)
workdir <- tempfile("obis-archive-")
dir.create(workdir)
utils::unzip(archive, exdir = workdir)

read_table <- function(name) {
  # Preserve DwC column names (for example, eventID) instead of converting
  # them to R's default dotted names. Empty CSV cells become NA values.
  utils::read.csv(
    file.path(workdir, name),
    stringsAsFactors = FALSE,
    na.strings = c(""),
    check.names = FALSE
  )
}

event <- read_table("event.csv")
occurrence <- read_table("occurrence.csv")
emof <- read_table("extendedmeasurementorfact.csv")

empty_issues <- function() {
  # Use one stable issue shape for both obistools output and custom checks.
  data.frame(
    check = character(), table = character(), level = character(),
    field = character(), row = integer(), message = character()
  )
}

tag_check <- function(result, check_name, table_name) {
  # Add source labels and fill optional columns so every check can be combined
  # into one report without losing which table produced a finding.
  result <- as.data.frame(result, stringsAsFactors = FALSE)
  if (nrow(result) == 0) return(empty_issues())
  if (!"level" %in% names(result)) result$level <- "error"
  if (!"field" %in% names(result)) result$field <- NA_character_
  if (!"row" %in% names(result)) result$row <- NA_integer_
  result$check <- check_name
  result$table <- table_name
  result[, c("check", "table", "level", "field", "row", "message")]
}

project_issue <- function(check_name, table_name, level, field, row, message) {
  # Create a single project-specific finding with a consistent schema.
  data.frame(
    check = check_name, table = table_name, level = level,
    field = field, row = as.integer(row), message = message,
    stringsAsFactors = FALSE
  )
}

is_absolute_uri <- function(value) {
  # These fields are identifiers/references, not descriptive prose. A scheme
  # prefix is required, and whitespace is disallowed by the caller's trim test.
  !is.na(value) & grepl("^[A-Za-z][A-Za-z0-9+.-]*:[^[:space:]]+$", value)
}

check_uri_columns <- function(data, columns, table_name) {
  # Some reference columns contain several URIs separated by '|'. Check each
  # populated URI and leave optional blank values alone.
  issues <- empty_issues()
  for (column in intersect(columns, names(data))) {
    for (row in seq_len(nrow(data))) {
      value <- data[[column]][[row]]
      if (is.na(value) || value == "") next
      uris <- strsplit(value, "|", fixed = TRUE)[[1]]
      if (any(!is_absolute_uri(trimws(uris)))) {
        issues <- bind_rows(issues, project_issue(
          "absolute_uris", table_name, "error", column, row,
          paste(column, "must contain absolute URIs when populated.")
        ))
      }
    }
  }
  issues
}

# Run the base package checks first: Event IDs/parent links, then Event links
# from each extension. Tag each result so consumers can identify its source.
checks <- list(
  tag_check(check_eventids(event), "check_eventids", "event"),
  tag_check(check_extension_eventids(event, occurrence), "check_extension_eventids", "occurrence"),
  tag_check(check_extension_eventids(event, emof), "check_extension_eventids", "extendedmeasurementorfact")
)
checks <- append(checks, list(
  check_uri_columns(event, c("locationID"), "event"),
  check_uri_columns(occurrence, c("scientificNameID", "identifiedByID", "associatedMedia", "associatedReferences"), "occurrence"),
  check_uri_columns(emof, c("measurementTypeID", "measurementUnitID"), "extendedmeasurementorfact")
))

inherit_event_values <- function(records) {
  # OBIS field checks are performed on Occurrences, but collection-level Event
  # values may be stored on a parent image-set Event. Copy missing values down
  # the hierarchy in this temporary data frame; the exported CSV is untouched.
  inherited_fields <- setdiff(names(records), c("eventID", "parentEventID"))
  if (!"parentEventID" %in% names(records)) return(records)
  for (pass in seq_len(max(1, nrow(records)))) {
    changed <- FALSE
    for (row in seq_len(nrow(records))) {
      parent_id <- records$parentEventID[[row]]
      if (is.na(parent_id) || parent_id == "") next
      parent <- match(parent_id, records$eventID)
      if (is.na(parent)) next
      for (field in inherited_fields) {
        current <- records[[field]][[row]]
        ancestor <- records[[field]][[parent]]
        if ((is.na(current) || current == "") && !(is.na(ancestor) || ancestor == "")) {
          records[[field]][[row]] <- ancestor
          changed <- TRUE
        }
      }
    }
    if (!changed) break
  }
  records
}

flattened_event <- inherit_event_values(event)
# Retain only the Event context used by Occurrence field and date checks.
event_fields <- intersect(
  c("eventID", "eventDate", "decimalLongitude", "decimalLatitude", "minimumDepthInMeters", "maximumDepthInMeters"),
  names(flattened_event)
)
flattened <- left_join(occurrence, flattened_event[, event_fields, drop = FALSE], by = "eventID")
if (nrow(flattened) > 0) {
  # obistools checks recommendation-level Occurrence fields and event dates.
  # Missing scientificNameID is advisory for this project, so downgrade only
  # that package finding to a warning to match the export contract.
  field_issues <- as.data.frame(check_fields(flattened, level = "warning"), stringsAsFactors = FALSE)
  if (nrow(field_issues) > 0) {
    if (!"field" %in% names(field_issues)) field_issues$field <- NA_character_
    if (!"level" %in% names(field_issues)) field_issues$level <- "error"
    scientific_id_issue <- !is.na(field_issues$field) & field_issues$field == "scientificNameID"
    field_issues$level[scientific_id_issue] <- "warning"
    checks <- append(checks, list(tag_check(field_issues, "check_fields", "occurrence")))
  }
  checks <- append(checks, list(tag_check(check_eventdate(flattened), "check_eventdate", "occurrence")))
}

# Apply the project's current Event convention: image-set rows are roots with
# type Event; per-image rows are StillImage children directly under a root.
# Type mismatches are advisory, while nested parent links are blocking errors.
if (all(c("eventID", "parentEventID", "type") %in% names(event)) && nrow(event) > 0) {
  root_bad <- is.na(event$parentEventID) | event$parentEventID == ""
  bad_root_type <- root_bad & !is.na(event$type) & event$type != "Event"
  child_bad_type <- !root_bad & !is.na(event$type) & event$type != "StillImage"
  for (row in which(bad_root_type | child_bad_type)) {
    checks <- append(checks, list(project_issue(
      "event_type_hierarchy", "event", "warning", "type", row,
      "Exporter convention expects root type Event and child type StillImage."
    )))
  }
  ids <- as.character(event$eventID)
  parent_ids <- as.character(event$parentEventID)
  for (row in seq_len(nrow(event))) {
    parent_id <- parent_ids[[row]]
    if (is.na(parent_id) || parent_id == "") next
    parent_row <- match(parent_id, ids)
    if (!is.na(parent_row) && !is.na(event$parentEventID[[parent_row]]) && event$parentEventID[[parent_row]] != "") {
      checks <- append(checks, list(project_issue(
        "event_type_hierarchy", "event", "error", "parentEventID", row,
        "Image event must link directly to a root event."
      )))
    }
  }
}

# Validate eMoF semantics against the export's two supported measurement
# types. This catches a syntactically present but misinterpreted measurement.
required_emof <- c("eventID", "measurementType", "measurementValue", "measurementUnit", "measurementUnitID")
missing_emof <- setdiff(required_emof, names(emof))
if (length(missing_emof) > 0) {
  checks <- append(checks, list(project_issue(
    "emof_semantics", "extendedmeasurementorfact", "error", "$table", NA_integer_,
    paste("Missing eMoF columns:", paste(missing_emof, collapse = ", "))
  )))
} else if (nrow(emof) > 0) {
  # Measurements must be actual non-negative finite numbers; NA, text, Inf,
  # and negative values cannot be interpreted as physical measurements here.
  values <- suppressWarnings(as.numeric(emof$measurementValue))
  bad_values <- which(is.na(values) | !is.finite(values) | values < 0)
  for (row in bad_values) {
    checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "measurementValue", row, "Measurement value must be finite and non-negative.")))
  }
  # Keep human-readable unit and NERC P06 unit identifier paired with the
  # matching measurement type. P06 identifies units, not measurement types.
  expected_label <- ifelse(emof$measurementType == "image area", "Square metres", ifelse(emof$measurementType == "annotation dimension", "Pixels", NA_character_))
  expected_id <- ifelse(emof$measurementType == "image area", "http://vocab.nerc.ac.uk/collection/P06/current/UMSQ/", ifelse(emof$measurementType == "annotation dimension", "http://vocab.nerc.ac.uk/collection/P06/current/PIXY/", NA_character_))
  known <- !is.na(expected_label)
  unknown_type <- which(is.na(expected_label) | emof$measurementType == "")
  for (row in unknown_type) {
    checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "measurementType", row, "Measurement type is not supported by this archive mapping.")))
  }
  bad_units <- which(known & (emof$measurementUnit != expected_label | emof$measurementUnitID != expected_id))
  for (row in bad_units) {
    checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "measurementUnitID", row, "Measurement type has an unexpected unit label or unit ID.")))
  }
  if ("occurrenceID" %in% names(emof)) {
    # Image area belongs only to an image Event. An annotation dimension must
    # also point to the Occurrence for that annotation on the same Event.
    image_area_with_occurrence <- which(emof$measurementType == "image area" & !is.na(emof$occurrenceID) & emof$occurrenceID != "")
    dimension_without_occurrence <- which(emof$measurementType == "annotation dimension" & (is.na(emof$occurrenceID) | emof$occurrenceID == ""))
    for (row in image_area_with_occurrence) checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", row, "Image-area measurements must not reference an Occurrence.")))
    for (row in dimension_without_occurrence) checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", row, "Annotation-dimension measurements must reference an Occurrence.")))
    if (any(emof$measurementType == "annotation dimension", na.rm = TRUE)) {
      occurrence_rows <- match(emof$occurrenceID, occurrence$occurrenceID)
      occurrence_event_ids <- rep(NA_character_, nrow(emof))
      matched <- !is.na(occurrence_rows)
      occurrence_event_ids[matched] <- occurrence$eventID[occurrence_rows[matched]]
      bad_occurrence_links <- which(
        emof$measurementType == "annotation dimension" &
          (!is.na(emof$occurrenceID) & emof$occurrenceID != "") &
          (is.na(occurrence_rows) | occurrence_event_ids != emof$eventID)
      )
      for (row in bad_occurrence_links) checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", row, "Annotation-dimension Occurrence must exist and use the same Event.")))
    }
  } else if (any(emof$measurementType == "annotation dimension", na.rm = TRUE)) {
    checks <- append(checks, list(project_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", NA_integer_, "Annotation-dimension rows require an occurrenceID column.")))
  }
}

issues <- bind_rows(checks)
if (nrow(issues) == 0) issues <- empty_issues()
# Errors determine checks_passed. Warnings are returned for review but do not
# turn an otherwise passing selected-check result into a failure.
error_count <- sum(issues$level == "error", na.rm = TRUE)
warning_count <- sum(issues$level == "warning", na.rm = TRUE)
report <- list(
  checks_passed = error_count == 0,
  publication_ready = NULL,
  tool = "iobis/obistools plus archive-specific checks",
  tool_version = Sys.getenv("OBISTOOLS_REF"),
  scope = list(
    checks = c("check_eventids", "check_extension_eventids", "check_fields", "check_eventdate", "event_type_hierarchy", "emof_semantics"),
    excluded_checks = c("check_onland", "check_depth", "match_taxa", "metadata_xsd_validation"),
    note = "scientificNameID is strongly recommended by OBIS and is reported as a warning when missing."
  ),
  summary = list(
    event_count = nrow(event),
    occurrence_count = nrow(occurrence),
    extendedmeasurementorfact_count = nrow(emof),
    error_count = error_count,
    warning_count = warning_count
  ),
  issues = issues
)
cat(toJSON(report, auto_unbox = TRUE, dataframe = "rows", na = "null", null = "null"))
unlink(workdir, recursive = TRUE, force = TRUE)
