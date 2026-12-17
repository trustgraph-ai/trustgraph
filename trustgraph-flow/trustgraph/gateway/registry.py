"""
Gateway operation registry.

Single declarative table mapping each operation the gateway
recognises to:

- The capability the IAM regime is asked to authorise against.
- The resource level (system / workspace / flow) — determines the
  shape of the resource identifier handed to ``authorise``.
- Extractors that build the resource and parameters from the
  request context.

This is a gateway-internal concept.  It is not part of the IAM
contract — the contract specifies what arguments ``authorise``
receives; the registry is how the gateway populates them.

See docs/tech-specs/iam-contract.md for the contract and
docs/tech-specs/iam.md for the request anatomy.
"""

from dataclasses import dataclass, field
from typing import Any, Callable

from aiohttp import web


# Sentinels for operations that don't go through capability-based
# authorisation.  Mirror the values used in capabilities.py so the
# gateway endpoint layer can recognise them uniformly.
PUBLIC = "__public__"
AUTHENTICATED = "__authenticated__"


class ResourceLevel:
    """Where the operation's resource lives.

    ``SYSTEM``    — operation acts on a deployment-level resource
                    (the user registry, the workspace registry,
                    the signing key).  resource = {}.  Workspace,
                    if relevant, is a parameter, not an address.

    ``WORKSPACE`` — operation acts on something within a workspace
                    (config, library, knowledge, collections, flow
                    lifecycle).  resource = {workspace}.

    ``FLOW``      — operation acts on something within a flow
                    within a workspace (graph, agent, llm, etc.).
                    resource = {workspace, flow}.
    """
    SYSTEM = "system"
    WORKSPACE = "workspace"
    FLOW = "flow"


@dataclass
class RequestContext:
    """The bundle of inputs the registry's extractors operate on.
    Assembled by the gateway from the incoming request after
    authentication."""

    # Parsed JSON body (HTTP) or inner request payload (WebSocket).
    body: dict = field(default_factory=dict)

    # URL path components (HTTP) or WebSocket envelope routing
    # fields (id, service, workspace, flow).
    match_info: dict = field(default_factory=dict)

    # URL query string parameters (WebSocket endpoints).
    query: dict = field(default_factory=dict)

    # Authenticated identity for default-fill-in.  Always present
    # by the time extractors run, except for PUBLIC operations
    # where it is None.
    identity: Any = None


@dataclass
class Operation:
    """Declared operation the gateway can dispatch + authorise."""

    # Canonical operation name (used for registry lookup, audit,
    # debug logs).  Mirrors the operation strings in the IAM
    # service and other backends where applicable.
    name: str

    # Capability required to invoke this operation.  Either a
    # string from the capability vocabulary in capabilities.md,
    # the PUBLIC / AUTHENTICATED sentinel for operations that
    # don't go through capability-based authorisation, or a
    # callable(body) -> str that inspects the request body to
    # determine the capability at dispatch time.
    capability: str | Callable[[dict], str]

    # Where the operation's resource lives.  Determines the
    # shape of the resource argument passed to authorise.
    resource_level: str

    # Build the resource identifier from the request context.
    # Returns a dict with the appropriate components for the
    # resource level: {} for SYSTEM, {workspace} for WORKSPACE,
    # {workspace, flow} for FLOW.  Default-fill-in of workspace
    # from identity.default_workspace happens here when applicable.
    extract_resource: Callable[[RequestContext], dict]

    # Build the parameters dict — decision-relevant fields the
    # operation supplied that are not part of the resource
    # address.  E.g. workspace association on a system-level
    # user-registry operation.
    extract_parameters: Callable[[RequestContext], dict]


# ---------------------------------------------------------------------------
# Registry storage.
# ---------------------------------------------------------------------------


_REGISTRY: dict[str, Operation] = {}


def register(op: Operation) -> None:
    if op.name in _REGISTRY:
        raise RuntimeError(
            f"operation {op.name!r} already registered"
        )
    _REGISTRY[op.name] = op


