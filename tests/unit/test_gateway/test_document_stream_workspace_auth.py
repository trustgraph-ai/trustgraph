"""
Tests that GET /api/v1/document-stream authorises against the target
workspace, not system-level.

Regression tests for cross-workspace document read vulnerability:
a reader bound to workspace A could stream documents from workspace B
because the endpoint authorised documents:read at system level and
then routed to whichever workspace the query string named.
"""

import pytest
from unittest.mock import MagicMock, AsyncMock
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from trustgraph.gateway.auth import Identity
from trustgraph.gateway.endpoint.stream_endpoint import StreamEndpoint


def _make_identity(default_workspace="team-a"):
    ident = MagicMock(spec=Identity)
    ident.default_workspace = default_workspace
    ident.user_context = None
    ident.handle = "testuser"
    return ident


def _make_auth(identity, known_workspaces, deny_workspaces=None):
    """Build a mock auth that allows unless the target workspace is
    in deny_workspaces."""
    auth = MagicMock()
    auth.authenticate = AsyncMock(return_value=identity)
    auth.known_workspaces = known_workspaces
    auth._extract_client_ip = MagicMock(return_value="127.0.0.1")

    async def mock_authorise(ident, capability, resource, parameters, **kw):
        ws = resource.get("workspace")
        if deny_workspaces and ws in deny_workspaces:
            raise web.HTTPForbidden(
                text='{"error":"access denied"}',
                content_type="application/json",
            )

    auth.authorise = AsyncMock(side_effect=mock_authorise)
    return auth


def _make_request(workspace=None, document_id="doc-1"):
    """Build a mock GET request with query parameters."""
    query = {"document-id": document_id}
    if workspace is not None:
        query["workspace"] = workspace
    path = "/api/v1/document-stream"
    qs = "&".join(f"{k}={v}" for k, v in query.items())
    request = make_mocked_request("GET", f"{path}?{qs}")
    return request


class TestDocumentStreamWorkspaceAuth:
    """document-stream must authorise against the target workspace."""

    def _make_endpoint(self, auth):
        dispatcher = MagicMock()
        return StreamEndpoint(
            endpoint_path="/api/v1/document-stream",
            auth=auth,
            dispatcher=dispatcher,
            capability="documents:read",
            method="GET",
            registry_key="document-stream",
        )

    @pytest.mark.asyncio
    async def test_cross_workspace_read_denied(self):
        """Reader in team-a requesting workspace=team-b gets 403."""
        identity = _make_identity(default_workspace="team-a")
        auth = _make_auth(
            identity,
            known_workspaces={"team-a", "team-b"},
            deny_workspaces={"team-b"},
        )
        endpoint = self._make_endpoint(auth)
        request = _make_request(workspace="team-b")

        with pytest.raises(web.HTTPForbidden):
            await endpoint.handle(request)

    @pytest.mark.asyncio
    async def test_own_workspace_allowed(self):
        """Reader in team-a requesting workspace=team-a is allowed
        and the resolved workspace is stashed on the request."""
        identity = _make_identity(default_workspace="team-a")
        auth = _make_auth(
            identity,
            known_workspaces={"team-a", "team-b"},
            deny_workspaces={"team-b"},
        )
        endpoint = self._make_endpoint(auth)
        request = _make_request(workspace="team-a")

        # handle will call the dispatcher — mock it to avoid
        # needing a real streaming response
        async def mock_process(data, error, ok, req):
            resp = await ok()
            return resp

        endpoint.dispatcher.process = AsyncMock(side_effect=mock_process)

        await endpoint.handle(request)

        assert request.get("resolved_workspace") == "team-a"

    @pytest.mark.asyncio
    async def test_default_workspace_from_identity(self):
        """When no workspace is in the query, the identity's default
        workspace is used — not the literal 'default'."""
        identity = _make_identity(default_workspace="team-a")
        auth = _make_auth(
            identity,
            known_workspaces={"team-a"},
        )
        endpoint = self._make_endpoint(auth)
        request = _make_request(workspace=None)

        async def mock_process(data, error, ok, req):
            resp = await ok()
            return resp

        endpoint.dispatcher.process = AsyncMock(side_effect=mock_process)

        await endpoint.handle(request)

        assert request.get("resolved_workspace") == "team-a"
        auth.authorise.assert_awaited_once()
        call_resource = auth.authorise.call_args[0][2]
        assert call_resource == {"workspace": "team-a"}

    @pytest.mark.asyncio
    async def test_unknown_workspace_rejected(self):
        """Requesting a workspace not in known_workspaces gets 404."""
        identity = _make_identity(default_workspace="team-a")
        auth = _make_auth(
            identity,
            known_workspaces={"team-a"},
        )
        endpoint = self._make_endpoint(auth)
        request = _make_request(workspace="nonexistent")

        with pytest.raises(web.HTTPNotFound):
            await endpoint.handle(request)

    @pytest.mark.asyncio
    async def test_authorise_called_with_workspace_resource(self):
        """The authorise call must include the target workspace in
        the resource dict — not an empty dict."""
        identity = _make_identity(default_workspace="team-a")
        auth = _make_auth(
            identity,
            known_workspaces={"team-a", "team-b"},
        )
        endpoint = self._make_endpoint(auth)
        request = _make_request(workspace="team-b")

        async def mock_process(data, error, ok, req):
            resp = await ok()
            return resp

        endpoint.dispatcher.process = AsyncMock(side_effect=mock_process)

        await endpoint.handle(request)

        auth.authorise.assert_awaited_once()
        call_args = auth.authorise.call_args
        capability = call_args[0][1]
        resource = call_args[0][2]
        assert capability == "documents:read"
        assert resource == {"workspace": "team-b"}
