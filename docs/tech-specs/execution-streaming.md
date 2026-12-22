---
layout: default
title: "Execution Pipeline Streaming"
parent: "Tech Specs"
---

# Execution Pipeline Streaming

## Problem

Before streaming, execution DAG steps exchanged complete artifacts as
single Pulsar messages.  This broke when payloads exceeded Pulsar's
message size limit — remote actions returning large GeoJSON, bulk
tabular data, or paginated API results caused silent hangs because the
oversized message was never delivered and the downstream consumer
blocked on a Future that never resolved.

The immediate symptom was observed with Environment Agency flood
polygons: the remote action service produced a valid response, but it
never reached the action worker.  The client-side websocket `max_size`
(1 MB default) compounded the problem, but even after raising that
limit the Pulsar message size remained the binding constraint.

Beyond size limits, the single-message model forced the full payload
to be assembled in memory at every step boundary.  A pipeline that
fetches 50 k rows, redacts, joins, and synthesises would hold the
entire dataset at each stage.  Streaming removes that requirement.

## Design

### Uniform stream contract

Every handler operates on streams: stream-in, stream-out.  There is
no separate "batch" or "single-message" handler mode.

- A handler that needs the full input before producing output (LLM
  synthesis, tabular join) buffers internally — that is the handler's
  concern, not the framework's.  A `BufferingActionHandler` base
  class provides this pattern so each handler doesn't reimplement it.
