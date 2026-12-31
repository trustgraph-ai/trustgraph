"""
Unit tests for CSV header handling in tg-load-structured-data.

The descriptor spec documents ``format.options.has_header``; a value of
``false`` must cause the first CSV row to be treated as data, not as
column names.
"""

import json
import os
import tempfile
from unittest.mock import MagicMock, patch

import pytest

from trustgraph.cli.load_structured_data import (
    _auto_discover_schema,
    _auto_generate_descriptor,
    _parse_data_by_format,
    load_structured_data,
)


HEADERLESS_CSV = "John Smith,john@email.com,35\nJane Doe,jane@email.com,28\n"
HEADER_CSV = "name,email,age\n" + HEADERLESS_CSV


def _csv_format(options):
    return {"type": "csv", "encoding": "utf-8", "options": options}


class TestCsvHeaderOption:

    def test_has_header_false_keeps_first_row_as_data(self):
        records = _parse_data_by_format(
            HEADERLESS_CSV, _csv_format({"has_header": False})
        )

        assert records == [
            {"field_1": "John Smith", "field_2": "john@email.com", "field_3": "35"},
            {"field_1": "Jane Doe", "field_2": "jane@email.com", "field_3": "28"},
        ]

    def test_header_false_legacy_key_keeps_first_row_as_data(self):
        records = _parse_data_by_format(
            HEADERLESS_CSV, _csv_format({"header": False})
        )

        assert len(records) == 2
        assert records[0]["field_1"] == "John Smith"

    def test_has_header_false_single_row(self):
        records = _parse_data_by_format(
            "John Smith,john@email.com,35\n",
            _csv_format({"has_header": False}),
        )

        assert records == [
            {"field_1": "John Smith", "field_2": "john@email.com", "field_3": "35"},
        ]

    def test_has_header_false_respects_sample_size(self):
        records = _parse_data_by_format(
            HEADERLESS_CSV, _csv_format({"has_header": False}), sample_size=1
        )

        assert len(records) == 1
        assert records[0]["field_1"] == "John Smith"

    @pytest.mark.parametrize("options", [
        {},
        {"has_header": True},
        {"header": True},
    ])
    def test_header_row_used_as_field_names(self, options):
        records = _parse_data_by_format(HEADER_CSV, _csv_format(options))

        assert records == [
            {"name": "John Smith", "email": "john@email.com", "age": "35"},
            {"name": "Jane Doe", "email": "jane@email.com", "age": "28"},
        ]

    def test_parse_only_headerless_csv_end_to_end(self):
        descriptor = {
            "version": "1.0",
            "format": _csv_format({"has_header": False, "delimiter": ","}),
            "mappings": [
                {"source_field": "field_1", "target_field": "name"},
                {"source_field": "field_2", "target_field": "email"},
            ],
            "output": {"schema_name": "customer"},
        }

        with tempfile.TemporaryDirectory() as tmp:
            input_file = os.path.join(tmp, "input.csv")
            descriptor_file = os.path.join(tmp, "descriptor.json")
            output_file = os.path.join(tmp, "output.json")

            with open(input_file, "w", encoding="utf-8") as f:
                f.write(HEADERLESS_CSV)
            with open(descriptor_file, "w", encoding="utf-8") as f:
                json.dump(descriptor, f)

            load_structured_data(
                api_url="http://localhost:8888/",
                input_file=input_file,
                descriptor_file=descriptor_file,
                parse_only=True,
                output_file=output_file,
            )

            with open(output_file, encoding="utf-8") as f:
                output = json.load(f)

        assert [r["values"] for r in output] == [
            {"name": "John Smith", "email": "john@email.com"},
            {"name": "Jane Doe", "email": "jane@email.com"},
        ]


@pytest.mark.parametrize("format_type, data", [
    ("csv", "name,email\nJohn Smith,john@email.com\n"),
    ("json", '[{"name": "John Smith", "email": "john@email.com"}]'),
])
def test_input_with_byte_order_mark(format_type, data):
    descriptor = {
        "version": "1.0",
        "format": {"type": format_type, "encoding": "utf-8"},
        "mappings": [
            {"source_field": "name", "target_field": "name"},
            {"source_field": "email", "target_field": "email"},
        ],
        "output": {"schema_name": "customer"},
    }

    with tempfile.TemporaryDirectory() as tmp:
        input_file = os.path.join(tmp, "input")
        descriptor_file = os.path.join(tmp, "descriptor.json")
        output_file = os.path.join(tmp, "output.json")

        with open(input_file, "w", encoding="utf-8-sig") as f:
            f.write(data)
        with open(descriptor_file, "w", encoding="utf-8") as f:
            json.dump(descriptor, f)

        load_structured_data(
            api_url="http://localhost:8888/",
            input_file=input_file,
            descriptor_file=descriptor_file,
            parse_only=True,
            output_file=output_file,
        )

        with open(output_file, encoding="utf-8") as f:
            output = json.load(f)

    assert [r["values"] for r in output] == [
        {"name": "John Smith", "email": "john@email.com"},
    ]


@pytest.mark.parametrize("read_sample, variable", [
    (_auto_discover_schema, "question"),
    (_auto_generate_descriptor, "sample"),
])
def test_prompt_sample_without_byte_order_mark(tmp_path, read_sample, variable):
    input_file = tmp_path / "input.csv"
    input_file.write_text(HEADER_CSV, encoding="utf-8-sig")

    with patch("trustgraph.api.Api") as api:
        config = api.return_value.config.return_value
        config.list.return_value = ["customer"]
        config.get.return_value = [MagicMock(value="{}")]
        prompt = api.return_value.flow.return_value.id.return_value.prompt
        prompt.return_value = {"schema": "customer"}

        args = ["http://localhost:8888/", str(input_file)]
        if read_sample is _auto_generate_descriptor:
            args.append("customer")
        read_sample(*args, 500, "default", MagicMock())

    assert prompt.call_args.kwargs["variables"][variable] == HEADER_CSV
