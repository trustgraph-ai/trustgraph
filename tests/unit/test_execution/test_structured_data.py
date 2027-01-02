"""
Structured data parsing: CSV, JSON and XML to TabularArtifact.

The pipeline is a list of operations. A read operation parses raw data
into a tabular form, and later operations transform it.
"""

import pytest

from trustgraph.execution.action_worker.structured_data import (
    execute_pipeline, StreamingCsvParser, StreamingJsonlParser,
    StreamingXmlParser, HandlerError,
    _build_rename_map, _rename_row, _rename_columns,
)


class TestReadCsv:

    def test_basic_csv(self):
        data = "name,age\nAlice,30\nBob,25"
        result = execute_pipeline(
            [{"operation": "read-csv", "header": True}], data,
        )
        assert result["columns"] == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]
        assert result["rows"] == [
            {"name": "Alice", "age": "30"},
            {"name": "Bob", "age": "25"},
        ]

    def test_custom_delimiter(self):
        data = "name\tage\nAlice\t30"
        result = execute_pipeline(
            [{"operation": "read-csv", "delimiter": "\t", "header": True}],
            data,
        )
        assert result["rows"] == [{"name": "Alice", "age": "30"}]

    def test_no_header(self):
        data = "Alice,30\nBob,25"
        result = execute_pipeline(
            [{"operation": "read-csv", "header": False}], data,
        )
        assert result["columns"] == [
            {"name": "col0", "type": "string"},
            {"name": "col1", "type": "string"},
        ]
        assert result["rows"] == [
            {"col0": "Alice", "col1": "30"},
            {"col0": "Bob", "col1": "25"},
        ]

    def test_empty_csv(self):
        result = execute_pipeline(
            [{"operation": "read-csv", "header": True}], "name,age",
        )
        assert result["rows"] == []
        assert len(result["columns"]) == 2

    def test_bytes_input(self):
        data = b"name,age\nAlice,30"
        result = execute_pipeline(
            [{"operation": "read-csv", "header": True}], data,
        )
        assert result["rows"] == [{"name": "Alice", "age": "30"}]


class TestReadJson:

    def test_basic_array(self):
        data = '[{"name": "Alice", "age": 30}, {"name": "Bob", "age": 25}]'
        result = execute_pipeline(
            [{"operation": "read-json"}], data,
        )
        assert result["columns"] == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]
        assert result["rows"] == [
            {"name": "Alice", "age": 30},
            {"name": "Bob", "age": 25},
        ]

    def test_nested_path(self):
        data = '{"response": {"data": [{"x": 1}, {"x": 2}]}}'
        result = execute_pipeline(
            [{"operation": "read-json", "path": "$.response.data"}], data,
        )
        assert result["rows"] == [{"x": 1}, {"x": 2}]

    def test_single_object(self):
        data = '{"name": "Alice", "age": 30}'
        result = execute_pipeline(
            [{"operation": "read-json"}], data,
        )
        assert len(result["rows"]) == 1
        assert result["rows"][0] == {"name": "Alice", "age": 30}

    def test_empty_array(self):
        result = execute_pipeline(
            [{"operation": "read-json"}], "[]",
        )
        assert result["columns"] == []
        assert result["rows"] == []

    def test_preserves_json_types(self):
        data = '[{"s": "text", "n": 42, "f": 3.14, "b": true, "x": null}]'
        result = execute_pipeline(
            [{"operation": "read-json"}], data,
        )
        row = result["rows"][0]
        assert row["s"] == "text"
        assert row["n"] == 42
        assert row["f"] == 3.14
        assert row["b"] is True
        assert row["x"] is None

    def test_invalid_json(self):
        with pytest.raises(HandlerError, match="Invalid JSON"):
            execute_pipeline([{"operation": "read-json"}], "not json")

    def test_superset_keys(self):
        data = '[{"a": 1}, {"a": 2, "b": 3}]'
        result = execute_pipeline(
            [{"operation": "read-json"}], data,
        )
        assert [c["name"] for c in result["columns"]] == ["a", "b"]
        assert result["rows"][0] == {"a": 1, "b": None}
        assert result["rows"][1] == {"a": 2, "b": 3}


