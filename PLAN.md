# Execution Pipeline Streaming — Implementation Plan

Full implementation of streaming action workers, from schema changes
through to orchestrator integration.  Spec:
`docs/tech-specs/execution-streaming.md`

---

## Phase 1: Vertical Slice

Minimal end-to-end streaming through the action worker framework,
tested with llm-synthesis and the tg-invoke-action CLI.  Proves the
design works before migrating everything else.

### 1.1. Schema changes

Add `is_final: bool = False` and `port: str = ""` to all four
request/response dataclasses:

- `trustgraph-base/trustgraph/schema/action.py`
  — `ActionRequest`, `ActionResponse`
- `trustgraph-base/trustgraph/schema/remote_action.py`
  — `RemoteActionRequest`, `RemoteActionResponse`

### 1.2. Invocation handle

New class, likely `trustgraph-base/trustgraph/base/invocation.py`:

- Holds `run_id`, `step_id`, `user_context`
- Tracks per-input-port `is_final` state
- Tracks per-output-port closed state
- `input_complete(port=None)` — query input port state
- `send(port, artifact, is_final=False)` — send output chunk
- `close(port=None)` — close output port(s)
- Needs a reference to the producer/flow to actually send messages

### 1.3. ActionHandler base class

Rewrite `trustgraph-flow/trustgraph/execution/action_worker/common.py`:

- `on_message(invocation, port, artifact, is_final)` replaces
  `execute(inputs, flow)`
- `on_timeout(invocation)` — idle cleanup hook
- Keep `inputs` / `outputs` port declarations (same shape)
- Keep helper functions (`get_param`, `format_tabular`, etc.)

### 1.4. BufferingActionHandler

New class in `common.py` (or own file):

- Subclasses `ActionHandler`
- Implements `on_message`: collects chunks per-port in internal
  `{invocation_id: {port: [artifacts]}}` buffer
- When all declared input ports have received `is_final`, calls
  `process(invocation, inputs)`
- `process()` returns `{port: artifact}` for single-shot output,
  or uses `invocation.send()` / `invocation.close()` directly
- Implements `on_timeout`: cleans up buffer for that invocation

### 1.5. ActionService rewrite

Rewrite `trustgraph-base/trustgraph/base/action_service.py`:

- Invocation registry: `dict` keyed by `(run_id, step_id)`
- `on_message`: look up or create invocation, extract `port` and
  `is_final` from request, call handler's `on_message`
- Idle timer: per-invocation `asyncio` timer, reset on each message,
  fires handler's `on_timeout` on expiry
- Teardown: when all output ports closed, remove from registry,
  cancel timer
- Handler lookup: same capability dispatch as today, but handlers
  now receive invocations instead of single requests

### 1.6. Migrate llm-synthesis handler

`trustgraph-flow/trustgraph/execution/action_worker/synthesis.py`:

- Change base class to `BufferingActionHandler`
- Rename `execute(inputs, flow)` to `process(invocation, inputs)`
- `inputs` shape changes: `{port: [artifacts]}` instead of
  `{name: artifact}` — for single-chunk inputs each list has one
  element, so `inputs["goal"][0]` etc.
- LLM call: handler sends output via `invocation.send()` on output
  ports — no direct flow access needed.  The action worker framework
  wires ports to downstream services internally

### 1.7. Handler registry

`trustgraph-flow/trustgraph/execution/action_worker/handlers.py`:

- Comment out all handlers except `llm-synthesis`
- Keep imports commented so they're easy to restore

### 1.8. Gateway translator

`trustgraph-flow/trustgraph/gateway/dispatch/action.py`:

- `from_response` must return `fin=True` when `response.is_final`
  is True (or when error)
- `ServiceRequestor.process()` already handles the streaming path
  via `request_stream()` + `responder` callback — just need the
  `fin` flag to come through correctly

### 1.9. tg-invoke-action CLI

`trustgraph-cli/trustgraph/cli/invoke_action.py`:

- Currently uses `_send_request_sync` (single response)
- Switch to streaming variant to display chunks as they arrive
- For the llm-synthesis case (BufferingActionHandler), output will
  still be a single chunk — but the transport path exercises streaming

### 1.10. Unit tests for Phase 1

- Invocation lifecycle: create, receive messages, port tracking,
  close, teardown
- BufferingActionHandler: buffering, process call on all-ports-final
- ActionService: invocation registry routing, timeout
- LlmSynthesisHandler: works under new interface

---

## Phase 2: Migrate All Built-in Handlers

Move every handler to the streaming interface.  Mostly mechanical
for BufferingActionHandler; a few get true incremental streaming.

### 2.1. BufferingActionHandler migrations

Each handler: change base class, rename `execute` → `process`,
adapt `inputs` dict shape.  One at a time, re-enable in registry,
test.

