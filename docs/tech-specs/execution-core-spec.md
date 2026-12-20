---
layout: default
title: "Execution Core — Technical Specification"
parent: "Tech Specs"
---

# Execution Core — Technical Specification

## Overview

The execution core is a distributed, streaming pipeline that
decomposes a natural-language goal into a DAG of typed steps and
executes them concurrently over Pulsar.  It sits alongside
TrustGraph's existing single-process agent loop, adding structured
execution with typed artifacts, concurrent step dispatch, and an
extensible capability registry.

Three services cooperate: the **orchestrator** receives goals and
drives execution, the **planner** decomposes goals into step DAGs
using an LLM, and the **action worker** dispatches steps to
capability handlers.  An optional **policy engine** provides access
control and redaction, and a mandatory **verification** service
validates output structure before delivery.

## Service Topology

| Service | Role |
|---|---|
| **Orchestrator** | Entry point.  Receives goals (or inline plans, or workflow names), calls the planner, executes the resulting DAG, streams terminal output to the caller. |
| **Planner** | Consumes a goal + capability registry, asks the LLM to produce a step DAG, validates it, and returns `ExecutionPlanStep` objects. |
| **Action Worker** | Dispatches steps to built-in or remote capability handlers.  Manages invocation lifecycle, streaming I/O, and idle timeouts. |
| **Policy Engine** | *(Optional.)* Evaluates plans and steps at five checkpoints (plan-preflight, step-ingress, artifact-ingress, step-egress, artifact-egress).  Returns ALLOW, DENY, FILTER (with redaction directives), or INLINE_POLICY (two-phase buffered evaluation) verdicts.  Disclosure model (SILENT/OPAQUE/TRANSPARENT) controls user-visible messages and explain triples.  See [execution-policy-verification.md](execution-policy-verification.md). |
| **Verification** | Mandatory structural validation.  Called on first chunk per output port before delivery.  Invalid artifacts block delivery.  Warnings emit explain triples.  See [execution-policy-verification.md](execution-policy-verification.md). |

All services communicate over Pulsar using request/response
multiplexing (message property `id` identifies the stream).

## Execution Modes

The orchestrator supports three operation modes, selected by the
`operation` field on `OrchestratorRequest`:

### `plan-execute` (default) — Goal to execution

The caller provides a natural-language `goal`.  The orchestrator
calls the planner to produce a DAG, optionally runs pre-flight
policy, then executes the plan.

### `execute-plan` — Inline plan

The caller provides a JSON plan directly in the `plan` field,
bypassing the planner.  Useful for testing, replaying known plans,
or external planners.

### `execute-workflow` — Stored workflow

The caller names a workflow (the `workflow` field) that was loaded
from config.  The orchestrator looks up the stored step list and
executes it.  Workflows are pushed to the orchestrator via the
config handler system (type `"workflow"`).

## Plan Wire Format

A plan is a JSON array of step objects.  Keys are hyphenated.
Params are either artifact dicts (literals) or `ref:` strings
(data-flow edges).

```json
[
  {
    "step-id": "1",
    "capability": "field-extraction",
    "action": "field-extraction",
    "depends-on": [],
    "params": {
      "state": {
        "artifact-type": "TextBlobArtifact",
        "artifact": {"text": "Alan Turing was British"}
      },
      "fields": {
        "artifact-type": "TextBlobArtifact",
        "artifact": {
          "text": "{\"name\": \"Name\", \"nationality\": \"Nationality\"}"
        }
      }
    },
    "output-transforms": {
      "extracted": {
        "mapping": {
          "name": "$.answers.name.[0]",
          "nationality": "$.answers.nationality.[0]"
        }
      }
    }
  },
  {
    "step-id": "2",
    "capability": "prompt",
    "action": "prompt",
    "depends-on": ["1"],
    "params": {
      "id": {
        "artifact-type": "TextBlobArtifact",
        "artifact": {"text": "describe-person"}
      },
      "variables": "ref:1:extracted"
    }
  }
]
```

### Step fields