class TestReadXml:

    def test_basic_xml(self):
        data = """
        <root>
            <record><name>Alice</name><age>30</age></record>
            <record><name>Bob</name><age>25</age></record>
        </root>
        """
        result = execute_pipeline(
            [{"operation": "read-xml", "record-element": "record"}], data,
        )
        assert result["columns"] == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]
        assert result["rows"] == [
            {"name": "Alice", "age": "30"},
            {"name": "Bob", "age": "25"},
        ]

    def test_attributes(self):
        data = """
        <root>
            <item id="1" status="active"><name>Alice</name></item>
            <item id="2" status="inactive"><name>Bob</name></item>
        </root>
        """
        result = execute_pipeline(
            [{"operation": "read-xml", "record-element": "item"}], data,
        )
        assert "@id" in [c["name"] for c in result["columns"]]
        assert result["rows"][0]["@id"] == "1"
        assert result["rows"][0]["name"] == "Alice"

    def test_missing_record_element(self):
        with pytest.raises(HandlerError, match="record-element"):
            execute_pipeline(
                [{"operation": "read-xml"}], "<root/>",
            )

    def test_no_matching_elements(self):
        result = execute_pipeline(
            [{"operation": "read-xml", "record-element": "missing"}],
            "<root><other/></root>",
        )
        assert result["columns"] == []
        assert result["rows"] == []

    def test_namespace_stripped(self):
        data = """
        <root xmlns:ns="http://example.com/">
            <ns:record><ns:name>Alice</ns:name></ns:record>
        </root>
        """
        result = execute_pipeline(
            [{"operation": "read-xml", "record-element": "{http://example.com/}record"}],
            data,
        )
        assert result["rows"][0]["name"] == "Alice"


class TestMapFields:

    def test_rename_columns(self):
        data = "dept_id,budget_amount\nD1,50000"
        result = execute_pipeline([
            {"operation": "read-csv", "header": True},
            {"operation": "map-fields", "mappings": [
                {"source": "dept_id", "dest": "department_id"},
                {"source": "budget_amount", "dest": "budget"},
            ]},
        ], data)
        assert [c["name"] for c in result["columns"]] == [
            "department_id", "budget",
        ]
        assert result["rows"] == [
            {"department_id": "D1", "budget": "50000"},
        ]

    def test_partial_rename(self):
        data = "a,b,c\n1,2,3"
        result = execute_pipeline([
            {"operation": "read-csv", "header": True},
            {"operation": "map-fields", "mappings": [
                {"source": "b", "dest": "beta"},
            ]},
        ], data)
        assert [c["name"] for c in result["columns"]] == ["a", "beta", "c"]

    def test_missing_mappings(self):
        with pytest.raises(HandlerError, match="mappings"):
            execute_pipeline([
                {"operation": "read-csv", "header": True},
                {"operation": "map-fields"},
            ], "a\n1")


class TestPipeline:

    def test_empty_pipeline(self):
        with pytest.raises(HandlerError, match="empty"):
            execute_pipeline([], "data")

    def test_missing_operation(self):
        with pytest.raises(HandlerError, match="missing 'operation'"):
            execute_pipeline([{"delimiter": ","}], "data")

    def test_unknown_operation(self):
        with pytest.raises(HandlerError, match="Unknown operation"):
            execute_pipeline(
                [{"operation": "read-parquet"}], "data",
            )

    def test_transform_before_read(self):
        with pytest.raises(HandlerError, match="read operation must come first"):
            execute_pipeline(
                [{"operation": "map-fields", "mappings": [
                    {"source": "a", "dest": "b"},
                ]}],
                "data",
            )

    def test_multi_step(self):
        data = '[{"dept_id": "D1", "budget": 50000}]'
        result = execute_pipeline([
            {"operation": "read-json"},
            {"operation": "map-fields", "mappings": [
                {"source": "dept_id", "dest": "department"},
            ]},
        ], data)
        assert result["rows"] == [{"department": "D1", "budget": 50000}]


