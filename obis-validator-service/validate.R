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
if (length(args) != 1) {
  stop("Expected one Darwin Core Archive path.")
}

archive <- normalizePath(args[[1]], mustWork = TRUE)
workdir <- tempfile("obis-archive-")
dir.create(workdir)
on.exit(unlink(workdir, recursive = TRUE, force = TRUE), add = TRUE)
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

tag_check <- function(result, check_name, table_name) {
  result <- as.data.frame(result, stringsAsFactors = FALSE)
  if (nrow(result) == 0) {
    return(data.frame())
  }
  if (!"field" %in% names(result)) result$field <- NA_character_
  if (!"row" %in% names(result)) result$row <- NA_integer_
  result$check <- check_name
  result$table <- table_name
  result[, c("check", "table", "level", "field", "row", "message")]
}

checks <- list(
  tag_check(check_eventids(event), "check_eventids", "event"),
  tag_check(check_extension_eventids(event, occurrence), "check_extension_eventids", "occurrence"),
  tag_check(check_extension_eventids(event, emof), "check_extension_eventids", "extendedmeasurementorfact")
)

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
event_fields_for_occurrence <- intersect(
  c("eventID", "eventDate", "decimalLongitude", "decimalLatitude", "minimumDepthInMeters", "maximumDepthInMeters"),
  names(flattened_event)
)
flattened <- left_join(occurrence, flattened_event[, event_fields_for_occurrence, drop = FALSE], by = "eventID")
if (nrow(flattened) > 0) {
  checks <- append(checks, list(
    tag_check(check_fields(flattened, level = "warning"), "check_fields", "occurrence"),
    tag_check(check_eventdate(flattened), "check_eventdate", "occurrence")
  ))
}

issues <- bind_rows(checks)
if (nrow(issues) == 0) {
  issues <- data.frame(
    check = character(), table = character(), level = character(),
    field = character(), row = integer(), message = character()
  )
}

error_count <- sum(issues$level == "error", na.rm = TRUE)
warning_count <- sum(issues$level == "warning", na.rm = TRUE)
report <- list(
  valid = error_count == 0,
  tool = "iobis/obistools validation functions",
  tool_version = Sys.getenv("OBISTOOLS_REF"),
  scope = list(
    checks = c("check_eventids", "check_extension_eventids", "check_fields", "check_eventdate"),
    excluded_checks = c("check_onland", "check_depth", "match_taxa")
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
