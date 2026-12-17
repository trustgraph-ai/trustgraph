"""
Unit tests for MultiHopRag schema, base client spec, and message translators.
"""

import pytest
from unittest.mock import AsyncMock

from trustgraph.schema import (
    MultiHopRagQuery,
    MultiHopRagResponse,
    Error,
    Triple,
    Term,
    IRI,
    LITERAL,
)
from trustgraph.base import MultiHopRagClientSpec
from trustgraph.base.multihop_rag_client import MultiHopRagClient
from trustgraph.messaging import TranslatorRegistry
from trustgraph.messaging.translators import (
    MultiHopRagRequestTranslator,
    MultiHopRagResponseTranslator,
)


class TestMultiHopRagRequestTranslator:

    def test_registry_returns_multihop_translators(self):
        req_t = TranslatorRegistry.get_request_translator("multihop-rag")
        resp_t = TranslatorRegistry.get_response_translator("multihop-rag")

        assert isinstance(req_t, MultiHopRagRequestTranslator)
        assert isinstance(resp_t, MultiHopRagResponseTranslator)

    def test_decode_defaults(self):
        translator = MultiHopRagRequestTranslator()
        obj = translator.decode({"query": "How do docs A and B relate?"})

        assert isinstance(obj, MultiHopRagQuery)
        assert obj.query == "How do docs A and B relate?"
        assert obj.collection == "default"
        assert obj.doc_limit == 0
        assert obj.fetch_limit == 0
        assert obj.max_hops == 0
        assert obj.total_doc_limit == 0
        assert obj.streaming is False

    def test_decode_and_encode_roundtrip(self):
        translator = MultiHopRagRequestTranslator()
        wire = {
            "query": "Cross-document query",
            "collection": "legal",
            "doc-limit": 12,
            "fetch-limit": 36,
            "max-hops": 3,
            "total-doc-limit": 25,
            "streaming": True,
        }

        decoded = translator.decode(wire)
        assert decoded == MultiHopRagQuery(
            query="Cross-document query",
            collection="legal",
            doc_limit=12,
            fetch_limit=36,
            max_hops=3,
            total_doc_limit=25,
            streaming=True,
        )
        assert translator.encode(decoded) == wire

    @pytest.mark.parametrize(
        "bad_payload,match",
        [
            ("not-a-dict", "JSON object"),
            ({}, "query"),
            ({"query": "   "}, "query"),
            ({"query": 123}, "query"),
            ({"query": "ok", "collection": 42}, "collection"),
            ({"query": "ok", "streaming": "yes"}, "streaming"),
            ({"query": "ok", "doc-limit": -1}, "doc-limit"),
            ({"query": "ok", "doc-limit": True}, "doc-limit"),
            ({"query": "ok", "fetch-limit": "10"}, "fetch-limit"),
            ({"query": "ok", "max-hops": -2}, "max-hops"),
            ({"query": "ok", "max-hops": True}, "max-hops"),
            ({"query": "ok", "max-hops": "2"}, "max-hops"),
            ({"query": "ok", "max-hops": 2.5}, "max-hops"),
            ({"query": "ok", "total-doc-limit": False}, "total-doc-limit"),
        ],
    )
    def test_decode_rejects_invalid_inputs(self, bad_payload, match):
        translator = MultiHopRagRequestTranslator()
        with pytest.raises(ValueError, match=match):
            translator.decode(bad_payload)

    @pytest.mark.parametrize("payload,expected_collection", [
        ({"query": "ok"}, "default"),
        ({"query": "ok", "collection": None}, "default"),
        ({"query": "ok", "collection": ""}, "default"),
        ({"query": "ok", "collection": "   "}, "default"),
        ({"query": "ok", "collection": "legal"}, "legal"),
        ({"query": "ok", "collection": "  legal  "}, "legal"),
    ])
    def test_decode_normalizes_collection(self, payload, expected_collection):
        translator = MultiHopRagRequestTranslator()
        obj = translator.decode(payload)
        assert obj.collection == expected_collection

    @pytest.mark.parametrize("bad_collection", [123, True, ["default"], {"c": 1}])
    def test_decode_rejects_non_string_collection(self, bad_collection):
        translator = MultiHopRagRequestTranslator()
        with pytest.raises(ValueError, match="collection"):
            translator.decode({"query": "ok", "collection": bad_collection})


