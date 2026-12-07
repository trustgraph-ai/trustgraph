"""
Tests for operation-level capability gating on the triples service.

GHSA-7j9x-2g4h-whgj: a reader-role user could write and delete
knowledge-graph triples because the gateway authorised the triples
flow service with triples:read regardless of the operation field.

The fix introduces explicit read/write operation whitelists and a
dynamic capability resolver.  These tests verify:

- Read operations resolve to triples:read.
- Write operations resolve to triples:write.
- Unknown operations are rejected at the gateway.
- resolve_capability passes through static capabilities unchanged.
"""

import pytest
from aiohttp import web

from trustgraph.gateway.registry import (
    lookup,
    resolve_capability,
    Operation,
    ResourceLevel,
    _TRIPLES_READ_OPS,
    _TRIPLES_WRITE_OPS,
    _triples_capability,
)


class TestTriplesCapabilityResolver:

    @pytest.mark.parametrize("operation", sorted(_TRIPLES_READ_OPS))
    def test_read_operations_require_triples_read(self, operation):
        body = {"operation": operation} if operation else {}
        assert _triples_capability(body) == "triples:read"

    @pytest.mark.parametrize("operation", sorted(_TRIPLES_WRITE_OPS))
    def test_write_operations_require_triples_write(self, operation):
        body = {"operation": operation}
        assert _triples_capability(body) == "triples:write"

    def test_unknown_operation_is_rejected(self):
        with pytest.raises(web.HTTPForbidden):
            _triples_capability({"operation": "drop-database"})

    def test_empty_body_defaults_to_read(self):
        assert _triples_capability({}) == "triples:read"

    def test_none_operation_defaults_to_read(self):
        assert _triples_capability({"operation": None}) == "triples:read"

    def test_no_overlap_between_read_and_write(self):
        assert _TRIPLES_READ_OPS.isdisjoint(_TRIPLES_WRITE_OPS)


class TestResolveCapability:

    def test_static_capability_returned_unchanged(self):
        op = Operation(
            name="test",
            capability="some:cap",
            resource_level=ResourceLevel.FLOW,
            extract_resource=lambda ctx: {},
            extract_parameters=lambda ctx: {},
        )
        assert resolve_capability(op, {}) == "some:cap"

    def test_callable_capability_invoked_with_body(self):
        op = Operation(
            name="test",
            capability=lambda body: f"resolved:{body.get('x')}",
            resource_level=ResourceLevel.FLOW,
            extract_resource=lambda ctx: {},
            extract_parameters=lambda ctx: {},
        )
        assert resolve_capability(op, {"x": "val"}) == "resolved:val"


class TestTriplesRegistration:

    def test_triples_service_is_registered(self):
        op = lookup("flow-service:triples")
        assert op is not None

    def test_triples_capability_is_callable(self):
        op = lookup("flow-service:triples")
        assert callable(op.capability)

    def test_triples_read_query_resolves_to_read(self):
        op = lookup("flow-service:triples")
        assert resolve_capability(op, {}) == "triples:read"

    def test_triples_write_resolves_to_write(self):
        op = lookup("flow-service:triples")
        assert resolve_capability(op, {"operation": "write"}) == "triples:write"

    def test_triples_delete_resolves_to_write(self):
        op = lookup("flow-service:triples")
        assert resolve_capability(op, {"operation": "delete"}) == "triples:write"

    def test_triples_unknown_op_rejected(self):
        op = lookup("flow-service:triples")
        with pytest.raises(web.HTTPForbidden):
            resolve_capability(op, {"operation": "something-new"})
