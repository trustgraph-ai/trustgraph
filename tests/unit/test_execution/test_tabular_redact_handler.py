"""
Tests for TabularRedactHandler — buffers streamed tabular inputs,
applies strip/mask redaction, and streams redacted rows in batches.
"""

import json
import pytest
from unittest.mock import AsyncMock

from trustgraph.execution.action_worker.transform import TabularRedactHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


EXPLAIN_PORT = {"artifact-type": "SubgraphArtifact"}


def make_invocation(handler, sender=None):
    outputs = dict(handler.outputs)
    if "explain" not in outputs:
        outputs["explain"] = EXPLAIN_PORT
    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports=outputs,
        sender=sender or AsyncMock(),
        flow=lambda name: None,
    )


def make_tabular(columns, rows):
    return {
        "columns": [{"name": c, "type": "string"} for c in columns],
        "rows": rows,
    }


class TestTabularRedactHandler:

    def test_has_expected_ports(self):
        h = TabularRedactHandler()
        assert "data" in h.inputs
        assert "columns" in h.inputs
        assert "method" in h.inputs
        assert "data" in h.outputs

    @pytest.mark.asyncio
    async def test_strip_mode(self):
        h = TabularRedactHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["name", "ssn", "age"],
            [
                {"name": "Alice", "ssn": "123-45-6789", "age": "30"},
                {"name": "Bob", "ssn": "987-65-4321", "age": "25"},
            ],
        )

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "ssn"}, True)
        await h.on_input(inv, "method", {"text": "strip"}, True)
        await h.on_inputs_complete(inv)

        all_rows = []
        columns = None
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "data" not in arts:
                    continue
                artifact = arts["data"]["artifact"]
                if artifact:
                    columns = artifact["columns"]
                    all_rows.extend(artifact["rows"])

        assert len(all_rows) == 2
        assert "ssn" not in all_rows[0]
        assert "ssn" not in all_rows[1]
        assert all_rows[0]["name"] == "Alice"
        assert all_rows[1]["age"] == "25"

        col_names = [c["name"] for c in columns]
        assert "ssn" not in col_names
        assert "name" in col_names
        assert "age" in col_names

    @pytest.mark.asyncio
    async def test_mask_mode(self):
        h = TabularRedactHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["name", "ssn"],
            [{"name": "Alice", "ssn": "123-45-6789"}],
        )

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "ssn"}, True)
        await h.on_input(inv, "method", {"text": "mask"}, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    row = artifact["rows"][0]
                    assert row["ssn"] == "***"
                    assert row["name"] == "Alice"
                    return

        pytest.fail("No redacted rows found")

    @pytest.mark.asyncio
    async def test_default_method_is_strip(self):
        h = TabularRedactHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["name", "secret"],
            [{"name": "Alice", "secret": "hidden"}],
        )

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "secret"}, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    assert "secret" not in artifact["rows"][0]
                    return

        pytest.fail("No redacted rows found")

    @pytest.mark.asyncio
    async def test_multiple_columns_redacted(self):
        h = TabularRedactHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["name", "ssn", "dob"],
            [{"name": "Alice", "ssn": "123", "dob": "1990-01-01"}],
        )

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "ssn,dob"}, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    row = artifact["rows"][0]
                    assert "ssn" not in row
                    assert "dob" not in row
                    assert row["name"] == "Alice"
                    return

        pytest.fail("No redacted rows found")

    @pytest.mark.asyncio
    async def test_merges_streamed_tabular_chunks(self):
        h = TabularRedactHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        chunk1 = make_tabular(
            ["name", "secret"],
            [{"name": "Alice", "secret": "a"}],
        )
        chunk2 = {
            "columns": [{"name": "name", "type": "string"},
                        {"name": "secret", "type": "string"}],
            "rows": [{"name": "Bob", "secret": "b"}],
        }

        await h.on_input(inv, "data", chunk1, False)
        await h.on_input(inv, "data", chunk2, True)
        await h.on_input(inv, "columns", {"text": "secret"}, True)
        await h.on_inputs_complete(inv)

        all_rows = []
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "data" not in arts:
                    continue
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    all_rows.extend(artifact["rows"])

        assert len(all_rows) == 2
        assert "secret" not in all_rows[0]
        assert "secret" not in all_rows[1]

    @pytest.mark.asyncio
    async def test_streams_rows_in_batches(self):
        h = TabularRedactHandler()
        h.BATCH_SIZE = 2
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["name", "v"],
            [
                {"name": "a", "v": "1"},
                {"name": "b", "v": "2"},
                {"name": "c", "v": "3"},
            ],
        )

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "v"}, True)
        await h.on_inputs_complete(inv)

        data_calls = [
            c for c in sender.call_args_list
            if c[0][0].artifacts
            and '"explain"' not in c[0][0].artifacts
        ]

        assert len(data_calls) == 2
        assert inv._output_closed.get("data", False) is True

        first_rows = json.loads(
            data_calls[0][0][0].artifacts
        )["data"]["artifact"]["rows"]
        assert len(first_rows) == 2

        last_rows = json.loads(
            data_calls[1][0][0].artifacts
        )["data"]["artifact"]["rows"]
        assert len(last_rows) == 1

    @pytest.mark.asyncio
    async def test_missing_data_raises(self):
        h = TabularRedactHandler()
        inv = make_invocation(h)

        await h.on_input(inv, "columns", {"text": "ssn"}, True)

        with pytest.raises(HandlerError, match="data"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_columns_raises(self):
        h = TabularRedactHandler()
        inv = make_invocation(h)

        tabular = make_tabular(["name"], [{"name": "Alice"}])
        await h.on_input(inv, "data", tabular, True)

        with pytest.raises(HandlerError, match="columns"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_unknown_method_raises(self):
        h = TabularRedactHandler()
        inv = make_invocation(h)

        tabular = make_tabular(
            ["name", "ssn"],
            [{"name": "Alice", "ssn": "123-45-6789"}],
        )
        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "ssn"}, True)
        await h.on_input(inv, "method", {"text": "redact"}, True)

        with pytest.raises(HandlerError, match="method"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_unknown_method_does_not_emit_rows(self):
        h = TabularRedactHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["name", "ssn"],
            [{"name": "Alice", "ssn": "123-45-6789"}],
        )
        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "ssn"}, True)
        await h.on_input(inv, "method", {"text": "redact"}, True)

        with pytest.raises(HandlerError):
            await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    pytest.fail(
                        f"unredacted rows were emitted: {artifact['rows']}"
                    )

    @pytest.mark.asyncio
    async def test_method_is_case_sensitive(self):
        h = TabularRedactHandler()
        inv = make_invocation(h)

        tabular = make_tabular(["name", "ssn"], [{"name": "A", "ssn": "1"}])
        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "ssn"}, True)
        await h.on_input(inv, "method", {"text": "MASK"}, True)

        with pytest.raises(HandlerError, match="method"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = TabularRedactHandler()
        inv = make_invocation(h)

        tabular = make_tabular(["name"], [{"name": "x"}])
        await h.on_input(inv, "data", tabular, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = TabularRedactHandler()
        inv = make_invocation(h, sender=AsyncMock())

        tabular = make_tabular(["name", "x"], [{"name": "a", "x": "1"}])

        await h.on_input(inv, "data", tabular, True)
        await h.on_input(inv, "columns", {"text": "x"}, True)
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("data", False) is True