| Field | Type | Description |
|---|---|---|
| `step-id` | string | Unique within the plan |
| `capability` | string | Capability name from the registry |
| `action` | string | Action handler name (may differ from capability) |
| `depends-on` | string[] | Step IDs that must complete first |
| `params` | dict | Port → artifact dict or `ref:STEP:OUTPUT` |
| `output-transforms` | dict | Port → transform spec (optional) |
| `input-transforms` | dict | Port → merge spec (optional) |

### Param values

- **Literal artifact**: `{"artifact-type": "TextBlobArtifact", "artifact": {"text": "..."}}`
- **Ref (data-flow edge)**: `"ref:1:extracted"` — resolved at runtime from step 1's `extracted` output port

## Artifact Types

Artifacts are typed JSON dicts.  Every artifact on the wire carries
an `artifact-type` string and an `artifact` body.

| Type | Body shape | Usage |
|---|---|---|
| `TextBlobArtifact` | `{"text": "..."}` | Prose, queries, identifiers |
| `SimpleRecordArtifact` | `{"key": "value", ...}` | Flat key-value records |
| `ExtractedFieldsArtifact` | `{"answers": {"field": [values]}, "model": "..."}` | Field extraction output |
| `TabularArtifact` | `{"columns": [...], "rows": [...]}` | Structured rows/columns |
| `SubgraphArtifact` | JSON-LD | RDF triples |

The type system is open — handlers can declare any type string.
The planner validates type compatibility on `ref:` edges at plan
time.

## Capability Config

Capabilities are JSON objects pushed to the planner via the config
handler system (type `"planner-capability"`).  Each capability
declares its ports, transforms, and fixed params.

```json
{
  "name": "extract-person-fields",
  "type": "tool",
  "description": "Extract name and nationality from text",
  "action": "field-extraction",
  "inputs": [
    {"port": "state", "artifact_type": "TextBlobArtifact"},
    {"port": "fields", "artifact_type": "TextBlobArtifact"}
  ],
  "outputs": [
    {"port": "extracted", "artifact_type": "ExtractedFieldsArtifact"}
  ],
  "fixed-params": {
    "fields": "{\"name\": \"Name\", \"nationality\": \"Nationality\"}"
  },
  "output-transforms": {
    "extracted": {
      "mapping": {
        "name": "$.answers.name.[0]",
        "nationality": "$.answers.nationality.[0]"
      }
    }
  }
}
```

### LLM / Planner separation

The LLM's job is to choose capabilities and wire them together
based on type-compatible connections.  Everything else — transforms,
fixed params, action resolution — is handled by the planner and
orchestrator.

When presenting capabilities to the LLM:

- **Fixed-param ports** are hidden from the LLM's input list
- **Post-transform output types** are advertised instead of raw
  types (e.g. `SimpleRecordArtifact` instead of
  `ExtractedFieldsArtifact`)
- **Action mapping** is resolved from capability config, not by the
  LLM

This keeps the LLM's prompt clean — it sees composable
capabilities with compatible types, not implementation details.

## Transform System

Transforms bridge type mismatches between handler outputs and
downstream inputs without the LLM needing to know about them.

### Output transforms

Applied by the orchestrator after a handler emits output.  Uses
JSONPath to extract fields from the raw artifact into a new typed
artifact.

```json
{
  "mapping": {
    "name": "$.answers.name.[0]",
    "nationality": "$.answers.nationality.[0]"
  },
  "to": "SimpleRecordArtifact"
}
```

The `to` field defaults to `SimpleRecordArtifact` when omitted.
JSONPath paths that match nothing produce no field in the output.

### Input transforms

Merge multiple upstream artifacts into a single artifact before
delivering to a handler port.  Each field pulls from a virtual
port's buffered data.

```json
{
  "fields": {
    "name": {"from-port": "vp-name"},
    "city": {"from-port": "vp-loc", "path": "$.address.city"}
  }
}
```

Virtual ports are buffered by the orchestrator.  When all fields
are ready, the assembled `SimpleRecordArtifact` is delivered to
the real port.

## Action Worker

### Invocation model

Each step execution is an **invocation** identified by
`(run_id, step_id)`.  The action worker maintains a registry of
live invocations, creates one on first message, and routes
subsequent messages to it.

The **Invocation** handle provides:

- Identity: `run_id`, `step_id`, `user_context`
- Per-port completion tracking
- `send(port, artifact, is_final)` for output
- `close(port)` to close output ports
- `flow` accessor for downstream service clients

