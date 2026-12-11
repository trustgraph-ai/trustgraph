"""
Tests for ExtractionHandler — streaming ActionHandler that processes
each input immediately, calls parameterized extraction service,
returns graph (JSON-LD), entity_contexts, and provenance (JSON-LD).
"""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock

from trustgraph.execution.action_worker.extraction import ExtractionHandler
from trustgraph.execution.action_worker.invocation import Invocation
from trustgraph.execution.action_worker.common import HandlerError


class FakeTerm:
    """Schema Term compatible with term_to_dict."""
    def __init__(self, type, iri="", value="", language="", datatype=""):
        self.type = type
        self.iri = iri
        self.value = value
        self.language = language
        self.datatype = datatype
        self.triple = None
        self.id = ""


def IriTerm(iri):
    return FakeTerm(type="i", iri=iri)


def LiteralTerm(value):
    return FakeTerm(type="l", value=value)


class FakeTriple:
    def __init__(self, s, p, o, g=None):
        self.s = s
        self.p = p
        self.o = o
        self.g = g


class FakeEntityContext:
    def __init__(self, entity, context, chunk_id=None):
        self.entity = entity
        self.context = context
        self.chunk_id = chunk_id


class FakeExtractionResult:
    def __init__(self, triples=None, entity_contexts=None,
                 provenance_triples=None):
        self.triples = triples or []
        self.entity_contexts = entity_contexts or []
        self.provenance_triples = provenance_triples or []


def make_invocation(handler, sender=None, result=None):

    if result is None:
        result = FakeExtractionResult(
            triples=[
                FakeTriple(
                    IriTerm("http://ex.org/a"),
                    IriTerm("http://ex.org/rel"),
                    LiteralTerm("hello"),
                ),
            ],
            entity_contexts=[
                FakeEntityContext(
                    IriTerm("http://ex.org/a"),
                    "some context",
                    chunk_id="chunk-1",
                ),
            ],
            provenance_triples=[
                FakeTriple(
                    IriTerm("http://ex.org/a"),
                    IriTerm("http://ex.org/source"),
                    LiteralTerm("doc-1"),
                ),
            ],
        )

    async def fake_extract(text="", document_id="", timeout=300):
        return result

    extractor_client = MagicMock()
    extractor_client.extract = AsyncMock(side_effect=fake_extract)

    def flow_fn(name):
        if name == handler.flow_name:
            return extractor_client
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


def make_failing_invocation(handler, error):
    extractor_client = MagicMock()
    extractor_client.extract = AsyncMock(side_effect=error)

    def flow_fn(name):
        if name == handler.flow_name:
            return extractor_client
        raise ValueError(f"Unknown flow: {name}")

    return Invocation(
        run_id="run-1",
        step_id="step-1",
        user_context=None,
        input_ports=handler.inputs,
        output_ports=handler.outputs,
        sender=AsyncMock(),
        flow=flow_fn,
    )