- A handler that produces a single artifact (today's common case)
  emits one chunk with `is_final = true`.  This is a degenerate
  stream, not a special case.
- A handler that can process incrementally (redaction per row,
  feature-level GeoJSON transform) emits chunks as they are ready.

### Invocation model

Each execution of a handler is an **invocation**, identified by
`(run_id, step_id)`.  Invocations are stateful: the action worker
framework maintains a registry of live invocations, creates one on
first message, and routes subsequent messages to it.

The framework provides an **`Invocation`** handle to the handler on
each message.  The handle is purely transport and lifecycle — it
carries identity (`run_id`, `step_id`, `user_context`), tracks
per-port completion state, and provides methods to send output and
close ports.  The handler manages its own internal state however it
likes: a dict keyed by invocation ID, a database, whatever the
capability requires.

```python
class Invocation:
    """Transport/lifecycle handle provided by the framework."""

    run_id: str
    step_id: str
    user_context: UserContext
    flow: Callable         # service client accessor

    def input_final(self, port):
        """Check if a specific input port received is_final."""

    @property
    def inputs_complete(self):
        """True when the framework has signalled all inputs delivered."""

    async def send(self, port, artifact, is_final=False):
        """Send a chunk on an output port."""

    async def close(self, port=None):
        """Close an output port (or all).
        Shorthand for send with is_final=True and no artifact."""

    @property
    def all_outputs_closed(self):
        """True when every output port has sent is_final."""
```

**Lifecycle:**

1. First message for a `(run_id, step_id)` pair → framework creates
   the invocation, starts an idle timer, calls handler's `on_input`.
2. Subsequent messages → framework routes to the same invocation,
   resets the idle timer, calls `on_input`.
3. Framework tracks per-input-port `is_final` state automatically
   when it receives a message with `is_final=true`.
4. `inputs_complete` signal from orchestrator → framework calls
   handler's `on_inputs_complete`.
5. Handler sends output via `invocation.send()` at any time.
6. When all output ports are closed → framework tears down the
   invocation (removes from registry, cancels timer, signals
   completion to orchestrator).
7. If the idle timer fires (default 90 seconds) → framework calls
   `on_timeout`.  The handler can clean up or send an error.

### Handler interface

Handlers are singletons per capability — one instance handles many
concurrent invocations.  Internal per-invocation state is the
handler's responsibility.

Handlers do not receive `flow` or any direct reference to downstream
services.  The only way a handler communicates is through its declared
ports — `invocation.send()` for output, incoming messages for input.
The framework wires ports to Pulsar topics.  This keeps handlers
decoupled from transport and makes the port contract the single
integration surface.

```python
class ActionHandler:
    """Base class for all action handlers."""

    inputs = {}    # port declarations: {name: {"artifact-type": ...}}
    outputs = {}   # port declarations: {name: {"artifact-type": ...}}

    async def on_input(self, invocation, port, artifact, is_final):
        """A chunk arrived on an input port.

        Called once per incoming message.  The handler decides what
        to do: buffer the artifact, process it immediately, send
        output, or wait for more input.
        """
        pass

    async def on_inputs_complete(self, invocation):
        """All inputs have been delivered.

        Called when the orchestrator signals that all input ports
        have received their data.  For buffering handlers, this
        triggers processing.
        """
        raise NotImplementedError

    async def on_timeout(self, invocation):
        """Invocation idle too long.  Clean up or send error."""
        pass
```

### BufferingActionHandler

Convenience base class for handlers that cannot process incrementally.
Manages per-invocation input buffers internally and calls `process()`
when all input ports have received `is_final`.

```python
class BufferingActionHandler(ActionHandler):
    """Collects all input until inputs_complete is signalled,
    then calls process()."""

    async def process(self, invocation, inputs):
        """All inputs complete.

        `inputs` is {port: [artifacts]} — the collected chunks
        for each port, in arrival order.

        Return {port: artifact} for single-shot output, or use
        invocation.send() / invocation.close() directly for
        streaming output from complete input.
        """
        raise NotImplementedError
```

Most handlers (retrieval, synthesis, System 1) subclass
`BufferingActionHandler`.  Handlers that benefit from incremental
processing (redaction, chunking, transforms) subclass
`ActionHandler` directly.

### Orchestrator as message router

The orchestrator wires Pulsar topics between DAG steps and monitors
for completion or error on terminal edges.  It does not buffer,
mediate, or apply backpressure — Pulsar queues handle that natively.

For each DAG edge the orchestrator creates an invocation ID (the
existing `RequestResponseClient` mechanism) and sets it as a Pulsar
message property.  The receiving handler filters by invocation ID on
the shared queue — exactly how request/response multiplexing works
today, extended from one message per invocation to a stream.

The orchestrator always speaks streams.  It uses `request_stream()`
(already implemented on `RequestResponseClient`) to dispatch work
and collect results.  Completion of a step is signalled by `is_final`
on all output ports, not by a single response message.

### Fan-in via named input ports

Handlers that consume multiple upstream streams (merge, join) declare
named input ports.  Each port is a separate transport — `is_final`
on one port means that stream is done, independent of other ports.

Example: a spatial join handler declares ports `left` and `right`.
The orchestrator tags messages with the corresponding port name.
The handler consumes both, tracking per-port completion separately.

The planner binds DAG edges to port names when constructing the
plan.  Most handlers are 1-in → 1-out and use a single default port.

### Bidirectional streaming

Streams work in both directions — request and response.  When an
upstream step streams output into a downstream step's input, the
downstream step receives a stream of request chunks.  The
orchestrator routes output chunks from one step directly to input
chunks of the next — no full-payload assembly at any boundary.

A chunk flowing through a two-step sub-pipeline: A emits a chunk →
arrives on B's input stream → B processes it → B emits a chunk on
its output stream → arrives on C's input stream.

### Error model

- An error message is always the last message on a stream.  After
  an error, no more messages follow on that invocation ID + port.
- Producer failure: error chunk, then silence.
- Consumer failure: Pulsar bins remaining messages (no active
  consumer).
- Any error on any stream in a DAG run is a complete run failure —
  no graceful mid-stream recovery for now.  This matches the current
  behaviour where a step failure aborts the run.
- Timeout: framework calls `on_timeout`, handler sends error via
  invocation, framework tears down the invocation.

### Existing mechanisms reused

| Mechanism | Current use | Streaming use |
|---|---|---|
| `request_stream()` / `asyncio.Queue` | Triples, SPARQL query results | All handler I/O |
| Pulsar message property `id` | Invocation ID for request/response multiplexing | Same — one ID per stream, multiple messages |
| `is_final` field on response schemas | End-of-stream sentinel (triples, passthrough) | Same — last chunk on a port |
| Shared Pulsar topics per service type | Multiple clients share one topic, filtered by ID | Same — multiple DAG edges share one topic |

## Schema changes

### ActionResponse / RemoteActionResponse

Add `is_final` to support chunked responses:

```python
@dataclass
class ActionResponse:
    error: Error | None = None
    run_id: str = ""
    step_id: str = ""
    artifacts: str = ""
    is_final: bool = False
```

```python
@dataclass
class RemoteActionResponse:
    run_id: str = ""
    step_id: str = ""
    artifacts: str = ""
    error: Error | None = None
    is_final: bool = False
```

### ActionRequest / RemoteActionRequest

Add `is_final` and `port` for streaming input and fan-in:

```python
@dataclass
class ActionRequest:
    run_id: str = ""
    step_id: str = ""
    capability: str = ""
    params: str = ""
    user_context: UserContext | None = None
    is_final: bool = False
    port: str = ""
```

```python
@dataclass
class RemoteActionRequest:
    run_id: str = ""
    step_id: str = ""
    capability: str = ""
    params: str = ""
    user_context: UserContext | None = None
    is_final: bool = False
    port: str = ""
```

### Pulsar message properties

No new property keys.  The existing `id` property identifies the
stream.  Port name is in the message body (the `port` field above)
rather than a Pulsar property, keeping the multiplexing header
simple.

## Bill of materials

### Transport layer

- **ActionResponse / RemoteActionResponse**: add `is_final` field
- **ActionRequest / RemoteActionRequest**: add `is_final` and `port`
  fields

### Action worker framework

- **Invocation registry**: dict of live invocations keyed by
  `(run_id, step_id)`, created on first message, torn down when
  all output ports are closed or on timeout
- **Invocation handle**: lightweight object providing identity,
  per-port completion tracking, `send()` and `close()` methods
- **Idle timer**: per-invocation timer, reset on each message,
  fires `on_timeout` on expiry
- **ActionHandler base class**: `on_message(invocation, port,
  artifact, is_final)` and `on_timeout(invocation)`
- **BufferingActionHandler**: convenience subclass that collects
  per-port input buffers and calls `process(invocation, inputs)`
  when all input ports are final

### Remote action service

- Implements the same streaming contract as built-in handlers —
  receives streamed input and produces streamed output
- Chunk large responses with `is_final = false` on intermediate
  messages and `is_final = true` on the last
- Chunk granularity is service-specific: row-level for tabular,
  feature-level for GeoJSON, byte-range for text blobs

### Orchestrator

- Use `request_stream()` for all step dispatch
- For each DAG edge: allocate invocation ID, tag messages with port
  name, route output stream to downstream input stream
- Monitor terminal edges for `is_final` or error to determine run
  completion
- Fan-in: wire multiple upstream edges to distinct port names on the
  downstream handler's queue

### Handler migration

All existing handlers move to the streaming interface.  Most will
subclass `BufferingActionHandler` — their current `execute(inputs,
flow)` becomes `process(invocation, inputs)` with minimal changes.

Handlers that benefit from incremental processing subclass
`ActionHandler` directly:

| Handler | Base class | Notes |
|---|---|---|
| Retrieval (graph-rag, triples, etc.) | `BufferingActionHandler` | Single request → single response |
| LLM synthesis | `BufferingActionHandler` | Needs complete input; could stream LLM output later |
| System 1 (cloze, scoring, etc.) | `BufferingActionHandler` | Single request → single response |
| Tabular redact | `ActionHandler` | Row-level incremental processing |
| Tabular join | `BufferingActionHandler` | Needs both inputs complete |
| Chunking | `ActionHandler` | Can emit chunks incrementally |
| MCP tool | `BufferingActionHandler` | External tool call, single response |
| Remote actions | Streaming contract | Service-specific chunking |

### Planner

- Plan steps carry `output-transforms` and `input-transforms` from
  capability config — the planner attaches them, the orchestrator
  applies them
- `prepare_capabilities` advertises post-transform output types to
  the LLM so type-compatible wiring works without the LLM knowing
  about transforms
- Fixed params are injected by the planner after LLM params, hiding
  implementation details from the LLM prompt

## Design Decisions

1. **No flow access in handlers.**  Handlers communicate only through
   declared ports.  The framework wires ports to Pulsar topics and
   downstream services.  Passing `flow` to handlers would couple them
   to transport internals and indicate the port abstraction is leaking.

2. **Idle timeout: 90 seconds.**  Timeout is per-invocation and
   resets on each incoming message.

3. **`is_final` defaults to `False`.**  Streaming is the primary
   interface — every sender must explicitly mark the last chunk.
   There is no backward-compatible "single message" default; the
   execution pipeline has not shipped yet.

## Resolved Questions

1. **Orchestrator continuation with streaming.**  The orchestrator
   uses `asyncio.TaskGroup` to run all steps concurrently.  Ref
   edges provide implicit ordering — a downstream step blocks on
   `session.receive()` until its upstream source delivers data.
   Step results stream through as they're produced; there is no
   serialisation of intermediate state into continuation messages.
