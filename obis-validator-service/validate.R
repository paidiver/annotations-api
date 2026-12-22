suppressPackageStartupMessages({
  library(dplyr)
  library(jsonlite)
  library(stringr)
})

source("/opt/obistools/util.R")
source("/opt/obistools/check_eventids.R")
source("/opt/obistools/check_fields.R")
source("/opt/obistools/check_eventdate.R")

args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 1) stop("Expected one Darwin Core Archive path.")

archive <- normalizePath(args[[1]], mustWork = TRUE)
workdir <- tempfile("obis-archive-")
dir.create(workdir)
utils::unzip(archive, exdir = workdir)

read_table <- function(name) {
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
  data.frame(
    check = character(), table = character(), level = character(),
    field = character(), row = integer(), message = character()
  )
}

tag_check <- function(result, check_name, table_name) {
  result <- as.data.frame(result, stringsAsFactors = FALSE)
  if (nrow(result) == 0) return(empty_issues())
  if (!"level" %in% names(result)) result$level <- "error"
  if (!"field" %in% names(result)) result$field <- NA_character_
  if (!"row" %in% names(result)) result$row <- NA_integer_
  result$check <- check_name
  result$table <- table_name
  result[, c("check", "table", "level", "field", "row", "message")]
}

custom_issue <- function(check_name, table_name, level, field, row, message) {
  data.frame(
    check = check_name, table = table_name, level = level,
    field = field, row = as.integer(row), message = message,
    stringsAsFactors = FALSE
  )
}

is_absolute_uri <- function(value) {
  !is.na(value) & grepl("^[A-Za-z][A-Za-z0-9+.-]*:[^[:space:]]+$", value)
}

check_uri_columns <- function(data, columns, table_name) {
  issues <- empty_issues()
  for (column in intersect(columns, names(data))) {
    for (row in seq_len(nrow(data))) {
      value <- data[[column]][[row]]
      if (is.na(value) || value == "") next
      uris <- strsplit(value, "|", fixed = TRUE)[[1]]
      if (any(!is_absolute_uri(trimws(uris)))) {
        issues <- bind_rows(issues, custom_issue(
          "absolute_uris", table_name, "error", column, row,
          paste(column, "must contain absolute URIs when populated.")
        ))
      }
    }
  }
  issues
}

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
event_fields <- intersect(
  c("eventID", "eventDate", "decimalLongitude", "decimalLatitude", "minimumDepthInMeters", "maximumDepthInMeters"),
  names(flattened_event)
)
flattened <- left_join(occurrence, flattened_event[, event_fields, drop = FALSE], by = "eventID")
if (nrow(flattened) > 0) {
  field_issues <- as.data.frame(check_fields(flattened, level = "warning"), stringsAsFactors = FALSE)
  if (nrow(field_issues) > 0) {
    if (!"field" %in% names(field_issues)) field_issues$field <- NA_character_
    if (!"level" %in% names(field_issues)) field_issues$level <- "error"
    # OBIS calls scientificNameID strongly recommended, not required. Keep the
    # pinned package's finding but align its severity with the OBIS guidance.
    scientific_id_issue <- !is.na(field_issues$field) & field_issues$field == "scientificNameID"
    field_issues$level[scientific_id_issue] <- "warning"
    checks <- append(checks, list(tag_check(field_issues, "check_fields", "occurrence")))
  }
  checks <- append(checks, list(tag_check(check_eventdate(flattened), "check_eventdate", "occurrence")))
}

# Event type and hierarchy checks. The archive may contain other valid type
# values; these checks only flag broken type/link combinations and cycles.
if (all(c("eventID", "parentEventID", "type") %in% names(event)) && nrow(event) > 0) {
  root_bad <- is.na(event$parentEventID) | event$parentEventID == ""
  bad_root_type <- root_bad & !is.na(event$type) & event$type != "Event"
  child_bad_type <- !root_bad & !is.na(event$type) & event$type != "StillImage"
  for (row in which(bad_root_type | child_bad_type)) {
    checks <- append(checks, list(custom_issue(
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
      checks <- append(checks, list(custom_issue(
        "event_type_hierarchy", "event", "error", "parentEventID", row,
        "Image event must link directly to a root event."
      )))
    }
  }
}

# Check eMoF values, units, and the image-level/Occurrence relationship.
required_emof <- c("eventID", "measurementType", "measurementValue", "measurementUnit", "measurementUnitID")
missing_emof <- setdiff(required_emof, names(emof))
if (length(missing_emof) > 0) {
  checks <- append(checks, list(custom_issue(
    "emof_semantics", "extendedmeasurementorfact", "error", "$table", NA_integer_,
    paste("Missing eMoF columns:", paste(missing_emof, collapse = ", "))
  )))
} else if (nrow(emof) > 0) {
  values <- suppressWarnings(as.numeric(emof$measurementValue))
  bad_values <- which(is.na(values) | !is.finite(values) | values < 0)
  for (row in bad_values) {
    checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "measurementValue", row, "Measurement value must be finite and non-negative.")))
  }
  expected_label <- ifelse(emof$measurementType == "image area", "Square metres", ifelse(emof$measurementType == "annotation dimension", "Pixels", NA_character_))
  expected_id <- ifelse(emof$measurementType == "image area", "http://vocab.nerc.ac.uk/collection/P06/current/UMSQ/", ifelse(emof$measurementType == "annotation dimension", "http://vocab.nerc.ac.uk/collection/P06/current/PIXY/", NA_character_))
  known <- !is.na(expected_label)
  unknown_type <- which(is.na(expected_label) | emof$measurementType == "")
  for (row in unknown_type) {
    checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "measurementType", row, "Measurement type is not supported by this archive mapping.")))
  }
  bad_units <- which(known & (emof$measurementUnit != expected_label | emof$measurementUnitID != expected_id))
  for (row in bad_units) {
    checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "measurementUnitID", row, "Measurement type has an unexpected unit label or unit ID.")))
  }
  if ("occurrenceID" %in% names(emof)) {
    image_area_with_occurrence <- which(emof$measurementType == "image area" & !is.na(emof$occurrenceID) & emof$occurrenceID != "")
    dimension_without_occurrence <- which(emof$measurementType == "annotation dimension" & (is.na(emof$occurrenceID) | emof$occurrenceID == ""))
    for (row in image_area_with_occurrence) checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", row, "Image-area measurements must not reference an Occurrence.")))
    for (row in dimension_without_occurrence) checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", row, "Annotation-dimension measurements must reference an Occurrence.")))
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
      for (row in bad_occurrence_links) checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", row, "Annotation-dimension Occurrence must exist and use the same Event.")))
    }
  } else if (any(emof$measurementType == "annotation dimension", na.rm = TRUE)) {
    checks <- append(checks, list(custom_issue("emof_semantics", "extendedmeasurementorfact", "error", "occurrenceID", NA_integer_, "Annotation-dimension rows require an occurrenceID column.")))
  }
}

issues <- bind_rows(checks)
if (nrow(issues) == 0) issues <- empty_issues()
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
