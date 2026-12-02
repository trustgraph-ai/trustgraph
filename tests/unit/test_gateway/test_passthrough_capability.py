"""
Tests that passthrough (thru/) services get a real capability
derived from the service name, not the AUTHENTICATED sentinel.

Regression test: thru/ services were registered with AUTHENTICATED,
which skipped authorisation on the WebSocket path and passed a
sentinel string to IAM on the HTTP path (where no role holds it,
so it denied everyone).
"""

from trustgraph.gateway.registry import lookup, AUTHENTICATED


class TestPassthroughCapability:

    def test_thru_service_gets_real_capability(self):
        """thru/my-custom should get capability 'thru/my-custom',
        not the AUTHENTICATED sentinel."""
        op = lookup("flow-service:thru/my-custom")
        assert op is not None
        assert op.capability == "thru/my-custom"
        assert op.capability != AUTHENTICATED

    def test_thru_capability_varies_by_service_name(self):
        """Each thru/ service gets its own distinct capability."""
        op_a = lookup("flow-service:thru/service-a")
        op_b = lookup("flow-service:thru/service-b")
        assert op_a.capability == "thru/service-a"
        assert op_b.capability == "thru/service-b"
        assert op_a.capability != op_b.capability

    def test_thru_service_is_flow_level(self):
        """thru/ services are flow-level resources."""
        from trustgraph.gateway.registry import ResourceLevel
        op = lookup("flow-service:thru/my-custom")
        assert op.resource_level == ResourceLevel.FLOW

    def test_non_thru_flow_service_unchanged(self):
        """Regular flow services still use their registered
        capability, not the thru/ convention."""
        op = lookup("flow-service:agent")
        assert op is not None
        assert op.capability == "agent"

    def test_unknown_service_returns_none(self):
        """A service that isn't registered and doesn't match
        thru/ returns None."""
        op = lookup("flow-service:nonexistent")
        assert op is None
