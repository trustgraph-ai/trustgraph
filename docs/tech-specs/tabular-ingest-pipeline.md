---
layout: default
title: "Tabular Ingest Pipeline Technical Specification"
parent: "Tech Specs"
---

# Tabular Ingest Pipeline Technical Specification

## Overview

This specification describes the pipeline for ingesting structured data
files into TrustGraph's tabular storage (Iceberg and future backends).
The pipeline connects data parsing (DataFormatSpec) to downstream
consumers via TabularArtifact, using the action worker framework for
orchestration.

## Pipeline Stages

```
  Source File          Parse                    Consume
  ──────────    ──────────────────    ──────────────────────
  CSV / JSONL   structured-data-    iceberg-ingest /
  JSON / XML    parse action        tabular-redact /
                                    other actions
       │              │                     │
       ▼              ▼                     ▼
  TextBlobArtifact   TabularArtifact      stored rows /
  or library doc     (streamed batches)   transformed data
```

### Stage 1: Source

Data enters the system in one of two ways:

- **Inline**: small files passed as `TextBlobArtifact` directly to the
  parse action
- **Library**: large files uploaded via `tg-add-library-document`, then
  referenced by document ID.  The library handles chunked upload and
  storage in the blob store (S3/MinIO)

### Stage 2: Parse (structured-data-parse)

The `structured-data-parse` action converts raw data into
TabularArtifact using a DataFormatSpec pipeline.  See
`data-format-spec.md` for the full specification.

**Inputs:**

| Port          | Artifact Type              | Required | Description              |
|---------------|----------------------------|----------|--------------------------|
| `spec`        | `DataFormatSpec`           | yes      | Pipeline specification   |
| `data`        | `TextBlobArtifact`         | either   | Inline file content      |
| `document-id` | `DocumentReferenceArtifact`| either   | Library document reference|

One of `data` or `document-id` must be provided.

**Outputs:**

| Port   | Artifact Type    | Description                          |
|--------|------------------|--------------------------------------|
| `data` | `TabularArtifact`| Parsed rows, streamed in batches     |

### Stage 3: Consume

TabularArtifact consumers receive streamed batches and process them
independently.  Each batch carries the full column schema so consumers
need not wait for all data before starting work.

Current consumers:

- **iceberg-ingest**: writes rows to Apache Iceberg tables
- **tabular-redact**: applies redaction policies to sensitive columns

Future consumers might include:

- Embedding generation for semantic search over rows
- Aggregation and summary statistics
- Export to external systems

## TabularArtifact Format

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

- `columns`: ordered list of column definitions.  `type` is advisory;
  consumers determine how to interpret values
- `rows`: array of objects keyed by column name.  Each batch carries a
  subset of total rows

When streaming, each message carries up to 50 rows with the same
`columns` schema.  The schema may evolve across batches (e.g. JSONL
with superset keys), so consumers should handle new columns appearing.

## Invocation Examples

### Small file (inline)

```bash
echo '[{"operation": "read-csv", "header": true}]' > spec.json

tg-invoke-action structured-data-parse \
  -i spec:DataFormatSpec:spec.json \
  -T "data=$(cat departments.csv)"
```

### Large file (library)

```bash
# Upload to library
tg-add-library-document \
  --name 'Star Catalogue' \
  --identifier urn:doc:hyg42 \
  --kind text/csv \
  hyg_v42.csv

# Parse from library
tg-invoke-action structured-data-parse \
  -i spec:DataFormatSpec:spec.json \
  -i document-id:DocumentReferenceArtifact:doc-ref.json
```

Where `doc-ref.json` contains:
```json
{"document-id": "urn:doc:hyg42"}
```

## Data Flow Through the Action Framework

The parse action runs in the action worker, which communicates via the
pub/sub message bus.  For library-sourced documents:

1. Action worker receives the invocation with `document-id` and `spec`
2. Handler opens a streaming read from the librarian service via
   `iter_document_chunks` (async generator over pub/sub)
3. Each chunk is fed to the stateful parser (CSV/JSONL/XML)
4. As rows accumulate into batches, they are sent as TabularArtifact
   messages on the output port
5. Downstream consumers (e.g. Iceberg) receive and process each batch
   independently

This design means:

- **No full-file buffering**: memory usage is bounded by the chunk size
  plus one batch of rows
- **Backpressure**: the async generator pauses when the output port is
  full
- **Resumability**: if processing fails, the library document remains
  and can be re-parsed

## Security Considerations

- Document access is scoped by workspace; the handler inherits the
  invocation's user context
- The parse action does not evaluate expressions or execute code from
  the data — it only reads values
- Large file uploads go through the library's chunked upload mechanism,
  which supports abort and resume

## References

- `data-format-spec.md` — DataFormatSpec pipeline specification
- `structured-data.md` — original structured data integration spec
- `large-document-loading.md` — library chunked upload specification
- `execution-streaming.md` — action framework streaming model