class TestMultiHopRagResponseTranslator:

    def test_encode_preserves_empty_string_and_zero_tokens(self):
        translator = MultiHopRagResponseTranslator()
        resp = MultiHopRagResponse(
            response="",
            message_type="chunk",
            end_of_stream=True,
            end_of_session=True,
            in_token=0,
            out_token=0,
            model="gpt-test",
        )

        encoded, is_final = translator.encode_with_completion(resp)

        assert is_final is True
        assert encoded["response"] == ""
        assert encoded["message_type"] == "chunk"
        assert encoded["end_of_stream"] is True
        assert encoded["end_of_session"] is True
        assert encoded["in_token"] == 0
        assert encoded["out_token"] == 0
        assert encoded["model"] == "gpt-test"

    def test_encode_explain_triples(self):
        translator = MultiHopRagResponseTranslator()
        triple = Triple(
            s=Term(type=IRI, iri="urn:trustgraph:question:1"),
            p=Term(type=IRI, iri="https://trustgraph.ai/ns/query"),
            o=Term(type=LITERAL, value="hello"),
            g="urn:graph:retrieval",
        )
        resp = MultiHopRagResponse(
            response=None,
            message_type="explain",
            explain_id="urn:trustgraph:question:1",
            explain_graph="urn:graph:retrieval",
            explain_triples=[triple],
            end_of_stream=False,
            end_of_session=False,
        )

        encoded, is_final = translator.encode_with_completion(resp)

        assert is_final is False
        assert "response" not in encoded
        assert encoded["message_type"] == "explain"
        assert encoded["explain_id"] == "urn:trustgraph:question:1"
        assert encoded["explain_graph"] == "urn:graph:retrieval"
        assert len(encoded["explain_triples"]) == 1

    def test_encode_error_with_empty_message_is_not_dropped(self):
        translator = MultiHopRagResponseTranslator()
        resp = MultiHopRagResponse(
            response=None,
            error=Error(type="multihop-rag-error", message=""),
            end_of_stream=False,
            end_of_session=False,
        )

        encoded, is_final = translator.encode_with_completion(resp)

        assert is_final is True
        assert encoded["error"] == {
            "type": "multihop-rag-error",
            "message": "multihop-rag-error",
        }


class TestMultiHopRagClientSpec:

    def test_spec_binds_expected_schemas(self):
        spec = MultiHopRagClientSpec(
            request_name="multihop-rag-request",
            response_name="multihop-rag-response",
            optional=True,
        )
        assert spec.request_name == "multihop-rag-request"
        assert spec.response_name == "multihop-rag-response"
        assert spec.request_schema is MultiHopRagQuery
        assert spec.response_schema is MultiHopRagResponse
        assert spec.impl is MultiHopRagClient
        assert spec.optional is True

    @pytest.mark.asyncio
    async def test_client_accumulates_chunks_and_propagates_errors(self):
        client = MultiHopRagClient()

        async def fake_request(req, timeout=600, recipient=None):
            assert isinstance(req, MultiHopRagQuery)
            assert req.query == "test"
            assert req.doc_limit == 7
            assert req.max_hops == 1
            assert await recipient(
                MultiHopRagResponse(response="Part 1 ", message_type="chunk", end_of_session=False)
            ) is False
            assert await recipient(
                MultiHopRagResponse(response="Part 2", message_type="chunk", end_of_stream=True, end_of_session=False)
            ) is False
            assert await recipient(
                MultiHopRagResponse(response=None, message_type="end", end_of_session=True)
            ) is True

        client.request = fake_request
        result = await client.rag(query="test", doc_limit=7, max_hops=1)
        assert result == "Part 1 Part 2"

        async def multihop_request(req, timeout=600, recipient=None):
            assert req.max_hops == 3
            await recipient(
                MultiHopRagResponse(
                    response="Multi-hop response",
                    message_type="chunk",
                    end_of_stream=True,
                    end_of_session=True,
                )
            )

        client.request = multihop_request
        assert await client.rag(query="test", max_hops=3) == "Multi-hop response"

        async def failing_request(req, timeout=600, recipient=None):
            await recipient(
                MultiHopRagResponse(
                    error=Error(type="multihop-rag-error", message="boom"),
                    end_of_session=True,
                )
            )

        client.request = failing_request
        with pytest.raises(RuntimeError, match="boom"):
            await client.rag(query="test")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs,match",
        [
            ({"query": ""}, "query"),
            ({"query": "   "}, "query"),
            ({"query": None}, "query"),
            ({"query": 123}, "query"),
            ({"query": "ok", "collection": 42}, "collection"),
            ({"query": "ok", "collection": True}, "collection"),
            ({"query": "ok", "collection": ["default"]}, "collection"),
            ({"query": "ok", "doc_limit": -1}, "doc_limit"),
            ({"query": "ok", "doc_limit": True}, "doc_limit"),
            ({"query": "ok", "doc_limit": "5"}, "doc_limit"),
            ({"query": "ok", "fetch_limit": -1}, "fetch_limit"),
            ({"query": "ok", "fetch_limit": False}, "fetch_limit"),
            ({"query": "ok", "max_hops": -1}, "max_hops"),
            ({"query": "ok", "max_hops": True}, "max_hops"),
            ({"query": "ok", "max_hops": "2"}, "max_hops"),
            ({"query": "ok", "max_hops": 2.5}, "max_hops"),
            ({"query": "ok", "total_doc_limit": -1}, "total_doc_limit"),
            ({"query": "ok", "total_doc_limit": True}, "total_doc_limit"),
        ],
    )
    async def test_client_rejects_invalid_inputs_before_request(self, kwargs, match):
        client = MultiHopRagClient()
        client.request = AsyncMock()

        with pytest.raises(ValueError, match=match):
            await client.rag(**kwargs)

        client.request.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw_collection,expected", [
        (None, "default"),
        ("", "default"),
        ("   ", "default"),
        ("legal", "legal"),
        ("  legal  ", "legal"),
    ])
    async def test_client_normalizes_collection_before_request(
        self, raw_collection, expected,
    ):
        client = MultiHopRagClient()
        seen = []

        async def fake_request(req, timeout=600, recipient=None):
            seen.append(req)
            await recipient(
                MultiHopRagResponse(
                    response="ok",
                    message_type="chunk",
                    end_of_stream=True,
                    end_of_session=True,
                )
            )

        client.request = fake_request
        res = await client.rag(query="Q", collection=raw_collection)
        assert res == "ok"
        assert seen[0].collection == expected