def lookup(name: str) -> Operation | None:
    op = _REGISTRY.get(name)
    if op is not None:
        return op

    # Passthrough flow services: flow-service:thru/<name> gets
    # capability "thru/<name>" — a real capability string that IAM
    # checks against the caller's role, not a sentinel that skips
    # authorisation.  Deployers assign thru/<name> to the roles
    # that need each passthrough service.
    if name.startswith("flow-service:thru/"):
        return Operation(
            name=name,
            capability=name.removeprefix("flow-service:"),
            resource_level=ResourceLevel.FLOW,
            extract_resource=_flow_from_body,
            extract_parameters=_no_parameters,
        )

    return None


def all_operations() -> list[Operation]:
    return list(_REGISTRY.values())


def resolve_capability(op: Operation, body: dict) -> str:
    """Return the capability string for *op*, calling it if dynamic."""
    if callable(op.capability):
        return op.capability(body)
    return op.capability


# ---------------------------------------------------------------------------
# Common extractor helpers.
# ---------------------------------------------------------------------------


def _empty_resource(_ctx: RequestContext) -> dict:
    """System-level resource: empty dict."""
    return {}


def _workspace_from_body(ctx: RequestContext) -> dict:
    """Workspace-level resource sourced from the request body's
    workspace field, defaulting to the caller's bound workspace."""
    raw = ctx.body.get("workspace") if isinstance(ctx.body, dict) else None
    return {"workspace": _normalise_workspace(raw, ctx.identity)}


def _normalise_workspace(raw, identity):
    """Return a non-empty workspace string, or None.

    Empty string is treated as "not specified" and falls back to the
    caller's default workspace.  None means no workspace could be
    determined (identity is absent or has no default).
    """
    if raw is not None and raw != "":
        return raw
    if identity is not None:
        dw = identity.default_workspace
        if dw is not None and dw != "":
            return dw
    return None


def _flow_from_body(ctx: RequestContext) -> dict:
    """Flow-level resource for HTTP service routes.  Reads workspace
    from the request body, falling back to the caller's default
    workspace."""
    raw = ctx.body.get("workspace") if isinstance(ctx.body, dict) else None
    return {
        "workspace": _normalise_workspace(raw, ctx.identity),
        "flow": ctx.match_info.get("flow", ""),
    }


def _workspace_from_query(ctx: RequestContext) -> dict:
    """Workspace-level resource sourced from the query string's
    workspace parameter, defaulting to the caller's bound workspace."""
    raw = ctx.query.get("workspace") if ctx.query else None
    return {"workspace": _normalise_workspace(raw, ctx.identity)}


def _flow_from_query(ctx: RequestContext) -> dict:
    """Flow-level resource for WebSocket import/export routes.  Reads
    workspace from the query string, falling back to the caller's
    default workspace."""
    raw = ctx.query.get("workspace") if ctx.query else None
    return {
        "workspace": _normalise_workspace(raw, ctx.identity),
        "flow": ctx.match_info.get("flow", ""),
    }


def _no_parameters(_ctx: RequestContext) -> dict:
    return {}


def _body_as_parameters(ctx: RequestContext) -> dict:
    """All body fields are parameters — used when the operation's
    body is small and uniformly decision-relevant (e.g. user-
    registry ops where the body's user.workspace is what the
    regime checks against the admin's scope)."""
    return dict(ctx.body) if isinstance(ctx.body, dict) else {}


def _workspace_param_only(ctx: RequestContext) -> dict:
    """Parameters dict carrying only the workspace association.
    Used by system-level operations (e.g. user-registry ops) where
    the workspace isn't part of the resource address but is the
    field the regime uses to scope the admin's authority.

    Pulls the workspace from the inner ``user`` / ``workspace_record``
    body field if present (create-user, create-workspace), then from
    the top-level body, then from the caller's bound workspace."""
    body = ctx.body if isinstance(ctx.body, dict) else {}
    inner_user = body.get("user") if isinstance(body.get("user"), dict) else {}
    inner_ws = (
        body.get("workspace_record")
        if isinstance(body.get("workspace_record"), dict) else {}
    )
    ws = (
        inner_user.get("workspace")
        or inner_ws.get("id")
        or body.get("workspace")
    )
    if not ws and ctx.identity is not None:
        ws = ctx.identity.default_workspace
    return {"workspace": ws or ""}


