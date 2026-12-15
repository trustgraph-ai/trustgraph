"""
Tests for QueryFormulationHandler, QuerySpecJoinHandler, and
QuerySpecSummariseHandler — all BufferingActionHandler subclasses.
"""

import json
import pytest
from unittest.mock import AsyncMock

from trustgraph.execution.action_worker.query_formulation import (
    QueryFormulationHandler,
)
from trustgraph.execution.action_worker.query_spec_join import (
    QuerySpecJoinHandler,
)
from trustgraph.execution.action_worker.query_spec_summarise import (
    QuerySpecSummariseHandler,
)
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


def make_invocation(handler, sender=None, flow_name=None,
                    service_mock=None):

    def flow_fn(name):
        if service_mock and name == flow_name:
            return service_mock
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports={**handler.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )


def make_invocation_no_flow(handler, sender=None):
    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports={**handler.outputs, "explain": {"artifact-type": "SubgraphArtifact"}},
        sender=sender or AsyncMock(),
        flow=lambda name: None,
    )


def get_output_artifact(sender, port_name):
    for c in sender.call_args_list:
        resp = c[0][0]
        if resp.artifacts:
            arts = json.loads(resp.artifacts)
            if port_name in arts:
                return arts[port_name]["artifact"]
    return None


class TestQueryFormulationHandler:

    def test_has_expected_ports(self):
        h = QueryFormulationHandler()
        assert "question" in h.inputs
        assert "schema-name" in h.inputs
        assert "query-spec" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_formulation(self):
        h = QueryFormulationHandler()
        sender = AsyncMock()

        result_spec = {
            "type": "select",
            "table": "orders",
            "columns": ["id", "total"],
        }

        service = AsyncMock()
        service.formulate = AsyncMock(
            return_value=json.dumps(result_spec),
        )

        inv = make_invocation(
            h, sender=sender,
            flow_name="query-formulation-request",
            service_mock=service,
        )

        await h.on_input(
            inv, "question", {"text": "Show all orders"}, True,
        )
        await h.on_input(
            inv, "schema-name", {"text": "ecommerce"}, True,
        )
        await h.on_inputs_complete(inv)

        service.formulate.assert_awaited_once()
        call_kwargs = service.formulate.call_args[1]
        assert call_kwargs["question"] == "Show all orders"
        assert call_kwargs["schema_name"] == "ecommerce"

        artifact = get_output_artifact(sender, "query-spec")
        assert artifact is not None
        assert artifact["table"] == "orders"
        assert artifact["type"] == "select"

    @pytest.mark.asyncio
    async def test_missing_question_raises(self):
        h = QueryFormulationHandler()
        inv = make_invocation_no_flow(h)

        await h.on_input(
            inv, "schema-name", {"text": "ecommerce"}, True,
        )

        with pytest.raises(HandlerError, match="question"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_schema_name_raises(self):
        h = QueryFormulationHandler()
        inv = make_invocation_no_flow(h)

        await h.on_input(
            inv, "question", {"text": "Show all orders"}, True,
        )

        with pytest.raises(HandlerError, match="schema-name"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = QueryFormulationHandler()
        sender = AsyncMock()

        service = AsyncMock()
        service.formulate = AsyncMock(
            return_value='{"type": "select"}',
        )
        inv = make_invocation(
            h, sender=sender,
            flow_name="query-formulation-request",
            service_mock=service,
        )

        await h.on_input(
            inv, "question", {"text": "q"}, True,
        )
        await h.on_input(
            inv, "schema-name", {"text": "s"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("query-spec", False) is True


class TestQuerySpecJoinHandler:

    def _make_select_spec(self, table_name, fields, columns):
        return {
            "type": "select",
            "schema": {
                "name": table_name,
                "fields": fields,
            },
            "columns": columns,
        }

    def test_has_expected_ports(self):
        h = QuerySpecJoinHandler()
        assert "left" in h.inputs
        assert "right" in h.inputs
        assert "query-spec" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_join(self):
        h = QuerySpecJoinHandler()
        sender = AsyncMock()
        inv = make_invocation_no_flow(h, sender=sender)

        left = self._make_select_spec(
            "orders",
            [
                {"name": "id"},
                {"name": "customer_id",
                 "foreign_key": {"customers": "id"}},
                {"name": "total"},
            ],
            ["id", "total"],
        )
        right = self._make_select_spec(
            "customers",
            [
                {"name": "id"},
                {"name": "name"},
            ],
            ["id", "name"],
        )

        await h.on_input(inv, "left", left, True)
        await h.on_input(inv, "right", right, True)
        await h.on_inputs_complete(inv)

        artifact = get_output_artifact(sender, "query-spec")
        assert artifact is not None
        assert artifact["type"] == "join"
        assert artifact["version"] == "1"
        assert artifact["on"][0]["left_column"] == "customer_id"
        assert artifact["on"][0]["right_column"] == "id"

    @pytest.mark.asyncio
    async def test_ensure_column_adds_join_key(self):
        h = QuerySpecJoinHandler()
        sender = AsyncMock()
        inv = make_invocation_no_flow(h, sender=sender)

        left = self._make_select_spec(
            "orders",
            [
                {"name": "id"},
                {"name": "customer_id",
                 "foreign_key": {"customers": "id"}},
                {"name": "total"},
            ],
            ["id", "total"],
        )
        right = self._make_select_spec(
            "customers",
            [
                {"name": "id"},
                {"name": "name"},
            ],
            ["name"],
        )

        await h.on_input(inv, "left", left, True)
        await h.on_input(inv, "right", right, True)
        await h.on_inputs_complete(inv)

        artifact = get_output_artifact(sender, "query-spec")
        assert "customer_id" in artifact["left"]["columns"]
        assert "id" in artifact["right"]["columns"]

    @pytest.mark.asyncio
    async def test_missing_left_raises(self):
        h = QuerySpecJoinHandler()
        inv = make_invocation_no_flow(h)

        right = self._make_select_spec(
            "customers",
            [{"name": "id"}],
            ["id"],
        )
        await h.on_input(inv, "right", right, True)

        with pytest.raises(HandlerError, match="left"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_right_raises(self):
        h = QuerySpecJoinHandler()
        inv = make_invocation_no_flow(h)

        left = self._make_select_spec(
            "orders",
            [{"name": "id"}],
            ["id"],
        )
        await h.on_input(inv, "left", left, True)

        with pytest.raises(HandlerError, match="right"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_no_foreign_key_raises(self):
        h = QuerySpecJoinHandler()
        inv = make_invocation_no_flow(h)

        left = self._make_select_spec(
            "orders",
            [{"name": "id"}, {"name": "total"}],
            ["id", "total"],
        )
        right = self._make_select_spec(
            "customers",
            [{"name": "id"}, {"name": "name"}],
            ["id", "name"],
        )

        await h.on_input(inv, "left", left, True)
        await h.on_input(inv, "right", right, True)

        with pytest.raises(HandlerError, match="foreign key"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_timeout_cleans_buffer(self):
        h = QuerySpecJoinHandler()
        inv = make_invocation_no_flow(h)

        left = self._make_select_spec(
            "orders", [{"name": "id"}], ["id"],
        )
        await h.on_input(inv, "left", left, True)

        key = (inv.run_id, inv.step_id)
        assert key in h._buffers

        await h.on_timeout(inv)
        assert key not in h._buffers

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = QuerySpecJoinHandler()
        sender = AsyncMock()
        inv = make_invocation_no_flow(h, sender=sender)

        left = self._make_select_spec(
            "orders",
            [
                {"name": "id"},
                {"name": "customer_id",
                 "foreign_key": {"customers": "id"}},
            ],
            ["id", "customer_id"],
        )
        right = self._make_select_spec(
            "customers",
            [{"name": "id"}, {"name": "name"}],
            ["id", "name"],
        )

        await h.on_input(inv, "left", left, True)
        await h.on_input(inv, "right", right, True)
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("query-spec", False) is True


class TestQuerySpecSummariseHandler:

    def test_has_expected_ports(self):
        h = QuerySpecSummariseHandler()
        assert "query-spec" in h.inputs
        assert "goal" in h.inputs
        assert "query-spec" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_summarise(self):
        h = QuerySpecSummariseHandler()
        sender = AsyncMock()

        input_spec = {
            "type": "select",
            "table": "orders",
            "columns": ["id", "total", "region"],
        }

        result_spec = {
            "type": "select",
            "table": "orders",
            "columns": ["region"],
            "group_by": ["region"],
            "aggregations": [{"column": "total", "function": "sum"}],
        }

        service = AsyncMock()
        service.summarise = AsyncMock(
            return_value=json.dumps(result_spec),
        )

        inv = make_invocation(
            h, sender=sender,
            flow_name="query-formulation-request",
            service_mock=service,
        )

        await h.on_input(inv, "query-spec", input_spec, True)
        await h.on_input(
            inv, "goal", {"text": "Total sales by region"}, True,
        )
        await h.on_inputs_complete(inv)

        service.summarise.assert_awaited_once()
        call_kwargs = service.summarise.call_args[1]
        assert json.loads(call_kwargs["query_spec"]) == input_spec
        assert call_kwargs["goal"] == "Total sales by region"

        artifact = get_output_artifact(sender, "query-spec")
        assert artifact is not None
        assert artifact["group_by"] == ["region"]
        assert len(artifact["aggregations"]) == 1

    @pytest.mark.asyncio
    async def test_missing_query_spec_raises(self):
        h = QuerySpecSummariseHandler()
        inv = make_invocation_no_flow(h)

        await h.on_input(
            inv, "goal", {"text": "summarise"}, True,
        )

        with pytest.raises(HandlerError, match="query-spec"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_goal_raises(self):
        h = QuerySpecSummariseHandler()
        inv = make_invocation_no_flow(h)

        spec = {"type": "select", "table": "t"}
        await h.on_input(inv, "query-spec", spec, True)

        with pytest.raises(HandlerError, match="goal"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = QuerySpecSummariseHandler()
        sender = AsyncMock()

        service = AsyncMock()
        service.summarise = AsyncMock(
            return_value='{"type": "select"}',
        )
        inv = make_invocation(
            h, sender=sender,
            flow_name="query-formulation-request",
            service_mock=service,
        )

        spec = {"type": "select", "table": "t"}
        await h.on_input(inv, "query-spec", spec, True)
        await h.on_input(
            inv, "goal", {"text": "g"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv._output_closed.get("query-spec", False) is True
