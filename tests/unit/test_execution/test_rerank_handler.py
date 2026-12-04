"""
Tests for RerankHandler — buffers streamed inputs, serializes items
to text, sends to reranker service, and reorders by ranked result.
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.transform import RerankHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


class FakeRankResult:
    def __init__(self, document_id):
        self.document_id = document_id


def make_invocation(handler, sender=None, service_mock=None):

    def flow_fn(name):
        if service_mock and name == "reranker-request":
            return service_mock
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports=handler.outputs,
        sender=sender or AsyncMock(),
        flow=flow_fn,
    )


def make_subgraph(triples):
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


def make_entity_list(entities):
    return {
        "entities": [
            {"entity": e, "rdf_type": [], "attributes": {}}
            for e in entities
        ],
    }


def make_keywords(keywords):
    return {"keywords": keywords}


class TestRerankHandler:

    def test_has_expected_ports(self):
        h = RerankHandler()
        assert "query" in h.inputs
        assert "data" in h.inputs
        assert "top-k" in h.inputs
        assert "data" in h.outputs

    @pytest.mark.asyncio
    async def test_basic_rerank_subgraph(self):
        h = RerankHandler()
        sender = AsyncMock()

        reranker = MagicMock()
        reranker.rerank = AsyncMock(return_value=[
            FakeRankResult("1"), FakeRankResult("0"),
        ])

        inv = make_invocation(h, sender=sender, service_mock=reranker)

        data = make_subgraph([
            ("http://ex.org/a", "http://ex.org/p", "first"),
            ("http://ex.org/b", "http://ex.org/p", "second"),
        ])

        await h.on_input(inv, "query", {"text": "find second"}, True)
        await h.on_input(inv, "data", data, True)
        await h.on_inputs_complete(inv)

        reranker.rerank.assert_awaited_once()
        call_kwargs = reranker.rerank.call_args[1]
        assert call_kwargs["limit"] == 10

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "data" in arts:
                    artifact = arts["data"]["artifact"]
                    if artifact and artifact.get("triples"):
                        triples = artifact["triples"]
                        assert len(triples) == 2
                        assert triples[0]["o"]["value"] == "second"
                        assert triples[1]["o"]["value"] == "first"
                        return

        pytest.fail("No reranked output found")

    @pytest.mark.asyncio
    async def test_rerank_entity_list(self):
        h = RerankHandler()
        sender = AsyncMock()

        reranker = MagicMock()
        reranker.rerank = AsyncMock(return_value=[
            FakeRankResult("1"), FakeRankResult("0"),
        ])

        inv = make_invocation(h, sender=sender, service_mock=reranker)

        data = make_entity_list(["alpha", "beta"])

        await h.on_input(inv, "query", {"text": "beta"}, True)
        await h.on_input(inv, "data", data, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "data" in arts:
                    artifact = arts["data"]["artifact"]
                    if artifact and artifact.get("entities"):
                        entities = artifact["entities"]
                        assert entities[0]["entity"] == "beta"
                        assert entities[1]["entity"] == "alpha"
                        return

        pytest.fail("No reranked output found")

    @pytest.mark.asyncio
    async def test_rerank_keywords(self):
        h = RerankHandler()
        sender = AsyncMock()

        reranker = MagicMock()
        reranker.rerank = AsyncMock(return_value=[
            FakeRankResult("2"), FakeRankResult("0"), FakeRankResult("1"),
        ])

        inv = make_invocation(h, sender=sender, service_mock=reranker)

        data = make_keywords(["apple", "banana", "cherry"])

        await h.on_input(inv, "query", {"text": "cherry"}, True)
        await h.on_input(inv, "data", data, True)
        await h.on_inputs_complete(inv)

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "data" in arts:
                    artifact = arts["data"]["artifact"]
                    if artifact and artifact.get("keywords"):
                        assert artifact["keywords"][0] == "cherry"
                        return

        pytest.fail("No reranked output found")

    @pytest.mark.asyncio
    async def test_top_k_parameter(self):
        h = RerankHandler()
        sender = AsyncMock()

        reranker = MagicMock()
        reranker.rerank = AsyncMock(return_value=[
            FakeRankResult("0"),
        ])

        inv = make_invocation(h, sender=sender, service_mock=reranker)

        data = make_subgraph([
            ("http://ex.org/a", "http://ex.org/p", "one"),
            ("http://ex.org/b", "http://ex.org/p", "two"),
        ])

        await h.on_input(inv, "query", {"text": "find"}, True)
        await h.on_input(inv, "data", data, True)
        await h.on_input(inv, "top-k", {"text": "1"}, True)
        await h.on_inputs_complete(inv)

        call_kwargs = reranker.rerank.call_args[1]
        assert call_kwargs["limit"] == 1

        for c in sender.call_args_list:
            resp = c[0][0]
            if resp.artifacts:
                arts = json.loads(resp.artifacts)
                if "data" in arts:
                    artifact = arts["data"]["artifact"]
                    if artifact and artifact.get("triples"):
                        assert len(artifact["triples"]) == 1
                        return

        pytest.fail("No reranked output found")

    @pytest.mark.asyncio
    async def test_empty_items_returns_as_is(self):
        h = RerankHandler()
        sender = AsyncMock()

        reranker = MagicMock()
        reranker.rerank = AsyncMock()

        inv = make_invocation(h, sender=sender, service_mock=reranker)

        data = make_subgraph([])

        await h.on_input(inv, "query", {"text": "find"}, True)
        await h.on_input(inv, "data", data, True)
        await h.on_inputs_complete(inv)

        reranker.rerank.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_merges_streamed_data_chunks(self):
        h = RerankHandler()
        sender = AsyncMock()

        reranker = MagicMock()
        reranker.rerank = AsyncMock(return_value=[
            FakeRankResult("0"), FakeRankResult("1"),
        ])

        inv = make_invocation(h, sender=sender, service_mock=reranker)

        chunk1 = make_subgraph([
            ("http://ex.org/a", "http://ex.org/p", "one"),
        ])
        chunk2 = make_subgraph([
            ("http://ex.org/b", "http://ex.org/p", "two"),
        ])

        await h.on_input(inv, "query", {"text": "find"}, True)
        await h.on_input(inv, "data", chunk1, False)
        await h.on_input(inv, "data", chunk2, True)
        await h.on_inputs_complete(inv)

        call_kwargs = reranker.rerank.call_args[1]
        assert len(call_kwargs["documents"]) == 2

    @pytest.mark.asyncio
    async def test_missing_query_raises(self):
        h = RerankHandler()

        reranker = MagicMock()
        inv = make_invocation(h, service_mock=reranker)

        data = make_subgraph([
            ("http://ex.org/a", "http://ex.org/p", "one"),
        ])
        await h.on_input(inv, "data", data, True)

        with pytest.raises(HandlerError, match="query"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_missing_data_raises(self):
        h = RerankHandler()

        reranker = MagicMock()
        inv = make_invocation(h, service_mock=reranker)

        await h.on_input(inv, "query", {"text": "find"}, True)

        with pytest.raises(HandlerError, match="data"):
            await h.on_inputs_complete(inv)

    @pytest.mark.asyncio
    async def test_all_outputs_closed(self):
        h = RerankHandler()

        reranker = MagicMock()
        reranker.rerank = AsyncMock(return_value=[
            FakeRankResult("0"),
        ])

        inv = make_invocation(h, sender=AsyncMock(), service_mock=reranker)

        data = make_subgraph([
            ("http://ex.org/a", "http://ex.org/p", "one"),
        ])

        await h.on_input(inv, "query", {"text": "find"}, True)
        await h.on_input(inv, "data", data, True)
        await h.on_inputs_complete(inv)

        assert inv.all_outputs_closed is True
