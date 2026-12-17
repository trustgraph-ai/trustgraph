"""
Regression tests for flow service registration in gateway/registry.py.

Ensures sender-based flow services (text-load, document-load) and all
request/response flow services exposed by DispatcherManager have
corresponding ``flow-service:<kind>`` entries in the gateway registry.
"""

from trustgraph.gateway.dispatch.manager import (
    request_response_dispatchers,
    sender_dispatchers,
)
from trustgraph.gateway.registry import (
    ResourceLevel,
    _FLOW_SERVICES,
    lookup,
)


class TestFlowServiceRegistry:

    def test_text_load_registered_with_documents_write(self):
        assert _FLOW_SERVICES["text-load"] == "documents:write"
        op = lookup("flow-service:text-load")
        assert op is not None
        assert op.name == "flow-service:text-load"
        assert op.capability == "documents:write"
        assert op.resource_level == ResourceLevel.FLOW

    def test_document_load_registered_with_documents_write(self):
        assert _FLOW_SERVICES["document-load"] == "documents:write"
        op = lookup("flow-service:document-load")
        assert op is not None
        assert op.name == "flow-service:document-load"
        assert op.capability == "documents:write"
        assert op.resource_level == ResourceLevel.FLOW

    def test_all_sender_dispatchers_registered(self):
        missing = [
            kind for kind in sender_dispatchers
            if lookup(f"flow-service:{kind}") is None
        ]
        assert missing == []

    def test_all_request_response_dispatchers_registered(self):
        missing = [
            kind for kind in request_response_dispatchers
            if lookup(f"flow-service:{kind}") is None
        ]
        assert missing == []