### Lifecycle

1. First message for a `(run_id, step_id)` → create invocation,
   start idle timer, deliver input
2. Subsequent messages → route to invocation, reset timer, deliver
3. `inputs_complete` signal → handler processes collected input
4. Handler sends output via `invocation.send()` at any time
5. All output ports closed → teardown (remove from registry,
   cancel timer)
6. Idle timeout (90s default) → `on_timeout`, then teardown

### Handler types

**`ActionHandler`** — base class for all handlers.  Receives
per-message callbacks.

```python
class ActionHandler:
    inputs = {}    # {port_name: {"artifact-type": "..."}}
    outputs = {}

    async def on_input(self, invocation, port, artifact, is_final):
        ...
    async def on_inputs_complete(self, invocation):
        ...
    async def on_timeout(self, invocation):
        ...
```

**`BufferingActionHandler`** — convenience base for handlers that
need all input before producing output.  Buffers per-port input
and calls `process(invocation, inputs)` when inputs are complete.

Most handlers subclass `BufferingActionHandler`.  Handlers that
benefit from incremental processing (transforms, chunking)
subclass `ActionHandler` directly.

### Built-in handlers

| Handler | Action name | Category |
|---|---|---|
| LLM synthesis | `llm-synthesis` | Generation |
| Text completion | `text-completion` | Generation |
| Prompt template | `prompt` | Generation |
| Image to text | `image-to-text` | Generation |
| Graph RAG query | `graph-rag-query` | Retrieval |
| Document RAG query | `document-rag-query` | Retrieval |
| Knowledge retrieval | `knowledge-retrieval` | Retrieval |
| Triples query | `triples-query` | Retrieval |
| SPARQL query | `sparql-query` | Retrieval |
| Entity triples query | `entity-triples-query` | Retrieval |
| Graph embeddings query | `graph-embeddings-query` | Retrieval |
| Concept extraction | `concept-extraction` | Retrieval |
| Field extraction | `field-extraction` | Extraction |
| Extract definitions | `extract-definitions` | Extraction |
| Extract relationships | `extract-relationships` | Extraction |
| Extract ontology | `extract-ontology` | Extraction |
| Query formulation | `query-formulation` | Extraction |
| Cloze | `cloze` | System 1 |
| Decision scoring | `decision-scoring` | System 1 |
| Rerank | `rerank` | Transform |
| Tabular redact | `tabular-redact` | Transform |
| Document decode | `document-decode` | Processing |
| Chunk | `chunk` | Processing |
| Query spec join | `query-spec-join` | Processing |
| Query spec summarise | `query-spec-summarise` | Processing |
| MCP tool | `mcp-tool` | External |

### Remote actions

External services register as remote actions via config (type
`"remote-action"`).  Each declares Pulsar request/response topics
and port contracts.  The action worker proxies invocations to them
through `RemoteActionHandler`.

## Orchestrator Execution

### Concurrent step dispatch

All steps launch concurrently via `asyncio.TaskGroup`.  Data
dependencies are enforced implicitly: a step blocks on
`session.receive()` until its upstream ref sources have delivered
data.

### Data flow

1. **Literal params** are delivered to ports immediately on step
   start
2. **Ref params** create edges: when a source step emits output on
   a named port, the orchestrator routes it to the target step's
   input port
3. **Output transforms** are applied inline before routing
4. **Input transforms** buffer virtual ports and assemble when
   complete
5. **`inputs_complete`** is sent to a step only when all its ref
   sources have finalized

### Terminal step detection

Steps whose `step-id` is never referenced by another step's `ref:`
params are terminal.  Their output is streamed to the caller as
`OrchestratorResponse` messages.  The plan is complete when all
terminal steps have sent `is_final`.

### Error handling

Any step failure aborts the entire plan.  The orchestrator catches
`ExceptionGroup` from the `TaskGroup`, cleans up sessions, and
sends an error response.

## Streaming

Every handler operates on streams.  There is no separate batch
mode.

- A handler that needs complete input (LLM synthesis, joins)
  subclasses `BufferingActionHandler` and buffers internally
- A handler that produces a single artifact emits one chunk with
  `is_final=True` — a degenerate stream, not a special case
