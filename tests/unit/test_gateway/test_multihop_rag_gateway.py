"""
Unit tests for MultiHop RAG gateway dispatcher, registry, IAM, and rev-gateway wiring.
"""

import pytest
from unittest.mock import MagicMock

from trustgraph.gateway.dispatch.multihop_rag import MultiHopRagRequestor
from trustgraph.gateway.dispatch.manager import request_response_dispatchers
from trustgraph.gateway.registry import _FLOW_SERVICES, lookup
from trustgraph.iam.service.iam import _READER_CAPS, _WRITER_CAPS, _ADMIN_CAPS
from trustgraph.rev_gateway.dispatcher import MessageDispatcher
from trustgraph.schema import MultiHopRagQuery, MultiHopRagResponse, Error


class TestMultiHopRagGatewayWiring:

    def test_dispatcher_manager_registers_multihop_rag(self):
        assert request_response_dispatchers["multihop-rag"] is MultiHopRagRequestor

    def test_gateway_registry_registers_multihop_rag_capability(self):
        assert _FLOW_SERVICES["multihop-rag"] == "multihop-rag:read"
        op = lookup("flow-service:multihop-rag")
        assert op is not None
        assert op.capability == "multihop-rag:read"

    def test_iam_roles_include_multihop_rag_read_capability(self):
        assert "multihop-rag:read" in _READER_CAPS
        assert "multihop-rag:read" in _WRITER_CAPS
        assert "multihop-rag:read" in _ADMIN_CAPS

    def test_rev_gateway_service_mapping_includes_multihop_rag(self):
        dispatcher = MessageDispatcher()
        assert dispatcher.service_mapping["multihop-rag"] == "multihop-rag"

    def test_requestor_translates_requests_and_responses(self):
        requestor = MultiHopRagRequestor(
            backend=MagicMock(),
            request_queue="req-q",
            response_queue="resp-q",
            timeout=60,
            consumer="gw",
            subscriber="gw-sub",
        )

        assert requestor.request_schema is MultiHopRagQuery
        assert requestor.response_schema is MultiHopRagResponse
        assert requestor.service_kind == "multihop-rag"

        req = requestor.to_request({
            "query": "How does auth work?",
            "collection": "docs",
            "doc-limit": 8,
            "fetch-limit": 24,
            "max-hops": 3,
            "total-doc-limit": 20,
            "streaming": True,
        })
        assert req == MultiHopRagQuery(
            query="How does auth work?",
            collection="docs",
            doc_limit=8,
            fetch_limit=24,
            max_hops=3,
            total_doc_limit=20,
            streaming=True,
        )

        for bad_hops in (-1, True, "3", 2.5):
            with pytest.raises(ValueError, match="max-hops"):
                requestor.to_request({"query": "Bad hops", "max-hops": bad_hops})

        chunk_resp, chunk_fin = requestor.from_response(
            MultiHopRagResponse(
                response="Hello ",
                message_type="chunk",
                end_of_stream=False,
                end_of_session=False,
            )
        )
        assert chunk_fin is False
        assert chunk_resp["response"] == "Hello "

        err_resp, err_fin = requestor.from_response(
            MultiHopRagResponse(
                response=None,
                error=Error(type="multihop-rag-error", message="retrieval failed"),
                end_of_stream=True,
                end_of_session=True,
            )
        )
        assert err_fin is True
        assert err_resp["error"] == {
            "type": "multihop-rag-error",
            "message": "retrieval failed",
        }