| Handler | Module |
|---|---|
| concept-extraction | `retrieval.py` |
| knowledge-retrieval | `retrieval.py` |
| graph-rag-query | `retrieval.py` |
| graph-embeddings-query | `retrieval.py` |
| entity-triples-query | `retrieval.py` |
| document-rag-query | `retrieval.py` |
| triples-query | `retrieval.py` |
| sparql-query | `retrieval.py` |
| cloze | `system1.py` |
| decision-scoring | `system1.py` |
| field-extraction | `system1.py` |
| document-decode | `decoding.py` |
| extract-definitions | `extraction.py` |
| extract-relationships | `extraction.py` |
| extract-ontology | `extraction.py` |
| mcp-tool | `mcp_tool.py` |
| query-formulation | `query_formulation.py` |
| query-spec-join | `query_spec_join.py` |
| query-spec-summarise | `query_spec_summarise.py` |
| tabular-join | `transform.py` |

### 2.2. Incremental streaming handlers

Convert to `ActionHandler` (not Buffering) for true row/chunk-level
streaming:

| Handler | Module | Streaming behaviour |
|---|---|---|
| tabular-redact | `transform.py` | Row-level: emit redacted rows as they arrive |
| chunk | `chunking.py` | Emit chunks incrementally |

### 2.3. Handler tests

- Unit tests for each migrated handler under new interface
- Verify port declarations match expected artifact types

---

## Phase 3: Remote Action Streaming

Remote action services get the full streaming contract — streamed
input, chunked output.

### 3.1. RemoteActionService base class

`trustgraph-base/trustgraph/base/remote_action_service.py`:

- Rewrite `on_request` to use invocation model (same pattern as
  ActionService)
- Subclasses implement `on_message(invocation, port, artifact,
  is_final)` instead of `execute(inputs, user_context)`
- Provide `BufferingRemoteActionHandler` convenience base (or reuse
  `BufferingActionHandler` if the interface is compatible)

### 3.2. RemoteActionClient streaming

`trustgraph-base/trustgraph/base/remote_action_client.py`:

- Replace `call()` (single request/response) with streaming
  interface
- Use `request_stream()` instead of `request()`
- Support sending multiple request chunks (streamed input to
  remote service)
- Action worker's `_execute_remote` uses the streaming client

### 3.3. Update action worker remote dispatch

`trustgraph-flow/trustgraph/execution/action_worker/service.py`:

- `_execute_remote` becomes streaming-aware: forwards chunks from
  remote action service through to invocation output ports
- Remove single-response assumption

### 3.4. Remote action tests

- Unit tests for streaming remote action client
- Integration test: action worker → remote action service → back

---

## Phase 4: Orchestrator Streaming

The orchestrator speaks streams end-to-end: dispatches work via
`request_stream()`, routes output streams from one step to input
streams of the next.

### 4.1. Step dispatch

`trustgraph-flow/trustgraph/execution/orchestrator/service.py`:

- `_execute_step` uses `request_stream()` instead of single
  `request()` for action dispatch
- Collects streamed results, tracks per-step completion via
  `is_final`

### 4.2. Inter-step stream routing

- Output stream from step A routed directly to input stream of
  step B (no full-artifact reassembly at the boundary)
- For each DAG edge: allocate invocation ID, tag messages with
  port name, forward chunks
- Fan-in: multiple upstream edges map to distinct port names on
  the downstream step

### 4.3. Completion detection

- Step complete = `is_final` received on all output ports
- Plan complete = all terminal steps complete
- Error on any stream = run failure (existing behaviour)

### 4.4. Continuation messages

- `_on_continuation` logic needs to handle partially-streamed
  step results — may need to rethink how `step_results` is
  serialised in the continuation `OrchestratorRequest`
- Streaming steps that produce many chunks: results accumulate
  until `is_final`, then step marked complete

### 4.5. Orchestrator tests

- Unit tests for stream-based step dispatch
- Inter-step routing tests (A → B pipeline)
- Fan-in tests (A + B → C)
- Completion detection with streaming steps

---

## Design Decisions

### No flow access in handlers

Handlers don't receive `flow`.  The right abstraction is that
handlers receive input on ports and send output on ports — the
framework wires ports to Pulsar topics / downstream services.
Handlers that currently call downstream services via
`flow("text-completion-request")` will instead send on an output
port; the action worker framework routes it.  This keeps handlers
decoupled from transport.

### Invocation idle timeout: 90 seconds

Default 90s.  Action workers are multi-threaded (configurable
concurrency), so a few blocked invocations timing out won't freeze
the system.  Can be overridden per-handler if needed.

## Open Design Questions

### Orchestrator continuation with streaming

The current orchestrator serialises step results into JSON on
continuation messages.  With streaming, intermediate chunks shouldn't
be serialised into continuations — only the final assembled result
(or a reference to it).  Needs design thought in Phase 4.