# ---------------------------------------------------------------------------
# Operation registrations.
#
# The gateway looks operations up by their canonical name (the same
# string the request body / WS envelope carries in its ``operation``
# field where applicable).  Auth-surface operations (login, bootstrap,
# change-password) are not listed here — they have their own routes
# in auth_endpoints.py and use PUBLIC / AUTHENTICATED sentinels
# directly.  Pure gateway↔IAM internal operations (resolve-api-key,
# authorise, authorise-many, get-signing-key-public) are likewise
# excluded; they are never invoked over the public API.
# ---------------------------------------------------------------------------


# IAM management operations.  All routed through /api/v1/iam, body
# carries ``operation`` plus operation-specific fields.

# User registry: SYSTEM-level resource (users are global, identified
# by handle).  The admin's authority is scoped per workspace via the
# parameters {workspace} field — that's what the regime checks
# against the admin's role workspace_scope.
register(Operation(
    name="create-user",
    capability="users:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="list-users",
    capability="users:read",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="get-user",
    capability="users:read",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="update-user",
    capability="users:write",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="disable-user",
    capability="users:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="enable-user",
    capability="users:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="delete-user",
    capability="users:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="reset-password",
    capability="users:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))


# API keys: SYSTEM-level resource — like users, a key record exists
# in the deployment-wide keys registry.  The workspace the key
# authenticates to is a property of the record, not a containment;
# it appears as a parameter so the regime can scope the admin's
# authority to issue / list / revoke against it.
register(Operation(
    name="create-api-key",
    capability="keys:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="list-api-keys",
    capability="keys:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))
register(Operation(
    name="revoke-api-key",
    capability="keys:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))


# Workspace registry: SYSTEM-level resource (workspaces are the
# top-level addressable unit).  No parameters — the workspace being
# acted on is identified by the body, not used as a scope cue.
register(Operation(
    name="create-workspace",
    capability="workspaces:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="list-my-workspaces",
    capability=AUTHENTICATED,
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="list-workspaces",
    capability="workspaces:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="get-workspace",
    capability="workspaces:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="update-workspace",
    capability="workspaces:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="disable-workspace",
    capability="workspaces:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))


# Signing key: SYSTEM-level operational op.
register(Operation(
    name="rotate-signing-key",
    capability="iam:admin",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))

# Token minting: admin mints a JWT with a caller-supplied UserContext.
register(Operation(
    name="mint-token",
    capability="mint-token",
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_workspace_param_only,
))


# ---------------------------------------------------------------------------
# Auth-surface entries.
#
# Listed here so the registry is the one place the gateway looks for
# operation→capability mappings — including the sentinels for paths
# that don't go through capability-based authorisation.  The actual
# routing is in auth_endpoints.py; these entries let the registry-
# driven dispatcher recognise the operation if it sees it on a
# generic path.
# ---------------------------------------------------------------------------

register(Operation(
    name="login",
    capability=PUBLIC,
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="bootstrap",
    capability=PUBLIC,
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="bootstrap-status",
    capability=PUBLIC,
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="change-password",
    capability=AUTHENTICATED,
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))
register(Operation(
    name="whoami",
    capability=AUTHENTICATED,
    resource_level=ResourceLevel.SYSTEM,
    extract_resource=_empty_resource,
    extract_parameters=_no_parameters,
))


# ---------------------------------------------------------------------------
# Generic kind/operation entries.
#
# Names are ``<kind>:<operation>`` so the registry key is unique
# across dispatchers.  All entries below are workspace-level
# resources (workspace defaulted from the caller's bound workspace
# if absent).  Read/write distinction maps to the existing
# ``<subject>:read`` / ``<subject>:write`` capability vocabulary
# defined in capabilities.md.
# ---------------------------------------------------------------------------


def _register_kind_op(kind: str, op: str, capability: str) -> None:
    """Helper: register a workspace-level kind:op with the standard
    extractors (workspace from body, no extra parameters)."""
    register(Operation(
        name=f"{kind}:{op}",
        capability=capability,
        resource_level=ResourceLevel.WORKSPACE,
        extract_resource=_workspace_from_body,
        extract_parameters=_no_parameters,
    ))


# config: KV-style workspace config service.
for _op in ("get", "list", "getvalues", "getvalues-all-ws", "config"):
    _register_kind_op("config", _op, "config:read")
for _op in ("put", "delete"):
    _register_kind_op("config", _op, "config:write")


# flow: flow-blueprint and flow-lifecycle service.
for _op in ("list-blueprints", "get-blueprint", "list-flows", "get-flow"):
    _register_kind_op("flow", _op, "flows:read")
for _op in ("put-blueprint", "delete-blueprint", "start-flow", "stop-flow"):
    _register_kind_op("flow", _op, "flows:write")


# librarian: document storage and processing service.
for _op in (
    "get-document-metadata", "get-document-content",
    "stream-document", "list-documents", "list-processing",
    "get-upload-status", "list-uploads",
):
    _register_kind_op("librarian", _op, "documents:read")
for _op in (
    "add-document", "remove-document", "update-document",
    "add-processing", "remove-processing",
    "begin-upload", "upload-chunk", "complete-upload", "abort-upload",
):
    _register_kind_op("librarian", _op, "documents:write")

# Document streaming: GET /api/v1/document-stream.  Workspace-level
# resource sourced from the query string, same capability as the
# POST librarian:stream-document sibling.
register(Operation(
    name="document-stream",
    capability="documents:read",
    resource_level=ResourceLevel.WORKSPACE,
    extract_resource=_workspace_from_query,
    extract_parameters=_no_parameters,
))


# knowledge: knowledge-graph core service.
for _op in ("get-kg-core", "list-kg-cores"):
    _register_kind_op("knowledge", _op, "knowledge:read")
for _op in ("put-kg-core", "delete-kg-core",
            "load-kg-core", "unload-kg-core"):
    _register_kind_op("knowledge", _op, "knowledge:write")

# knowledge: document-embeddings core service.
for _op in ("get-de-core", "list-de-cores"):
    _register_kind_op("knowledge", _op, "knowledge:read")
for _op in ("put-de-core", "delete-de-core", "load-de-core"):
    _register_kind_op("knowledge", _op, "knowledge:write")


# collection-management: workspace collection lifecycle.
_register_kind_op("collection-management", "list-collections", "collections:read")
for _op in ("update-collection", "delete-collection"):
    _register_kind_op("collection-management", _op, "collections:write")


# ---------------------------------------------------------------------------
# Per-flow data-plane services.
#
# /api/v1/flow/{flow}/service/{kind} and the streaming
# /api/v1/flow/{flow}/{import,export}/{kind} paths.  No body-level
# ``operation`` discriminator — the URL kind is the operation
# identity.  Resource is FLOW level (workspace + flow).
#
# Names: ``flow-service:<kind>``, ``flow-import:<kind>``,
# ``flow-export:<kind>``.
# ---------------------------------------------------------------------------


def _register_flow_kind(
    prefix: str, kind: str,
    capability: str | Callable[[dict], str],
    extract_resource: Callable[[RequestContext], dict] = _flow_from_body,
) -> None:
    register(Operation(
        name=f"{prefix}:{kind}",
        capability=capability,
        resource_level=ResourceLevel.FLOW,
        extract_resource=extract_resource,
        extract_parameters=_no_parameters,
    ))


# --- Triples service: operation-level capability gating ----------------
# Explicit whitelists — unlisted operations are rejected at the gateway.
_TRIPLES_READ_OPS = frozenset({
    "", "version-map", "version-list", "version-describe", "diff",
})
_TRIPLES_WRITE_OPS = frozenset({
    "write", "delete", "purge", "revert",
    "sync-triples", "version-bump", "version-label",
})


def _triples_capability(body: dict) -> str:
    op = body.get("operation") or ""
    if op in _TRIPLES_WRITE_OPS:
        return "triples:write"
    if op in _TRIPLES_READ_OPS:
        return "triples:read"
    raise web.HTTPForbidden(text=f"unknown triples operation: {op!r}")


# Request/response services on /api/v1/flow/{flow}/service/{kind}.
_FLOW_SERVICES: dict[str, str | Callable[[dict], str]] = {
    "agent": "agent",
    "text-completion": "llm",
    "prompt": "llm",
    "mcp-tool": "mcp",
    "graph-rag": "graph-rag:read",
    "graph-diff-rag": "graph-diff-rag:read",
    "document-rag": "document-rag:read",
    "multihop-rag": "multihop-rag:read",
    "embeddings": "embeddings",
    "graph-embeddings": "graph-embeddings:read",
    "document-embeddings": "document-embeddings:read",
    "triples": _triples_capability,
    "rows": "rows:read",
    "nlp-query": "nlp-query:read",
    "structured-query": "structured-query:read",
    "structured-diag": "structured-query:read",
    "row-embeddings": "row-embeddings:read",
    "sparql": "sparql:read",
    "reranker": "reranker",
    "image-to-text": "image-to-text",
    "cloze": "cloze",
    "decision-scoring": "decision-scoring",
    "field-extraction": "field-extraction",
    "ontology": "ontology",
    "nl-sparql": "nl-sparql",
    "sparql-nl-query": "sparql-nl-query:read",
    "concept-extraction": "concept-extraction",
    "knowledge-retrieval": "knowledge-retrieval",
    "planner": "planner",
    "verification": "verification",
    "policy": "policy",
    "action": "action",
    "document-decode": "document-decode",
    "chunker": "chunker",
    "extract-definitions": "extraction",
    "extract-relationships": "extraction",
    "extract-ontology": "extraction",
    "orchestrator": "orchestrator",
    "query-formulation": "query-formulation",
    "text-load": "documents:write",
    "document-load": "documents:write",
}
for _kind, _cap in _FLOW_SERVICES.items():
    _register_flow_kind("flow-service", _kind, _cap, _flow_from_body)


# Streaming import socket endpoints.
_FLOW_IMPORTS = {
    "triples": "triples:write",
    "graph-embeddings": "graph-embeddings:write",
    "document-embeddings": "document-embeddings:write",
    "entity-contexts": "entity-contexts:write",
    "rows": "rows:write",
}
for _kind, _cap in _FLOW_IMPORTS.items():
    _register_flow_kind("flow-import", _kind, _cap, _flow_from_query)


# Streaming export socket endpoints.
_FLOW_EXPORTS = {
    "triples": "triples:read",
    "graph-embeddings": "graph-embeddings:read",
    "document-embeddings": "document-embeddings:read",
    "entity-contexts": "entity-contexts:read",
}
for _kind, _cap in _FLOW_EXPORTS.items():
    _register_flow_kind("flow-export", _kind, _cap, _flow_from_query)


# ---------------------------------------------------------------------------
# Enterprise IAM operations.
#
# These are additive — they register alongside the OSS IAM operations.
# When the OSS regime receives an unknown operation it returns an error;
# when the enterprise regime is running, it handles them.
# ---------------------------------------------------------------------------

for _op in (
    "create-group", "get-group", "list-groups",
    "update-group", "delete-group",
    "add-group-member", "remove-group-member", "list-group-members",
    "add-group-grant", "remove-group-grant", "list-group-grants",
    "add-user-grant", "remove-user-grant", "list-user-grants",
    "resolve-effective-permissions",
):
    register(Operation(
        name=_op,
        capability="iam:admin",
        resource_level=ResourceLevel.SYSTEM,
        extract_resource=_empty_resource,
        extract_parameters=_no_parameters,
    ))
