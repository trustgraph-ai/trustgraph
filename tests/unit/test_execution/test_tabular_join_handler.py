"""
Tests for TabularJoinHandler — buffers streamed tabular and graph
inputs, joins them, and streams enriched rows in batches.
"""

import json
import pytest
from unittest.mock import AsyncMock

from trustgraph.execution.action_worker.transform import TabularJoinHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None):
    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports=handler.outputs,
        sender=sender or AsyncMock(),
        flow=lambda name: None,
    )


def make_tabular(columns, rows):
    return {
        "columns": [{"name": c, "type": "string"} for c in columns],
        "rows": rows,
    }


def make_graph(triples):
    return {
        "triples": [
            {
                "s": {"type": "iri", "iri": s},
                "p": {"type": "iri", "iri": p},
                "o": {"type": "literal", "value": o},
            }
            for s, p, o in triples
        ],
    }


class TestTabularJoinHandler:

    def test_has_expected_ports(self):
        h = TabularJoinHandler()
        assert "tabular" in h.inputs
        assert "graph" in h.inputs
        assert "join-key" in h.inputs
        assert "data" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_join(self):
        h = TabularJoinHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["id", "name"],
            [
                {"id": "http://ex.org/a", "name": "Alice"},
                {"id": "http://ex.org/b", "name": "Bob"},
            ],
        )
        graph = make_graph([
            ("http://ex.org/a", "http://ex.org/ns#age", "30"),
            ("http://ex.org/b", "http://ex.org/ns#age", "25"),
        ])

        await h.on_input(inv, "tabular", tabular, True)
        await h.on_input(inv, "graph", graph, True)
        await h.on_inputs_complete(inv)

        all_rows = []
        columns = None
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact:
                    columns = artifact["columns"]
                    all_rows.extend(artifact["rows"])

        assert len(all_rows) == 2
        assert all_rows[0]["age"] == "30"
        assert all_rows[1]["age"] == "25"

        col_names = [c["name"] for c in columns]
        assert "age" in col_names

    @pytest.mark.asyncio
    async def test_custom_join_key(self):
        h = TabularJoinHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["uri", "label"],
            [{"uri": "http://ex.org/x", "label": "X"}],
        )
        graph = make_graph([
            ("http://ex.org/x", "http://ex.org/ns#score", "99"),
        ])

        await h.on_input(inv, "tabular", tabular, True)
        await h.on_input(inv, "graph", graph, True)
        await h.on_input(inv, "join-key", {"text": "uri"}, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    assert artifact["rows"][0]["score"] == "99"
                    return

        pytest.fail("No enriched rows found")

    @pytest.mark.asyncio
    async def test_merges_streamed_tabular_chunks(self):
        h = TabularJoinHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        chunk1 = make_tabular(
            ["id", "v"],
            [{"id": "http://ex.org/a", "v": "1"}],
        )
        chunk2 = {
            "columns": [{"name": "id", "type": "string"},
                        {"name": "v", "type": "string"}],
            "rows": [{"id": "http://ex.org/b", "v": "2"}],
        }
        graph = make_graph([
            ("http://ex.org/a", "http://ex.org/ns#tag", "t1"),
        ])

        await h.on_input(inv, "tabular", chunk1, False)
        await h.on_input(inv, "tabular", chunk2, True)
        await h.on_input(inv, "graph", graph, True)
        await h.on_inputs_complete(inv)

        all_rows = []
        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    all_rows.extend(artifact["rows"])

        assert len(all_rows) == 2
        assert all_rows[0].get("tag") == "t1"
        assert "tag" not in all_rows[1]

    @pytest.mark.asyncio
    async def test_merges_streamed_graph_chunks(self):
        h = TabularJoinHandler()
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["id"],
            [{"id": "http://ex.org/a"}],
        )
        graph1 = make_graph([
            ("http://ex.org/a", "http://ex.org/ns#x", "1"),
        ])
        graph2 = make_graph([
            ("http://ex.org/a", "http://ex.org/ns#y", "2"),
        ])

        await h.on_input(inv, "tabular", tabular, True)
        await h.on_input(inv, "graph", graph1, False)
        await h.on_input(inv, "graph", graph2, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                artifact = arts["data"]["artifact"]
                if artifact and artifact.get("rows"):
                    row = artifact["rows"][0]
                    assert row["x"] == "1"
                    assert row["y"] == "2"
                    return

        pytest.fail("No enriched rows found")

    @pytest.mark.asyncio
    async def test_streams_rows_in_batches(self):
        h = TabularJoinHandler()
        h.BATCH_SIZE = 2
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        tabular = make_tabular(
            ["id"],
            [
                {"id": "http://ex.org/a"},
                {"id": "http://ex.org/b"},
                {"id": "http://ex.org/c"},
            ],
        )
        graph = make_graph([])

        await h.on_input(inv, "tabular", tabular, True)
        await h.on_input(inv, "graph", graph, True)
        await h.on_inputs_complete(inv)

        calls = sender.call_args_list
        non_final = [c for c in calls if not c[0][0].is_final]
        final = [c for c in calls if c[0][0].is_final]

        assert len(non_final) == 1
        assert len(final) == 1

        first_rows = json.loads(
            non_final[0][0][0].artifacts
        )["data"]["artifact"]["rows"]
        assert len(first_rows) == 2

        last_rows = json.loads(
            final[0][0][0].artifacts
        )["data"]["artifact"]["rows"]
        assert len(last_rows) == 1

    @pytest.mark.asyncio
    async def test_missing_tabular_raises(self):
        h = TabularJoinHandler()
        inv = make_invocation(h)

        graph = make_graph([])
        await h.on_input(inv, "graph", graph, True)

        with pytest.raises(HandlerError, match="tabular"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_graph_raises(self):
        h = TabularJoinHandler()
        inv = make_invocation(h)

        tabular = make_tabular(["id"], [])
        await h.on_input(inv, "tabular", tabular, True)

        with pytest.raises(HandlerError, match="graph"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = TabularJoinHandler()
        inv = make_invocation(h)

        tabular = make_tabular(["id"], [{"id": "x"}])
        await h.on_input(inv, "tabular", tabular, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = TabularJoinHandler()
        inv = make_invocation(h, sender=AsyncMock())

        tabular = make_tabular(["id"], [{"id": "x"}])
        graph = make_graph([])

        await h.on_input(inv, "tabular", tabular, True)
        await h.on_input(inv, "graph", graph, True)
        await h.on_inputs_complete(inv)

        assert inv.all_outputs_closed is True