class TestExtractionHandler:

    def test_has_expected_ports(self):
        h = ExtractionHandler("extract-definitions-request")
        assert "text" in h.inputs
        assert "document-id" in h.inputs
        assert "extraction" in h.outputs

    def test_stores_flow_name(self):
        h = ExtractionHandler("extract-relationships-request")
        assert h.flow_name == "extract-relationships-request"

    @pytest.mark.asyncio
    async def test_basic_extraction_from_text(self):
        h = ExtractionHandler("extract-definitions-request")
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "text", {"text": "some text to extract"}, True,
        )

        calls = sender.call_args_list
        non_final = [c for c in calls if not c[0][0].is_final]
        assert len(non_final) == 1

        arts = json.loads(non_final[0][0][0].artifacts)
        artifact = arts["extraction"]["artifact"]

        graph = artifact["graph"]
        assert len(graph) >= 1
        node = next(n for n in graph if n.get("@id") == "http://ex.org/a")
        vals = node["http://ex.org/rel"]
        assert any(v.get("@value") == "hello" for v in vals)

        assert len(artifact["entity_contexts"]) == 1
        assert artifact["entity_contexts"][0]["context"] == "some context"
        assert artifact["entity_contexts"][0]["chunk_id"] == "chunk-1"

        provenance = artifact["provenance"]
        assert len(provenance) >= 1

    @pytest.mark.asyncio
    async def test_text_only(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_invocation(h)

        await h.on_input(
            inv, "text", {"text": "some text"}, False,
        )

        extractor = inv.flow(h.flow_name)
        call_kwargs = extractor.extract.call_args[1]
        assert call_kwargs["text"] == "some text"
        assert call_kwargs["document_id"] == ""

    @pytest.mark.asyncio
    async def test_document_id_only(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_invocation(h)

        await h.on_input(
            inv, "document-id", {"document-id": "urn:doc:1"}, False,
        )

        extractor = inv.flow(h.flow_name)
        call_kwargs = extractor.extract.call_args[1]
        assert call_kwargs["text"] == ""
        assert call_kwargs["document_id"] == "urn:doc:1"

    @pytest.mark.asyncio
    async def test_none_artifact_is_skipped(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_invocation(h)

        await h.on_input(inv, "text", None, True)

        extractor = inv.flow(h.flow_name)
        extractor.extract.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_text_is_skipped(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_invocation(h)

        await h.on_input(inv, "text", {"text": ""}, True)

        extractor = inv.flow(h.flow_name)
        extractor.extract.assert_not_called()

    @pytest.mark.asyncio
    async def test_timeout_wraps_in_handler_error(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_failing_invocation(
            h, TimeoutError("timed out"),
        )

        with pytest.raises(HandlerError, match="timed out"):
            await h.on_input(
                inv, "text", {"text": "some text"}, True,
            )

    @pytest.mark.asyncio
    async def test_extraction_failure_wraps_in_handler_error(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_failing_invocation(
            h, RuntimeError("service down"),
        )

        with pytest.raises(HandlerError, match="Extraction failed"):
            await h.on_input(
                inv, "text", {"text": "some text"}, True,
            )

    @pytest.mark.asyncio
    async def test_entity_context_without_chunk_id(self):
        h = ExtractionHandler("extract-definitions-request")
        sender = AsyncMock()

        result = FakeExtractionResult(
            triples=[
                FakeTriple(
                    IriTerm("http://ex.org/a"),
                    IriTerm("http://ex.org/rel"),
                    LiteralTerm("hello"),
                ),
            ],
            entity_contexts=[
                FakeEntityContext(
                    IriTerm("http://ex.org/a"),
                    "some context",
                    chunk_id=None,
                ),
            ],
        )
        inv = make_invocation(h, sender=sender, result=result)

        await h.on_input(
            inv, "text", {"text": "some text"}, True,
        )

        non_final = [
            c for c in sender.call_args_list
            if not c[0][0].is_final
        ]
        arts = json.loads(non_final[0][0][0].artifacts)
        ec = arts["extraction"]["artifact"]["entity_contexts"][0]
        assert "chunk_id" not in ec

    @pytest.mark.asyncio
    async def test_uses_parameterized_flow_name(self):
        h = ExtractionHandler("extract-ontology-request")
        inv = make_invocation(h)

        await h.on_input(
            inv, "text", {"text": "some text"}, True,
        )

        extractor = inv.flow("extract-ontology-request")
        extractor.extract.assert_called_once()

    @pytest.mark.asyncio
    async def test_on_timeout_is_noop(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_invocation(h)
        await h.on_timeout(inv)

    @pytest.mark.asyncio
    async def test_on_inputs_complete_closes_port(self):
        h = ExtractionHandler("extract-definitions-request")
        inv = make_invocation(h, sender=AsyncMock())

        await h.on_input(
            inv, "text", {"text": "some text"}, True,
        )
        await h.on_inputs_complete(inv)

        assert inv.all_outputs_closed is True

    @pytest.mark.asyncio
    async def test_multiple_inputs_produce_multiple_outputs(self):
        h = ExtractionHandler("extract-definitions-request")
        sender = AsyncMock()
        inv = make_invocation(h, sender=sender)

        await h.on_input(
            inv, "document-id", {"document-id": "urn:chunk:1"}, False,
        )
        await h.on_input(
            inv, "document-id", {"document-id": "urn:chunk:2"}, False,
        )

        extractor = inv.flow(h.flow_name)
        assert extractor.extract.call_count == 2

        non_final = [
            c for c in sender.call_args_list
            if not c[0][0].is_final
        ]
        assert len(non_final) == 2