- A handler that processes incrementally (transforms, chunking)
  emits chunks as they're ready

Streams work in both directions — a step's output stream feeds
directly into the next step's input stream through the
orchestrator.  No full-payload assembly at step boundaries.

### Wire protocol

Messages carry `is_final` (boolean) and `port` (string) fields.
The existing Pulsar message property `id` identifies the stream.
Completion of a step is signalled by `is_final` on all output
ports.

See [execution-streaming.md](execution-streaming.md) for the full
streaming design including schema changes and the bill of
materials.

## Schema

### Key dataclasses

**`ExecutionPlanStep`** — planner output, one step in the DAG:

```python
@dataclass
class ExecutionPlanStep:
    step_id: str = ""
    capability: str = ""
    action: str = ""
    depends_on: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    output_transforms: dict = field(default_factory=dict)
    input_transforms: dict = field(default_factory=dict)
```

**`OrchestratorRequest`** — entry point for all three execution
modes:

```python
@dataclass
class OrchestratorRequest:
    run_id: str = ""
    goal: str = ""
    user_context: UserContext | None = None
    operation: str = "plan-execute"  # plan-execute | execute-plan | execute-workflow
    plan: str = ""               # JSON plan for execute-plan
    workflow: str = ""           # config key for execute-workflow
```

**`OrchestratorResponse`** — streamed output from terminal steps:

```python
@dataclass
class OrchestratorResponse:
    error: Error | None = None
    run_id: str = ""
    plan_id: str = ""
    step_id: str = ""
    artifacts: dict = field(default_factory=dict)
    is_final: bool = False
```

## Plan Validation

The planner validates every plan before returning it:

1. **Capability check** — every step references a known capability
2. **Dependency check** — `depends-on` references valid step IDs
3. **Ref validation** — `ref:STEP:OUTPUT` references valid steps
   and known output ports
4. **Type compatibility** — source output type must match target
   input type (including post-transform types)

Type checking supports union types (list of type strings) and
handles the transform-aware case: if a step has an output
transform, the post-transform type is used for validation, not the
raw handler output type.

## Config System

Both the planner (capabilities) and orchestrator (workflows) use
push-based config via `register_config_handler(handler, types=[...])`.
When config is updated in the config service, handlers receive the
new config keyed by type and workspace.

Remote actions are pushed to the action worker the same way (type
`"remote-action"`).

## Metrics

The orchestrator exports Prometheus metrics:

| Metric | Type | Description |
|---|---|---|
| `tg_orchestrator_duration_seconds` | Histogram | Total plan execution time |
| `tg_orchestrator_step_duration_seconds` | Histogram | Per-step latency, labeled by capability |
| `tg_orchestrator_step_total` | Counter | Steps executed, labeled by status |
| `tg_orchestrator_plan_fail_total` | Counter | Failed plans, labeled by reason |

## Future Directions

These are areas identified for future development.  They are
directional, not commitments — the actual design will be shaped by
what we learn from real usage.

- **Policy integration** — ✅ implemented.  Five checkpoints,
  ALLOW/DENY/FILTER/INLINE_POLICY verdicts, strip/mask redaction,
  disclosure model (SILENT/OPAQUE/TRANSPARENT), semantic explain
  triples.  See
  [execution-policy-verification.md](execution-policy-verification.md)
- **Verification** — ✅ implemented.  Mandatory structural validation
  on first chunk per output port.  Explain triples for warnings and
  errors.  See
  [execution-policy-verification.md](execution-policy-verification.md)
- **Provenance** — ✅ implemented.  See
  [execution-explainability.md](execution-explainability.md) for the
  three-tier explainability model with PROV-O linkage
- **Re-planning** — when a step fails, the orchestrator could
  invoke the planner to produce a revised plan rather than aborting
- **Dynamic plan mutation** — inserting or reordering steps
  mid-execution based on intermediate results
- **REQUIRE_APPROVAL** — human-in-the-loop gating.  Needs async
  hold, notification, resume, and plan checkpoint/restart
  infrastructure
- **Richer redaction** — row-level filtering, SubgraphArtifact
  triple filtering, generalise/synthetic-replace methods
- **Tier 2/3 verification** — content-level PII detection
  (regex/NER), LLM-based semantic checks