class TestStreamingCsvParser:

    def test_single_chunk(self):
        parser = StreamingCsvParser({"header": True})
        rows = parser.feed("name,age\nAlice,30\nBob,25\n")
        assert parser.columns == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]
        assert rows == [
            {"name": "Alice", "age": "30"},
            {"name": "Bob", "age": "25"},
        ]

    def test_split_across_chunks(self):
        parser = StreamingCsvParser({"header": True})
        rows1 = parser.feed("name,age\nAli")
        assert rows1 == []
        rows2 = parser.feed("ce,30\nBob,25\n")
        assert rows2 == [
            {"name": "Alice", "age": "30"},
            {"name": "Bob", "age": "25"},
        ]

    def test_header_in_first_chunk(self):
        parser = StreamingCsvParser({"header": True})
        rows = parser.feed("name,age\n")
        assert rows == []
        assert parser.columns == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]

    def test_no_header(self):
        parser = StreamingCsvParser({"header": False})
        rows = parser.feed("Alice,30\nBob,25\n")
        assert parser.columns == [
            {"name": "col0", "type": "string"},
            {"name": "col1", "type": "string"},
        ]
        assert rows == [
            {"col0": "Alice", "col1": "30"},
            {"col0": "Bob", "col1": "25"},
        ]

    def test_flush_partial_line(self):
        parser = StreamingCsvParser({"header": True})
        parser.feed("name,age\nAlice,30")
        remaining = parser.flush()
        assert remaining == [{"name": "Alice", "age": "30"}]

    def test_custom_delimiter(self):
        parser = StreamingCsvParser(
            {"header": True, "delimiter": "\t"},
        )
        rows = parser.feed("name\tage\nAlice\t30\n")
        assert rows == [{"name": "Alice", "age": "30"}]

    def test_bytes_input(self):
        parser = StreamingCsvParser({"header": True})
        rows = parser.feed(b"name,age\nAlice,30\n")
        assert rows == [{"name": "Alice", "age": "30"}]

    def test_many_small_chunks(self):
        parser = StreamingCsvParser({"header": True})
        data = "name,age\nAlice,30\nBob,25\nCarol,28\n"
        all_rows = []
        for ch in data:
            all_rows.extend(parser.feed(ch))
        all_rows.extend(parser.flush())
        assert len(all_rows) == 3
        assert all_rows[0] == {"name": "Alice", "age": "30"}

    def test_empty_input(self):
        parser = StreamingCsvParser({"header": True})
        rows = parser.feed("")
        assert rows == []
        remaining = parser.flush()
        assert remaining == []
        assert parser.columns is None

    def test_crlf_line_endings(self):
        parser = StreamingCsvParser({"header": True})
        rows = parser.feed("name,age\r\nAlice,30\r\n")
        assert rows == [{"name": "Alice", "age": "30"}]


class TestRenameHelpers:

    def test_build_rename_map(self):
        pipeline = [
            {"operation": "read-csv", "header": True},
            {"operation": "map-fields", "mappings": [
                {"source": "a", "dest": "alpha"},
                {"source": "b", "dest": "beta"},
            ]},
        ]
        rename = _build_rename_map(pipeline)
        assert rename == {"a": "alpha", "b": "beta"}

    def test_build_rename_map_no_mapping(self):
        pipeline = [{"operation": "read-csv", "header": True}]
        rename = _build_rename_map(pipeline)
        assert rename == {}

    def test_rename_row(self):
        row = {"a": 1, "b": 2, "c": 3}
        rename = {"a": "alpha", "b": "beta"}
        assert _rename_row(row, rename) == {
            "alpha": 1, "beta": 2, "c": 3,
        }

    def test_rename_row_empty(self):
        row = {"a": 1}
        assert _rename_row(row, {}) == {"a": 1}

    def test_rename_columns(self):
        columns = [
            {"name": "a", "type": "string"},
            {"name": "b", "type": "string"},
        ]
        rename = {"a": "alpha"}
        result = _rename_columns(columns, rename)
        assert result == [
            {"name": "alpha", "type": "string"},
            {"name": "b", "type": "string"},
        ]


class TestReadJsonl:

    def test_basic_jsonl(self):
        data = '{"name": "Alice", "age": 30}\n{"name": "Bob", "age": 25}\n'
        result = execute_pipeline(
            [{"operation": "read-jsonl"}], data,
        )
        assert result["columns"] == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]
        assert result["rows"] == [
            {"name": "Alice", "age": 30},
            {"name": "Bob", "age": 25},
        ]

    def test_empty_lines_skipped(self):
        data = '{"a": 1}\n\n{"a": 2}\n'
        result = execute_pipeline(
            [{"operation": "read-jsonl"}], data,
        )
        assert len(result["rows"]) == 2

    def test_superset_keys(self):
        data = '{"a": 1}\n{"a": 2, "b": 3}\n'
        result = execute_pipeline(
            [{"operation": "read-jsonl"}], data,
        )
        assert [c["name"] for c in result["columns"]] == ["a", "b"]
        assert result["rows"][0] == {"a": 1, "b": None}
        assert result["rows"][1] == {"a": 2, "b": 3}

    def test_preserves_types(self):
        data = '{"s": "text", "n": 42, "b": true, "x": null}\n'
        result = execute_pipeline(
            [{"operation": "read-jsonl"}], data,
        )
        row = result["rows"][0]
        assert row["s"] == "text"
        assert row["n"] == 42
        assert row["b"] is True
        assert row["x"] is None

    def test_invalid_line(self):
        with pytest.raises(HandlerError, match="Invalid JSON on line 2"):
            execute_pipeline(
                [{"operation": "read-jsonl"}],
                '{"a": 1}\nnot json\n',
            )

    def test_non_object_line(self):
        with pytest.raises(HandlerError, match="Expected object"):
            execute_pipeline(
                [{"operation": "read-jsonl"}], '[1, 2, 3]\n',
            )

    def test_empty_input(self):
        result = execute_pipeline(
            [{"operation": "read-jsonl"}], "",
        )
        assert result["columns"] == []
        assert result["rows"] == []

    def test_bytes_input(self):
        data = b'{"name": "Alice"}\n'
        result = execute_pipeline(
            [{"operation": "read-jsonl"}], data,
        )
        assert result["rows"] == [{"name": "Alice"}]

    def test_with_map_fields(self):
        data = '{"dept_id": "D1", "budget": 50000}\n'
        result = execute_pipeline([
            {"operation": "read-jsonl"},
            {"operation": "map-fields", "mappings": [
                {"source": "dept_id", "dest": "department"},
            ]},
        ], data)
        assert result["rows"] == [{"department": "D1", "budget": 50000}]


