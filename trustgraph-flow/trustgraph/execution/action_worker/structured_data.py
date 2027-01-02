
import csv
import io
import json
import logging
import time
import xml.etree.ElementTree as ET

from . common import BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)

BATCH_SIZE = 50


def _read_csv(data, step):
    delimiter = step.get("delimiter", ",")
    has_header = step.get("header", True)
    encoding = step.get("encoding", "utf-8")

    if isinstance(data, bytes):
        data = data.decode(encoding)

    reader = csv.reader(io.StringIO(data), delimiter=delimiter)
    rows_iter = iter(reader)

    if has_header:
        try:
            header = next(rows_iter)
        except StopIteration:
            return {"columns": [], "rows": []}
    else:
        first = next(rows_iter, None)
        if first is None:
            return {"columns": [], "rows": []}
        header = [f"col{i}" for i in range(len(first))]
        rows_iter = iter([first] + list(rows_iter))

    columns = [{"name": name, "type": "string"} for name in header]
    rows = [dict(zip(header, row)) for row in rows_iter]

    return {"columns": columns, "rows": rows}


def _resolve_json_path(data, path):
    if not path:
        return data
    parts = path.lstrip("$").lstrip(".").split(".")
    for part in parts:
        if not part:
            continue
        if isinstance(data, dict):
            data = data[part]
        else:
            raise HandlerError(
                f"Cannot traverse path '{path}': "
                f"expected object, got {type(data).__name__}"
            )
    return data


def _read_json(data, step):
    encoding = step.get("encoding", "utf-8")

    if isinstance(data, bytes):
        data = data.decode(encoding)

    try:
        parsed = json.loads(data)
    except json.JSONDecodeError as e:
        raise HandlerError(f"Invalid JSON: {e}")

    path = step.get("path", "")
    records = _resolve_json_path(parsed, path)

    if isinstance(records, dict):
        records = [records]

    if not isinstance(records, list):
        raise HandlerError(
            f"Expected an array of records, got {type(records).__name__}"
        )

    if not records:
        return {"columns": [], "rows": []}

    all_keys = []
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise HandlerError(
                f"Expected record objects, got {type(record).__name__}"
            )
        for key in record:
            if key not in seen:
                seen.add(key)
                all_keys.append(key)

    columns = [{"name": key, "type": "string"} for key in all_keys]
    rows = [
        {key: record.get(key) for key in all_keys}
        for record in records
    ]

    return {"columns": columns, "rows": rows}


