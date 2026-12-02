
import logging

from aiohttp import web

from .. capabilities import enforce, workspace_not_found
from .. audit import audit_request_id_key, audit_capability_key, audit_workspace_key

logger = logging.getLogger("endpoint")
logger.setLevel(logging.INFO)


class StreamEndpoint:

    def __init__(
            self, endpoint_path, auth, dispatcher, capability, method="POST",
            registry_key=None,
    ):
        self.path = endpoint_path
        self.auth = auth
        self.capability = capability
        self.method = method
        self.dispatcher = dispatcher
        self._registry_key = registry_key

    async def start(self):
        pass

    def add_routes(self, app):
        if self.method == "POST":
            app.add_routes([web.post(self.path, self.handle)])
        elif self.method == "GET":
            app.add_routes([web.get(self.path, self.handle)])
        else:
            raise RuntimeError("Bad method " + self.method)

    async def handle(self, request):

        logger.debug(f"Processing request: {request.path}")

        if self._registry_key is not None:
            await self._enforce_via_registry(request)
        else:
            await enforce(request, self.auth, self.capability)

        try:
            data = request.content

            async def error(err):
                return web.HTTPInternalServerError(text=err)

            async def ok(
                    status=200, reason="OK",
                    type="application/octet-stream",
            ):
                response = web.StreamResponse(
                    status=status, reason=reason,
                    headers={"Content-Type": type},
                )
                await response.prepare(request)
                return response

            resp = await self.dispatcher.process(data, error, ok, request)
            return resp

        except web.HTTPException:
            raise
        except Exception as e:
            logger.error(f"Exception: {e}", exc_info=True)
            return web.json_response({"error": str(e)})

    async def _enforce_via_registry(self, request):
        """Authenticate and authorise via the operation registry.

        Used for workspace-scoped streaming endpoints where the
        target workspace comes from the query string, not a JSON
        body.  Mirrors the auth flow in RegistryRoutedVariableEndpoint
        and _RoutedVariableEndpoint."""
        from .. registry import lookup, RequestContext

        op = lookup(self._registry_key)
        if op is None:
            raise web.HTTPNotFound(
                text='{"error":"unknown operation"}',
                content_type="application/json",
            )

        identity = await self.auth.authenticate(request)

        ctx = RequestContext(
            body={},
            query=dict(request.query),
            match_info=dict(request.match_info),
            identity=identity,
        )
        resource = op.extract_resource(ctx)
        parameters = op.extract_parameters(ctx)

        await self.auth.authorise(
            identity, op.capability, resource, parameters,
            request_id=request.get(audit_request_id_key, ''),
            client_ip=self.auth._extract_client_ip(request),
        )
        request[audit_capability_key] = op.capability

        workspace = resource.get("workspace")
        assert workspace is not None, \
            "workspace must be resolved before authorisation"
        request[audit_workspace_key] = workspace

        if workspace not in self.auth.known_workspaces:
            raise workspace_not_found()

        # Stash the resolved workspace so the dispatcher reads
        # the authorised value, not the raw query string.
        request["resolved_workspace"] = workspace