class TestStreamingJsonlParser:

    def test_single_chunk(self):
        parser = StreamingJsonlParser({})
        rows = parser.feed('{"a": 1}\n{"b": 2}\n')
        assert rows == [{"a": 1}, {"b": 2}]
        assert parser.columns == [
            {"name": "a", "type": "string"},
            {"name": "b", "type": "string"},
        ]

    def test_split_across_chunks(self):
        parser = StreamingJsonlParser({})
        rows1 = parser.feed('{"a": 1}\n{"b":')
        assert rows1 == [{"a": 1}]
        rows2 = parser.feed(' 2}\n')
        assert rows2 == [{"b": 2}]

    def test_flush_partial(self):
        parser = StreamingJsonlParser({})
        parser.feed('{"a": 1}')
        remaining = parser.flush()
        assert remaining == [{"a": 1}]

    def test_empty(self):
        parser = StreamingJsonlParser({})
        assert parser.feed("") == []
        assert parser.flush() == []
        assert parser.columns is None

    def test_bytes_input(self):
        parser = StreamingJsonlParser({})
        rows = parser.feed(b'{"a": 1}\n')
        assert rows == [{"a": 1}]

    def test_many_small_chunks(self):
        parser = StreamingJsonlParser({})
        data = '{"a": 1}\n{"a": 2}\n{"a": 3}\n'
        all_rows = []
        for ch in data:
            all_rows.extend(parser.feed(ch))
        all_rows.extend(parser.flush())
        assert len(all_rows) == 3

    def test_superset_keys_across_chunks(self):
        parser = StreamingJsonlParser({})
        parser.feed('{"a": 1}\n')
        parser.feed('{"a": 2, "b": 3}\n')
        assert [c["name"] for c in parser.columns] == ["a", "b"]


class TestStreamingXmlParser:

    def test_single_chunk(self):
        parser = StreamingXmlParser({"record-element": "record"})
        data = (
            "<root>"
            "<record><name>Alice</name><age>30</age></record>"
            "<record><name>Bob</name><age>25</age></record>"
            "</root>"
        )
        rows = parser.feed(data)
        rows.extend(parser.flush())
        assert len(rows) == 2
        assert rows[0]["name"] == "Alice"
        assert rows[1]["name"] == "Bob"
        assert parser.columns == [
            {"name": "name", "type": "string"},
            {"name": "age", "type": "string"},
        ]

    def test_split_across_chunks(self):
        parser = StreamingXmlParser({"record-element": "item"})
        rows1 = parser.feed("<root><item><x>1</x>")
        assert rows1 == []
        rows2 = parser.feed("</item><item><x>2</x></item>")
        assert len(rows2) == 2
        assert rows2[0]["x"] == "1"
        assert rows2[1]["x"] == "2"

    def test_attributes(self):
        parser = StreamingXmlParser({"record-element": "item"})
        rows = parser.feed(
            '<root><item id="1"><name>Alice</name></item></root>'
        )
        rows.extend(parser.flush())
        assert rows[0]["@id"] == "1"
        assert rows[0]["name"] == "Alice"

    def test_namespace_stripped(self):
        parser = StreamingXmlParser({"record-element": "record"})
        data = (
            '<root xmlns:ns="http://example.com/">'
            '<ns:record><ns:name>Alice</ns:name></ns:record>'
            '</root>'
        )
        rows = parser.feed(data)
        rows.extend(parser.flush())
        assert rows[0]["name"] == "Alice"

    def test_missing_record_element(self):
        with pytest.raises(HandlerError, match="record-element"):
            StreamingXmlParser({})

    def test_no_matching_elements(self):
        parser = StreamingXmlParser({"record-element": "missing"})
        rows = parser.feed("<root><other/></root>")
        rows.extend(parser.flush())
        assert rows == []

    def test_many_small_chunks(self):
        parser = StreamingXmlParser({"record-element": "r"})
        data = "<root><r><x>1</x></r><r><x>2</x></r></root>"
        all_rows = []
        for ch in data:
            all_rows.extend(parser.feed(ch))
        all_rows.extend(parser.flush())
        assert len(all_rows) == 2