def _read_jsonl(data, step):
    encoding = step.get("encoding", "utf-8")

    if isinstance(data, bytes):
        data = data.decode(encoding)

    all_keys = []
    seen = set()
    rows = []

    for line_num, line in enumerate(data.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as e:
            raise HandlerError(f"Invalid JSON on line {line_num}: {e}")

        if not isinstance(record, dict):
            raise HandlerError(
                f"Expected object on line {line_num}, "
                f"got {type(record).__name__}"
            )

        for key in record:
            if key not in seen:
                seen.add(key)
                all_keys.append(key)
        rows.append(record)

    columns = [{"name": key, "type": "string"} for key in all_keys]
    rows = [
        {key: record.get(key) for key in all_keys}
        for record in rows
    ]

    return {"columns": columns, "rows": rows}


def _read_xml(data, step):
    encoding = step.get("encoding", "utf-8")
    record_element = step.get("record-element")

    if not record_element:
        raise HandlerError("read-xml requires 'record-element'")

    if isinstance(data, bytes):
        data = data.decode(encoding)

    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise HandlerError(f"Invalid XML: {e}")

    elements = root.findall(f".//{record_element}")

    if not elements:
        return {"columns": [], "rows": []}

    all_keys = []
    seen = set()
    for elem in elements:
        for child in elem:
            tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
            if tag not in seen:
                seen.add(tag)
                all_keys.append(tag)
        for attr in elem.attrib:
            key = f"@{attr}"
            if key not in seen:
                seen.add(key)
                all_keys.append(key)

    columns = [{"name": key, "type": "string"} for key in all_keys]
    rows = []
    for elem in elements:
        row = {}
        for child in elem:
            tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
            row[tag] = child.text or ""
        for attr, val in elem.attrib.items():
            row[f"@{attr}"] = val
        rows.append({key: row.get(key, "") for key in all_keys})

    return {"columns": columns, "rows": rows}


def _map_fields(tabular, step):
    mappings = step.get("mappings", [])

    if not mappings:
        raise HandlerError("map-fields requires 'mappings'")

    rename = {}
    for m in mappings:
        source = m.get("source", "")
        dest = m.get("dest", "")
        if not source or not dest:
            raise HandlerError(
                "Each mapping requires 'source' and 'dest'"
            )
        rename[source] = dest

    columns = []
    for col in tabular["columns"]:
        name = col["name"]
        if name in rename:
            columns.append({**col, "name": rename[name]})
        else:
            columns.append(col)

    rows = []
    for row in tabular["rows"]:
        new_row = {}
        for key, val in row.items():
            new_row[rename.get(key, key)] = val
        rows.append(new_row)

    return {"columns": columns, "rows": rows}


def _apply_post_read_steps(tabular, pipeline):
    for i, step in enumerate(pipeline):
        op = step.get("operation", "")
        if op in READ_OPERATIONS:
            continue
        if op == "map-fields":
            tabular = _map_fields(tabular, step)
        else:
            raise HandlerError(f"Unknown operation: {op}")
    return tabular


def _build_rename_map(pipeline):
    for step in pipeline:
        if step.get("operation") == "map-fields":
            rename = {}
            for m in step.get("mappings", []):
                source = m.get("source", "")
                dest = m.get("dest", "")
                if not source or not dest:
                    raise HandlerError(
                        "Each mapping requires 'source' and 'dest'"
                    )
                rename[source] = dest
            return rename
    return {}


def _rename_row(row, rename):
    if not rename:
        return row
    return {rename.get(k, k): v for k, v in row.items()}


def _rename_columns(columns, rename):
    if not rename:
        return columns
    return [
        {**col, "name": rename.get(col["name"], col["name"])}
        for col in columns
    ]


OPERATIONS = {
    "read-csv": _read_csv,
    "read-json": _read_json,
    "read-jsonl": _read_jsonl,
    "read-xml": _read_xml,
    "map-fields": _map_fields,
}

READ_OPERATIONS = {"read-csv", "read-json", "read-jsonl", "read-xml"}


def execute_pipeline(pipeline, raw_data):
    if not pipeline:
        raise HandlerError("DataFormatSpec pipeline is empty")

    if not isinstance(pipeline, list):
        raise HandlerError("DataFormatSpec must be a list of operations")

    result = None

    for i, step in enumerate(pipeline):
        op = step.get("operation", "")
        if not op:
            raise HandlerError(f"Step {i} missing 'operation'")

        handler = OPERATIONS.get(op)
        if handler is None:
            raise HandlerError(f"Unknown operation: {op}")

        if op in READ_OPERATIONS:
            result = handler(raw_data, step)
        elif result is None:
            raise HandlerError(
                f"Step {i} ({op}) has no input: "
                f"a read operation must come first"
            )
        else:
            result = handler(result, step)

    if result is None:
        raise HandlerError("Pipeline produced no output")

    return result


class StreamingCsvParser:

    def __init__(self, step):
        self.delimiter = step.get("delimiter", ",")
        self.has_header = step.get("header", True)
        self.encoding = step.get("encoding", "utf-8")
        self.header = None
        self.columns = None
        self.partial_line = ""
        self.first_row_seen = False

    def feed(self, chunk):
        if isinstance(chunk, bytes):
            chunk = chunk.decode(self.encoding)

        text = self.partial_line + chunk
        lines = text.split("\n")
        self.partial_line = lines.pop()

        rows = []
        for line in lines:
            line = line.rstrip("\r")
            if not line:
                continue

            parsed = next(csv.reader([line], delimiter=self.delimiter))

            if not self.first_row_seen:
                self.first_row_seen = True
                if self.has_header:
                    self.header = parsed
                    self.columns = [
                        {"name": name, "type": "string"}
                        for name in self.header
                    ]
                    continue
                else:
                    self.header = [
                        f"col{i}" for i in range(len(parsed))
                    ]
                    self.columns = [
                        {"name": name, "type": "string"}
                        for name in self.header
                    ]

            rows.append(dict(zip(self.header, parsed)))

        return rows

    def flush(self):
        if not self.partial_line:
            return []
        line = self.partial_line.rstrip("\r")
        self.partial_line = ""
        if not line:
            return []

        parsed = next(csv.reader([line], delimiter=self.delimiter))

        if not self.first_row_seen:
            self.first_row_seen = True
            if self.has_header:
                self.header = parsed
                self.columns = [
                    {"name": name, "type": "string"}
                    for name in self.header
                ]
                return []
            else:
                self.header = [
                    f"col{i}" for i in range(len(parsed))
                ]
                self.columns = [
                    {"name": name, "type": "string"}
                    for name in self.header
                ]

        return [dict(zip(self.header, parsed))]


class StreamingJsonlParser:

    def __init__(self, step):
        self.encoding = step.get("encoding", "utf-8")
        self.columns = None
        self.partial_line = ""
        self._all_keys = []
        self._seen = set()

    def _update_columns(self, record):
        changed = False
        for key in record:
            if key not in self._seen:
                self._seen.add(key)
                self._all_keys.append(key)
                changed = True
        if changed:
            self.columns = [
                {"name": key, "type": "string"}
                for key in self._all_keys
            ]

    def feed(self, chunk):
        if isinstance(chunk, bytes):
            chunk = chunk.decode(self.encoding)

        text = self.partial_line + chunk
        lines = text.split("\n")
        self.partial_line = lines.pop()

        rows = []
        for line in lines:
            line = line.rstrip("\r").strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            self._update_columns(record)
            rows.append(record)

        return rows

    def flush(self):
        if not self.partial_line:
            return []
        line = self.partial_line.rstrip("\r").strip()
        self.partial_line = ""
        if not line:
            return []
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            return []
        if not isinstance(record, dict):
            return []
        self._update_columns(record)
        return [record]


class StreamingXmlParser:

    def __init__(self, step):
        self.encoding = step.get("encoding", "utf-8")
        self.record_element = step.get("record-element")
        if not self.record_element:
            raise HandlerError("read-xml requires 'record-element'")
        self.columns = None
        self._all_keys = []
        self._seen = set()
        self._parser = ET.XMLPullParser(["end"])

    def _strip_ns(self, tag):
        return tag.split("}")[-1] if "}" in tag else tag

    def _update_columns(self, keys):
        changed = False
        for key in keys:
            if key not in self._seen:
                self._seen.add(key)
                self._all_keys.append(key)
                changed = True
        if changed:
            self.columns = [
                {"name": key, "type": "string"}
                for key in self._all_keys
            ]

    def _extract_row(self, elem):
        keys = []
        row = {}
        for child in elem:
            tag = self._strip_ns(child.tag)
            if tag not in row:
                keys.append(tag)
            row[tag] = child.text or ""
        for attr, val in elem.attrib.items():
            key = f"@{attr}"
            if key not in row:
                keys.append(key)
            row[key] = val
        self._update_columns(keys)
        return row

    def _matches_record(self, tag):
        if tag == self.record_element:
            return True
        return self._strip_ns(tag) == self.record_element

    def feed(self, chunk):
        if isinstance(chunk, bytes):
            chunk = chunk.decode(self.encoding)
        self._parser.feed(chunk)

        rows = []
        for event, elem in self._parser.read_events():
            if event == "end" and self._matches_record(elem.tag):
                rows.append(self._extract_row(elem))
                elem.clear()

        return rows

    def flush(self):
        self._parser.close()
        rows = []
        for event, elem in self._parser.read_events():
            if event == "end" and self._matches_record(elem.tag):
                rows.append(self._extract_row(elem))
                elem.clear()
        return rows


STREAMING_OPERATIONS = {"read-csv", "read-jsonl", "read-xml"}


class StructuredDataHandler(BufferingActionHandler):

    inputs = {
        "spec": {"artifact-type": "DataFormatSpec"},
        "data": {"artifact-type": "TextBlobArtifact", "optional": True},
        "document-id": {
            "artifact-type": "DocumentReferenceArtifact", "optional": True,
        },
    }
    outputs = {
        "data": {"artifact-type": "TabularArtifact"},
    }

    async def process(self, invocation, inputs):

        if "spec" not in inputs:
            raise HandlerError(
                "structured-data-parse requires a 'spec' input"
            )
        if "data" not in inputs and "document-id" not in inputs:
            raise HandlerError(
                "structured-data-parse requires a 'data' or "
                "'document-id' input"
            )

        pipeline = inputs["spec"][0]
        if isinstance(pipeline, dict) and "text" in pipeline:
            try:
                pipeline = json.loads(pipeline["text"])
            except json.JSONDecodeError as e:
                raise HandlerError(f"Invalid DataFormatSpec JSON: {e}")

        if not pipeline or not isinstance(pipeline, list):
            raise HandlerError("DataFormatSpec must be a non-empty list")

        first_op = pipeline[0].get("operation", "")

        if "document-id" in inputs and first_op in STREAMING_OPERATIONS:
            await self._process_streaming(
                invocation, inputs, pipeline,
            )
        else:
            await self._process_batch(invocation, inputs, pipeline)

    async def _process_batch(self, invocation, inputs, pipeline):

        if "document-id" in inputs:
            document_id = inputs["document-id"][0].get("document-id")
            if not document_id:
                raise HandlerError(
                    "document-id input missing 'document-id' field"
                )
            try:
                raw_data = (
                    await invocation.flow.librarian.fetch_document_text(
                        document_id=document_id,
                    )
                )
            except RuntimeError as e:
                raise HandlerError(
                    f"Failed to fetch document {document_id}: {e}"
                )
        else:
            raw_data = inputs["data"][0].get("text", "")

        t0 = time.monotonic()
        tabular = execute_pipeline(pipeline, raw_data)
        duration_ms = int((time.monotonic() - t0) * 1000)

        row_count = len(tabular.get("rows", []))
        col_count = len(tabular.get("columns", []))

        logger.info(
            f"Structured data parse: {col_count} columns, "
            f"{row_count} rows in {duration_ms}ms"
        )

        await self._send_provenance(
            invocation, duration_ms, row_count, col_count,
        )

        rows = tabular["rows"]
        columns = tabular["columns"]
        for i in range(0, len(rows), BATCH_SIZE):
            batch = rows[i:i + BATCH_SIZE]
            await invocation.send("data", {
                "columns": columns,
                "rows": batch,
            })

        await invocation.close("data")

    def _make_streaming_parser(self, operation, step):
        if operation == "read-csv":
            return StreamingCsvParser(step)
        elif operation == "read-jsonl":
            return StreamingJsonlParser(step)
        elif operation == "read-xml":
            return StreamingXmlParser(step)
        raise HandlerError(f"No streaming parser for {operation}")

    async def _process_streaming(
        self, invocation, inputs, pipeline,
    ):
        document_id = inputs["document-id"][0].get("document-id")
        if not document_id:
            raise HandlerError(
                "document-id input missing 'document-id' field"
            )

        read_step = pipeline[0]
        operation = read_step.get("operation", "")
        rename = _build_rename_map(pipeline)

        parser = self._make_streaming_parser(operation, read_step)

        t0 = time.monotonic()
        total_rows = 0
        batch = []
        columns_sent = False

        try:
            async for chunk in (
                invocation.flow.librarian.iter_document_chunks(
                    document_id=document_id,
                )
            ):
                rows = parser.feed(chunk)

                for row in rows:
                    batch.append(_rename_row(row, rename))

                    if len(batch) >= BATCH_SIZE:
                        columns = _rename_columns(
                            parser.columns, rename,
                        )
                        await invocation.send("data", {
                            "columns": columns,
                            "rows": batch,
                        })
                        total_rows += len(batch)
                        columns_sent = True
                        batch = []

        except RuntimeError as e:
            raise HandlerError(
                f"Failed to stream document {document_id}: {e}"
            )

        remaining = parser.flush()
        for row in remaining:
            batch.append(_rename_row(row, rename))

        if batch:
            columns = _rename_columns(parser.columns, rename)
            await invocation.send("data", {
                "columns": columns,
                "rows": batch,
            })
            total_rows += len(batch)
            columns_sent = True

        if not columns_sent:
            columns = _rename_columns(
                parser.columns or [], rename,
            )
            await invocation.send("data", {
                "columns": columns,
                "rows": [],
            })

        duration_ms = int((time.monotonic() - t0) * 1000)
        col_count = len(parser.columns or [])

        logger.info(
            f"Structured data parse (streaming): {col_count} columns, "
            f"{total_rows} rows in {duration_ms}ms"
        )

        await self._send_provenance(
            invocation, duration_ms, total_rows, col_count,
        )

        await invocation.close("data")

    async def _send_provenance(
        self, invocation, duration_ms, row_count, col_count,
    ):
        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/structured-data-parse",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/StructuredDataParse",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Structured Data Parse"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/rowCount": [
                {"@value": str(row_count)},
            ],
            "https://trustgraph.ai/ns/columnCount": [
                {"@value": str(col_count)},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send_explain({"graph": [node]})
