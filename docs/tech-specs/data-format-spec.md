---
layout: default
title: "DataFormatSpec Technical Specification"
parent: "Tech Specs"
---

# DataFormatSpec Technical Specification

## Overview

DataFormatSpec is a pipeline-based specification for parsing structured
data files (CSV, JSONL, JSON, XML) into TabularArtifact form.  It replaces
the earlier Structured Data Descriptor with a simpler, composable design:
a JSON array of operations, where each step feeds into the next.

## Goals

- **Simple pipeline model**: a list of operations, not a monolithic
  configuration object
- **Streamable**: CSV, JSONL and XML can be parsed incrementally from
  chunked library documents without holding the full file in memory
- **Composable**: read operations parse raw data; transform operations
  reshape it; future operations can extend the pipeline
- **No type coercion at parse time**: CSV and XML produce strings; JSON
  and JSONL preserve native types.  Type coercion is a separate concern

## DataFormatSpec Format

A DataFormatSpec is a JSON array of operation objects.  Each object has an
`operation` field naming the step, plus operation-specific parameters.

```json
[
  {"operation": "read-csv", "header": true, "delimiter": ","},
  {"operation": "map-fields", "mappings": [
    {"source": "dept_id", "dest": "department_id"}
  ]}
]
```

The first operation must be a read operation.  Subsequent operations
transform the tabular result of the previous step.

## Read Operations

### read-csv

Parses CSV data into tabular form.

| Parameter   | Type    | Default | Description                        |
|-------------|---------|---------|------------------------------------|
| `delimiter` | string  | `","`   | Field delimiter character          |
| `header`    | boolean | `true`  | First row contains column names    |
| `encoding`  | string  | `utf-8` | Character encoding of the input    |

When `header` is `false`, columns are named `col0`, `col1`, etc.

All values are strings.

Supports streaming from library documents.

### read-jsonl

Parses newline-delimited JSON (JSONL) where each line is a JSON object
representing one row.

| Parameter  | Type   | Default | Description                     |
|------------|--------|---------|---------------------------------|
| `encoding` | string | `utf-8` | Character encoding of the input |

Each line must be a JSON object.  Empty lines are skipped.  Column names
are the union of all keys across all rows; rows missing a key have `null`
for that column.

Native JSON types (numbers, booleans, null) are preserved.

Supports streaming from library documents.

### read-json

Parses a JSON document containing an array of objects.

| Parameter  | Type   | Default | Description                              |
|------------|--------|---------|------------------------------------------|
| `path`     | string | `""`    | Dot-separated path to the array          |
| `encoding` | string | `utf-8` | Character encoding of the input          |

The `path` navigates into a nested structure to find the array.  For
example, `$.response.data` extracts `response.data` from the parsed JSON.
A single object is treated as an array of one.

Native JSON types are preserved.

Does **not** support streaming; the full document is parsed in memory.
Suitable for smaller files.

### read-xml

Parses XML, extracting rows from repeated record elements.

| Parameter        | Type   | Required | Description                        |
|------------------|--------|----------|------------------------------------|
| `record-element` | string | yes      | Tag name of the repeating element  |
| `encoding`       | string | no       | Character encoding (default utf-8) |

Child elements become columns (text content as value).  Attributes
become columns prefixed with `@`.  Namespace prefixes are stripped from
tag names.

All values are strings.

Supports streaming from library documents via XMLPullParser.

## Transform Operations

### map-fields

Renames columns.

| Parameter  | Type  | Required | Description                    |
|------------|-------|----------|--------------------------------|
| `mappings` | array | yes      | List of source/dest pairs      |

Each mapping is `{"source": "old_name", "dest": "new_name"}`.  Columns
not listed in the mappings pass through unchanged.

## Output

Every pipeline produces a TabularArtifact:

```json
{
  "columns": [
    {"name": "department_id", "type": "string"},
    {"name": "budget", "type": "string"}
  ],
  "rows": [
    {"department_id": "D1", "budget": "50000"},
    {"department_id": "D2", "budget": "75000"}
  ]
}
```

When streaming, rows are emitted in batches of 50.  Each batch carries
the full column list so consumers can begin processing immediately.

## Input Paths

The `structured-data-parse` action accepts data via two input paths:

### Inline (TextBlobArtifact)

For small files that fit in a single message.  The raw file content is
passed as a `TextBlobArtifact` on the `data` input port.

### Library reference (DocumentReferenceArtifact)

For large files stored in the library.  A `DocumentReferenceArtifact`
with a `document-id` field is passed on the `document-id` input port.
The handler streams the document content from the library in chunks and
parses incrementally (CSV, JSONL, XML).  JSON falls back to fetching the
full content.

## Streaming Architecture

For CSV, JSONL and XML, the handler uses stateful parsers that accept
arbitrary byte chunks:

- **CSV**: buffers partial lines across chunks; parses complete lines
  with `csv.reader`
- **JSONL**: buffers partial lines; `json.loads` each complete line
- **XML**: feeds chunks to `XMLPullParser`; emits rows when record
  elements close

This allows parsing files of any size without holding the full content
in memory.  Row batches are emitted to the output port as they
accumulate, providing backpressure-friendly streaming.

## Future Extensions

The pipeline model is designed for additional operations:

- **filter-rows**: drop rows matching a predicate
- **cast-types**: coerce string columns to numeric, date, etc.
- **map-values**: transform column values (lookup tables, regex, etc.)
- **add-column**: computed columns from expressions
- **deduplicate**: remove duplicate rows

These would slot into the pipeline after a read operation, composing
freely with existing operations.

## Relationship to Structured Data Descriptor

DataFormatSpec replaces the earlier Structured Data Descriptor
(`structured-data-descriptor.md`) with a deliberately simpler design.
The descriptor had a monolithic configuration covering parsing, field
mappings, validation, transforms and output in one object.  DataFormatSpec
factors these into discrete pipeline steps, making each individually
testable and the whole specification easier to understand.

## References

- `structured-data-descriptor.md` — earlier monolithic specification
- `structured-data.md` — original structured data integration spec
- `trustgraph-flow/trustgraph/execution/action_worker/structured_data.py`
  — implementation
