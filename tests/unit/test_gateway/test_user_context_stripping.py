"""
Tests that caller-supplied user-context is always stripped from request
bodies on every gateway route, and replaced only by the identity's
signed context.

Regression tests for user-context injection vulnerability: an
authenticated caller could forge roles, entitlements and override
authorities by including user-context in the request body.
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch

from trustgraph.gateway.auth import Identity


FORGED_CONTEXT = {
    "user_id": "urn:x:evil",
    "roles": ["compliance-officer"],
    "override_authorities": [{"policy_area": "all"}],
}

LEGITIMATE_CONTEXT = {
    "user_id": "urn:x:alice",
    "roles": ["analyst"],
}


def _make_identity(user_context=None, handle="testuser"):
    ident = MagicMock(spec=Identity)
    ident.user_context = user_context
    ident.handle = handle
    ident.workspaces = {"default": {"roles": ["reader"]}}
    return ident


def _mock_op():
    op = MagicMock()
    op.capability = "triples:query"
    op.resource_level = MagicMock()
    op.extract_resource = MagicMock(
        return_value={"workspace": "default"}
    )
    op.extract_parameters = MagicMock(return_value={})
    return op


class TestMuxUserContextStripping:
    """WebSocket mux must strip caller-supplied user-context."""

    @pytest.fixture
    def mux(self):
        from trustgraph.gateway.dispatch.mux import Mux
        m = Mux(
            dispatcher_manager=MagicMock(),
            ws=AsyncMock(),
            running=MagicMock(),
            auth=MagicMock(),
        )
        m.auth.authorise = AsyncMock()
        m.auth.known_workspaces = {"default"}
        return m

    def _make_ws_message(self, request_body, service="triples"):
        msg = MagicMock()
        msg.json = MagicMock(return_value={
            "id": "req-1",
            "workspace": "default",
            "service": service,
            "flow": "default",
            "request": request_body,
        })
        return msg

    @pytest.mark.asyncio
    async def test_forged_context_stripped_when_identity_has_none(self, mux):
        """Forged user-context must be removed when the identity has
        no signed context."""
        mux.identity = _make_identity(user_context=None)
        mux.authenticated = True

        msg = self._make_ws_message({
            "operation": "query",
            "user-context": FORGED_CONTEXT,
        })

        with patch(
            "trustgraph.gateway.registry.lookup",
            return_value=_mock_op(),
        ), patch(
            "trustgraph.gateway.capabilities.enforce_workspace",
            new_callable=AsyncMock,
        ):
            await mux.receive(msg)

        _, _, _, _, request = await mux.q.get()
        assert "user-context" not in request

    @pytest.mark.asyncio
    async def test_forged_context_replaced_by_identity_context(self, mux):
        """Forged user-context must be replaced by the identity's
        signed context."""
        mux.identity = _make_identity(user_context=LEGITIMATE_CONTEXT)
        mux.authenticated = True

        msg = self._make_ws_message({
            "operation": "query",
            "user-context": FORGED_CONTEXT,
        })

        with patch(
            "trustgraph.gateway.registry.lookup",
            return_value=_mock_op(),
        ), patch(
            "trustgraph.gateway.capabilities.enforce_workspace",
            new_callable=AsyncMock,
        ):
            await mux.receive(msg)

        _, _, _, _, request = await mux.q.get()
        assert request["user-context"] == LEGITIMATE_CONTEXT

    @pytest.mark.asyncio
    async def test_identity_context_set_when_body_has_none(self, mux):
        """Identity's context must be set even when the body has no
        user-context."""
        mux.identity = _make_identity(user_context=LEGITIMATE_CONTEXT)
        mux.authenticated = True

        msg = self._make_ws_message({"operation": "query"})

        with patch(
            "trustgraph.gateway.registry.lookup",
            return_value=_mock_op(),
        ), patch(
            "trustgraph.gateway.capabilities.enforce_workspace",
            new_callable=AsyncMock,
        ):
            await mux.receive(msg)

        _, _, _, _, request = await mux.q.get()
        assert request["user-context"] == LEGITIMATE_CONTEXT


class TestRoutedVariableEndpointUserContextStripping:
    """POST /api/v1/flow/{flow}/service/{kind} must strip
    caller-supplied user-context."""

    def _make_endpoint(self, identity):
        from trustgraph.gateway.endpoint.manager import (
            _RoutedVariableEndpoint,
        )

        mock_auth = MagicMock()
        mock_auth.authenticate = AsyncMock(return_value=identity)
        mock_auth.authorise = AsyncMock()
        mock_auth.known_workspaces = {"default"}
        mock_auth._extract_client_ip = MagicMock(return_value="127.0.0.1")

        captured = {}

        async def mock_process(data, responder, workspace, flow, kind):
            captured["data"] = dict(data)
            return {"ok": True}

        mock_dispatcher = MagicMock()
        mock_dispatcher.process = AsyncMock(side_effect=mock_process)

        ep = _RoutedVariableEndpoint(
            endpoint_path="/api/v1/flow/{flow}/service/{kind}",
            auth=mock_auth,
            dispatcher=mock_dispatcher,
            registry_prefix="flow-service",
        )

        return ep, captured

    def _make_request(self, body):
        mock_request = MagicMock()
        mock_request.match_info = {"flow": "default", "kind": "triples"}
        mock_request.json = AsyncMock(return_value=body)
        mock_request.get = MagicMock(return_value="")
        return mock_request

    @pytest.mark.asyncio
    async def test_forged_context_stripped_when_identity_has_none(self):
        identity = _make_identity(user_context=None)
        ep, captured = self._make_endpoint(identity)

        body = {
            "user-context": FORGED_CONTEXT,
            "query": "SELECT ?s ?p ?o WHERE { ?s ?p ?o }",
        }

        op = _mock_op()
        op.extract_resource = MagicMock(
            return_value={"workspace": "default", "flow": "default"}
        )

        with patch(
            "trustgraph.gateway.endpoint.manager._registry_lookup",
            return_value=op,
        ):
            await ep.handle(self._make_request(body))

        assert "user-context" not in captured["data"]

    @pytest.mark.asyncio
    async def test_forged_context_replaced_by_identity_context(self):
        identity = _make_identity(user_context=LEGITIMATE_CONTEXT)
        ep, captured = self._make_endpoint(identity)

        body = {
            "user-context": FORGED_CONTEXT,
            "query": "SELECT ?s ?p ?o WHERE { ?s ?p ?o }",
        }

        op = _mock_op()
        op.extract_resource = MagicMock(
            return_value={"workspace": "default", "flow": "default"}
        )

        with patch(
            "trustgraph.gateway.endpoint.manager._registry_lookup",
            return_value=op,
        ):
            await ep.handle(self._make_request(body))

        assert captured["data"]["user-context"] == LEGITIMATE_CONTEXT


class TestRegistryEndpointUserContextStripping:
    """POST /api/v1/{kind} must strip caller-supplied user-context."""

    def _make_endpoint(self, identity):
        from trustgraph.gateway.endpoint.registry_endpoint import (
            RegistryRoutedVariableEndpoint,
        )

        mock_auth = MagicMock()
        mock_auth.authenticate = AsyncMock(return_value=identity)
        mock_auth.authorise = AsyncMock()
        mock_auth.known_workspaces = {"default"}
        mock_auth._extract_client_ip = MagicMock(return_value="127.0.0.1")

        captured = {}

        async def mock_process(body, responder, match_info):
            captured["body"] = dict(body)
            return {"ok": True}

        mock_dispatcher = MagicMock()
        mock_dispatcher.process = AsyncMock(side_effect=mock_process)

        ep = RegistryRoutedVariableEndpoint(
            endpoint_path="/api/v1/{kind}",
            auth=mock_auth,
            dispatcher=mock_dispatcher,
        )

        return ep, captured

    def _make_request(self, body):
        mock_request = MagicMock()
        mock_request.match_info = {"kind": "config"}
        mock_request.json = AsyncMock(return_value=body)
        mock_request.get = MagicMock(return_value="")
        return mock_request

    @pytest.mark.asyncio
    async def test_forged_context_stripped_when_identity_has_none(self):
        identity = _make_identity(user_context=None)
        ep, captured = self._make_endpoint(identity)

        body = {
            "operation": "query",
            "workspace": "default",
            "user-context": FORGED_CONTEXT,
        }

        with patch(
            "trustgraph.gateway.endpoint.registry_endpoint.lookup",
            return_value=_mock_op(),
        ):
            await ep.handle(self._make_request(body))

        assert "user-context" not in captured["body"]

    @pytest.mark.asyncio
    async def test_forged_context_replaced_by_identity_context(self):
        identity = _make_identity(user_context=LEGITIMATE_CONTEXT)
        ep, captured = self._make_endpoint(identity)

        body = {
            "operation": "query",
            "workspace": "default",
            "user-context": FORGED_CONTEXT,
        }

        with patch(
            "trustgraph.gateway.endpoint.registry_endpoint.lookup",
            return_value=_mock_op(),
        ):
            await ep.handle(self._make_request(body))

        assert captured["body"]["user-context"] == LEGITIMATE_CONTEXT
