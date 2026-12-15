# Execution Explainability

## Problem Statement

The execution layer (orchestrator, action worker, planner) produces no
explainability data.  When a user submits a goal like "extract knowledge
from this document," they cannot see:

1. **What the plan was** — which steps were chosen, what actions they use,
   how they connect.
2. **Where execution is** — which steps are running, which are done, how
   many inputs a step has processed out of how many.
3. **What happened inside a step** — why did extraction return these
   triples, what ontology subset was selected, what did the LLM see.

The existing RAG and agent services emit rich explainability traces
(Question → Grounding → Exploration → Focus → Synthesis), but these are
disconnected from the execution layer.  There is no way to see the trace
for a specific step within a specific plan run.

### What we want

A caller invoking the orchestrator should be able to see, live and after
the fact:

- The plan that was produced.
- Step-by-step progress (started, 17/30 inputs processed, complete,
  failed).
- Per-step detail from the underlying services.

### Mechanism

Explainability data flows as triples on `explain` output ports — the same
composable port mechanism used for graph data and provenance.  The plan
wires the explain output to the response stream (live visibility), a graph
writer (persistent trace), or both.  No special-case graph writing in the
action worker.

Three contracts:

- **Handler → Orchestrator**: lightweight per-input-processed signals.
- **Orchestrator → Caller**: assembled plan + progress, streamed live.
- **Graph persistence**: the same triples, routed to the triple store for
  async study.

### Constraints

- Action handlers should not need to know the big picture (total counts,
  plan position).
- Existing services that write explainability directly to the graph need
  a transition path (flag to return triples instead).
- The existing `prov:wasDerivedFrom` DAG model works for linking
  plan → steps → action detail.


## Conceptual Model

Three tiers of information, each expanding on the previous.  You cannot
make sense of step progress without the plan, and action detail only
means something in the context of the step it belongs to.

### Design principle: abstract reasoning language

A key design decision from the existing explainability model: events are
named after abstract human reasoning concepts, not implementation
details.  GraphRAG's explainability does not say "ran vector search, then
cross-encoder reranking, then LLM generation."  It says the system
*grounded* the question, *explored* the knowledge, *focused* on the
relevant edges, and *synthesised* an answer.

The execution layer follows the same principle.  Tier 1 (plan) and
tier 2 (progress) already use natural language: humans form plans, work
steps, and track progress.  For tier 3 (action detail), the execution
layer inherits whatever abstract vocabulary the underlying service
defines — it does not invent its own names for what the services do
internally.  GraphRAG speaks in Grounding/Exploration/Focus/Synthesis.
Extraction would define its own concepts (ontology selection, entity
extraction, etc.).  The orchestrator links the step to the service's
trace; the service owns the language.

Three tiers of information, each building on the one above.

### Tier 1: The Plan

The orchestrator receives a goal and produces a plan.  The plan is a DAG
of steps — each step names an action and describes how data flows between
steps.

What the caller learns:

- **Goal** — the original request that started the run.
- **Steps** — an ordered set of steps, each with a name and an action
  type (e.g. "extract-ontology", "graph-rag-query", "llm-synthesis").
- **Dependencies** — which steps feed into which.  Step 2 might depend
  on step 1's output.
- **Wiring** — which output port of one step connects to which input
  port of the next.

This is emitted once, when the plan is ready, before execution begins.

### Tier 2: Execution Progress

As the plan executes, the caller learns about each step's lifecycle:

- **Started** — the step has begun accepting inputs.
- **Progress** — how many units of work the step has processed.  For a
  step processing 40 chunks, the caller sees "17/40 processed."  The
  handler emits a lightweight "done one" signal per input processed.
  The orchestrator knows the total (it dispatched the inputs) and
  assembles the fraction.
- **Completed** — the step finished successfully, with timing.
- **Failed** — the step failed, with an error description.

Progress is streamed as it happens.  The caller does not wait for the
run to finish to see where things stand.

### Tier 3: Action Detail

Each step invokes an underlying service (extraction, ontology lookup,
GraphRAG, LLM synthesis, etc.).  These services produce their own
explainability traces describing *how* they arrived at their result.

For example, a GraphRAG query step produces:

- Which concepts were extracted from the question (grounding).
- How many edges/chunks were retrieved (exploration).
- Which edges were selected and scored (focus).
- What the LLM saw and what it produced (synthesis).

An extraction step might produce:

- Which ontology subset was selected and why.
- What the LLM was prompted with.
- What entities and relationships were extracted.

This detail is linked to the step it belongs to, so the caller can drill
down from "step 3 completed in 2.1s" into "here's exactly what the
GraphRAG service did during step 3."

### How the tiers connect

The tiers form a DAG linked by provenance:

```
Goal
 └─ Plan
      ├─ Step 1 progress (started → 12/40 → 40/40 → complete)
      │    └─ Action detail (ontology selection, LLM prompts, ...)
      ├─ Step 2 progress (started → complete)
      │    └─ Action detail (GraphRAG trace: grounding → exploration → ...)
      └─ Step 3 progress (started → failed)
           └─ Action detail (partial — what happened before the failure)
```

Each level is independently useful:

- **Plan only** — "what will happen" before it starts.
- **Plan + progress** — live monitoring, progress bars, ETA.
- **Plan + progress + detail** — full post-hoc analysis, debugging.

### Output ports

The plan declares two explicit explain output ports:

- **`explain`** — orchestrator-level.  Plan structure (tier 1) and step
  progress (tier 2).  Always lightweight, always useful.  This is what
  you need for a progress-bar experience.
- **`explain-detail`** — action-level.  The per-step service traces
  (tier 3).  Potentially large, optional.  This is what you need for
  post-hoc analysis and debugging.

Each action handler has its own `explain` output port.  The plan wires
those action-level ports to the plan's `explain-detail` output.  The
orchestrator injects plan structure and step progress into the plan's
`explain` output — this comes from the orchestrator itself, not from
any action.

### Routing

The caller decides what to do with each port:

- Wire `explain` to the response stream for live progress.
- Wire `explain-detail` to a graph writer for persistent traces.
- Wire both to both for full live visibility and durable storage.
- Wire neither for lightweight mode with no explainability overhead.

A typical setup might stream `explain` to the caller (live progress)
and persist `explain-detail` to the graph (async study) without
cluttering the live stream with action-level detail.


### Provenance linkage

All three tiers are connected by `prov:wasDerivedFrom`, the same
provenance relationship used in the existing explainability model.

**Tier 2 → Tier 1:** Each step execution entity links back to the Plan
via `prov:wasDerivedFrom`.

**Tier 3 → Tier 2:** The root of an action's trace (e.g. a GraphRAG
Question) links back to its step execution entity via
`prov:wasDerivedFrom`.  That is the entry point — follow one link down
from the step and you are in the service's trace.

**Within Tier 3:** A single action may emit multiple events.  GraphRAG
emits Question → Grounding → Exploration → Focus → Synthesis, chained
by `prov:wasDerivedFrom`.  This chain already exists today.

**Cross-action:** Action traces do not link to each other directly.
The connection between actions is held at the plan level — the plan
declares that step 2 depends on step 1.  To understand what fed into
a GraphRAG query, you go up to the plan, see the dependency, and drill
into the upstream step's trace.

The plan is the spine.  Tier 2 hangs off it.  Tier 3 hangs off tier 2.

```
Plan
  │
  ├─ Step 1 execution ←── derived from ── Plan
  │    └─ Extraction trace root ←── derived from ── Step 1
  │          └─ Ontology selection ←── derived from ── trace root
  │          └─ Entity extraction ←── derived from ── selection
  │
  ├─ Step 2 execution ←── derived from ── Plan
  │    └─ GraphRAG Question ←── derived from ── Step 2
  │          └─ Grounding ←── derived from ── Question
  │          └─ Exploration ←── derived from ── Grounding
  │          └─ Focus ←── derived from ── Exploration
  │          └─ Synthesis ←── derived from ── Focus
```


## Entity Model

### Classes

**ExecutionRun** — the top-level entity representing a single invocation
of the orchestrator.  Created when the orchestrator receives a goal.
Carries the goal text and a timestamp.

**ExecutionPlan** — the plan produced for a run.  Describes the steps
that will execute and how they connect.  Derived from the ExecutionRun.
Created once, before execution begins.

**PlannedStep** — a single step within a plan.  Each step has an
identifier, an action type (e.g. "extract-ontology", "graph-rag-query"),
and a position in the execution order.  A step may depend on other steps.
Linked to the ExecutionPlan.

**StepExecution** — the runtime lifecycle of a single step.  Created when
the step starts.  Updated as it progresses and when it completes or
fails.  Derived from the ExecutionPlan.  Carries status, timing, and
progress counts.

### Properties

**goal** — the original request text that started the run.  Belongs to
ExecutionRun.

**runId** — a unique identifier for the run.  Belongs to ExecutionRun.

**startedAtTime** — when the entity was created (using the existing
PROV-O predicate).  Belongs to ExecutionRun and StepExecution.

**action** — the action type a step will invoke.  Belongs to
PlannedStep.

**stepId** — the step's identifier within the plan.  Belongs to
PlannedStep and StepExecution.

**stepOrder** — the step's position in the execution sequence.  Belongs
to PlannedStep.

**dependsOn** — links a PlannedStep to another PlannedStep it depends
on.  Expresses the DAG structure.

**planStep** — links an ExecutionPlan to its PlannedSteps.

**status** — the current state of a step: "started", "running",
"complete", or "failed".  Belongs to StepExecution.

**processed** — the number of inputs the step has processed so far.
Belongs to StepExecution.

**total** — the total number of inputs dispatched to the step.  Belongs
to StepExecution.  Set by the orchestrator once known.

**durationMs** — how long the step took, in milliseconds.  Belongs to
StepExecution.  Set on completion.

**error** — a description of what went wrong.  Belongs to StepExecution.
Set on failure.

### Provenance relationships

- ExecutionPlan is **derived from** ExecutionRun.
- PlannedStep is **linked to** ExecutionPlan via planStep.
- PlannedStep may **depend on** other PlannedSteps.
- StepExecution is **derived from** ExecutionPlan.
- Action-level trace roots (e.g. a GraphRAG Question) are **derived
  from** their StepExecution.

All "derived from" relationships use the existing `prov:wasDerivedFrom`
predicate.


## Execution Progress

### Handler signal

When an action handler finishes processing one input, it emits a
lightweight signal on its `explain` output port.  The signal carries no
counts — just "done one."  The handler does not need to know how many
inputs there are in total or where it sits in the plan.

### Orchestrator aggregation

The orchestrator maintains per-step progress state:

- **Dispatched** — incremented each time the orchestrator sends an
  input to the step.  This is the denominator.
- **Processed** — incremented each time the orchestrator receives a
  "done one" signal from the step's explain port.  This is the
  numerator.
- **Final** — a flag set when the upstream step completes, meaning no
  more inputs are coming.  Until this flag is set, the total is
  provisional ("at least N").

The orchestrator emits assembled progress on its own `explain` port as
StepExecution updates.  The caller sees a stream like:

```
Step 2: processed 6 of 12         ← upstream still producing
Step 2: processed 12 of 20        ← more inputs arrived
Step 2: processed 21 of 30        ← upstream complete, total now final
Step 2: processed 30 of 30        ← step complete
```

### Streaming

Progress updates are streamed as they happen.  The orchestrator does
not wait for a step to finish before emitting progress.  Each "done
one" signal from the handler triggers an updated StepExecution emission
on the orchestrator's `explain` port.

For steps that process many inputs (e.g. 1000 chunks), the orchestrator
may batch progress updates — emitting every N signals rather than on
every one — to avoid flooding the explain stream.  The final count is
always emitted.


## Action-Level Explainability

### What actions emit

Every action handler emits a structured JSON-LD explain detail node
on its `explain` output port when it finishes processing.  The node
describes what the handler did — timing, key parameters, result
metrics — as a self-contained provenance entity.

The node structure follows a consistent pattern:

```json
{
  "@id": "<base_uri>/<handler-suffix>",
  "@type": [
    "http://www.w3.org/ns/prov#Entity",
    "https://trustgraph.ai/ns/<HandlerType>"
  ],
  "http://www.w3.org/2000/01/rdf-schema#label": [
    {"@value": "Human-readable label"}
  ],
  "http://www.w3.org/ns/prov#wasDerivedFrom": [
    {"@id": "<parent_uri>"}
  ],
  "https://trustgraph.ai/ns/durationMs": [
    {"@value": "1234"}
  ]
}
```

**Base URI construction.** When the orchestrator dispatches a step, it
passes the step execution URI as `parent_uri`.  The handler appends a
suffix (e.g. `/llm-synthesis`, `/sparql-query`) to form the detail
node's `@id`.  When invoked directly (no orchestrator), the handler
falls back to `urn:tg:action:{run_id}:{step_id}`.

**Conditional provenance linkage.** The `prov:wasDerivedFrom` triple
is only emitted when `parent_uri` is present.  Direct invocations
(e.g. via `tg-invoke-action`) produce explain detail without the
linkage — the detail is still useful standalone.

**Text capping.** Long text fields (prompts, queries, context) are
capped at `explain_text_limit` characters (default 1000, configurable
as a flow parameter).  Capped text includes a suffix showing the
original length: `"... [4523 chars]"`.

### Detail node properties

All handlers emit `durationMs`.  Additional properties vary by handler
type, using the `https://trustgraph.ai/ns/` namespace.  All values are
JSON-LD literals (`{"@value": "..."}`) — counts and durations are
stringified numbers.

### Handler reference

| Handler | URI suffix | `@type` | Key properties |
|---|---|---|---|
| LLM synthesis | `/llm-synthesis` | `Synthesis` | systemPrompt, context, goal, prompt, promptLength, inToken, outToken, llmModel, inputPorts |
| Text completion | `/text-completion` | `TextCompletion` | prompt, system, promptLength, inToken, outToken, llmModel |
| Image to text | `/image-to-text` | `ImageToText` | mimeType, imageLength, prompt, system, inToken, outToken, llmModel |
| Extraction | `/extraction` | `Extraction` | extractor, inputLength, tripleCount, entityContextCount, provenanceTripleCount, documentId |
| SPARQL query | `/sparql-query` | `SparqlQuery` | query, collection, queryLimit, resultCount |
| Entity triples query | `/entity-triples-query` | `EntityTriplesQuery` | entityCount, direction, collection, queryLimit, resultCount |
| Triples query | `/triples-query` | `TriplesQuery` | querySubject, queryPredicate, queryObject, collection, queryLimit, resultCount |
| Concept extraction | `/concept-extraction` | `ConceptExtraction` | query, conceptCount |
| Knowledge retrieval | `/knowledge-retrieval` | `KnowledgeRetrieval` | conceptCount, seedEntityCount, collection, edgeCount |
| Graph embeddings query | `/graph-embeddings-query` | `GraphEmbeddingsQuery` | query, collection, queryLimit, resultCount |
| Query formulation | `/query-formulation` | `QueryFormulation` | querySpec, table, columnCount, filterCount, orderBy, limit |
| Query spec join | `/query-spec-join` | `QuerySpecJoin` | leftSpec, rightSpec, joinedSpec, leftTable, leftColumn, rightTable, rightColumn |
| Query spec summarise | `/query-spec-summarise` | `QuerySpecSummarise` | inputSpec, outputSpec, goal, aggregationCount, groupBy |
| Chunking | `/chunking` | `Chunking` | chunkCount, chunkSize, chunkOverlap |
| Document decode | `/document-decode` | `DocumentDecode` | documentId, mode, sectionCount |
| MCP tool | `/mcp-tool` | `McpTool` | toolName |
| Prompt template | `/prompt` | `Prompt` | promptId, variableKeys |
| Rerank | `/rerank` | `Rerank` | inputCount, resultCount, topK |
| Tabular redact | `/tabular-redact` | `TabularRedact` | redactMethod, redactColumnCount, rowCount |
| Cloze | `/cloze` | `Cloze` | clozeModel, label, confidence |
| Decision scoring | `/decision-scoring` | `DecisionScoring` | questionCount, llmModel |
| Field extraction | `/field-extraction` | `FieldExtraction` | fieldCount, llmModel |
| Remote action (proxy) | `/remote-action` | `RemoteAction` | capability, isRemote |

GraphRAG and Document RAG queries delegate to their respective
retrieval services, which emit their own multi-node explain traces
(Question → Grounding → Exploration → Focus → Synthesis).  These
traces are returned to the action handler and forwarded on the
`explain` port with `parent_uri` linkage.

### Example: LLM synthesis detail

```json
{
  "@id": "urn:tg:exec:a1b2c3d4-.../llm-synthesis",
  "@type": [
    "http://www.w3.org/ns/prov#Entity",
    "https://trustgraph.ai/ns/Synthesis"
  ],
  "http://www.w3.org/2000/01/rdf-schema#label": [
    {"@value": "LLM Synthesis"}
  ],
  "http://www.w3.org/ns/prov#wasDerivedFrom": [
    {"@id": "urn:tg:exec:a1b2c3d4-..."}
  ],
  "https://trustgraph.ai/ns/durationMs": [{"@value": "2340"}],
  "https://trustgraph.ai/ns/prompt": [
    {"@value": "Summarise the following context about..."}
  ],
  "https://trustgraph.ai/ns/promptLength": [{"@value": "4523"}],
  "https://trustgraph.ai/ns/inToken": [{"@value": "1200"}],
  "https://trustgraph.ai/ns/outToken": [{"@value": "350"}],
  "https://trustgraph.ai/ns/llmModel": [
    {"@value": "claude-sonnet-4-20250514"}
  ],
  "https://trustgraph.ai/ns/inputPorts": [
    {"@value": "context, goal, system"}
  ]
}
```

### Configuration

The `explain_text_limit` flow parameter controls the maximum length
of text fields in explain detail nodes.  Set it on the action worker
service:

```json
{
  "explain_text_limit": 1000
}
```

The default is 1000 characters.  Set to a higher value for debugging,
or lower for production environments where explain detail is persisted
to the graph store.

### Writing a new handler with explain detail

Handlers follow a consistent pattern.  After processing, build a
JSON-LD node and send it on the `explain` port:

```python
import time

async def on_inputs_complete(self, invocation):
    t0 = time.monotonic()

    # ... handler logic ...

    duration_ms = int((time.monotonic() - t0) * 1000)
    cap = invocation.explain_text_limit

    base_uri = (
        invocation.parent_uri
        or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
    )

    node = {
        "@id": base_uri + "/my-handler",
        "@type": [
            "http://www.w3.org/ns/prov#Entity",
            "https://trustgraph.ai/ns/MyHandler",
        ],
        "http://www.w3.org/2000/01/rdf-schema#label": [
            {"@value": "My Handler"},
        ],
        "https://trustgraph.ai/ns/durationMs": [
            {"@value": str(duration_ms)},
        ],
        # ... handler-specific properties ...
    }

    if invocation.parent_uri:
        node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
            {"@id": invocation.parent_uri},
        ]

    await invocation.send("explain", {"graph": [node]})
```

Key points:

- **Always emit** — do not guard on `parent_uri`.  Detail is useful
  even without orchestrator linkage (e.g. direct `tg-invoke-action`).
- **Cap text** — use `invocation.explain_text_limit` for any field
  that could be large (prompts, queries, specs).
- **URI suffix** — append a unique suffix to `base_uri`.  Use
  kebab-case matching the handler's action name.
- **Conditional linkage** — only add `wasDerivedFrom` when
  `parent_uri` is present.


## Implementation Details

### Response wire format

The `OrchestratorResponse` message carries three explain-related fields:

- **`explain_events`** — an array of URIs identifying the entry-point
  nodes in the `explain` graph.  Consumers navigate the graph by looking
  up these URIs in the `explain` array, then following links from there.
  This avoids heuristics: the consumer does not need to scan the graph
  for a node of the right type — the entry points say exactly where to
  start.  A single response may carry multiple events (e.g. a plan and
  a step started in the same message), or one, or none.

- **`explain`** — an array of JSON-LD nodes forming the explain graph
  for this message.  Contains the triples built by the orchestrator
  (plan structure, step progress) or forwarded from action handlers.

- **`explain_detail`** — an array of JSON-LD nodes carrying tier 3
  action-level detail.  When a handler emits explain detail on its
  `explain` port, the orchestrator extracts the `graph` array and
  forwards it to the caller in this field, tagged with the `step_id`
  that produced it.  This separates action-level detail from
  orchestrator-level plan/progress triples.

On the Pulsar wire, field names use underscores (`explain_events`,
`explain_detail`).  The gateway translator converts to hyphenated form
(`explain-events`, `explain-detail`) for WebSocket clients.  Empty
arrays are omitted from the wire encoding to avoid payload bloat on
data-only messages.

### Entry-point URIs

Each explain message carries `explain_events` listing the URIs the
consumer should start from.  The design avoids requiring consumers to
parse an unordered JSON-LD graph by type — JSON-LD arrays have no
guaranteed order, so heuristics would be fragile.

For example, a plan message carries:

```json
{
  "explain_events": ["urn:tg:plan:81247a42-..."],
  "explain": [
    {"@id": "urn:tg:plan:81247a42-...", "@type": ["...ExecutionPlan"], ...},
    {"@id": "urn:tg:step:81247a42-...:1", "@type": ["...PlannedStep"], ...},
    {"@id": "urn:tg:step:81247a42-...:2", "@type": ["...PlannedStep"], ...}
  ]
}
```

The consumer looks up `urn:tg:plan:81247a42-...` in the graph, finds
an `ExecutionPlan`, and navigates to its `PlannedStep` nodes via
`planStep` links.  No scanning required.

A step progress message:

```json
{
  "explain_events": ["urn:tg:exec:a1b2c3d4-..."],
  "explain": [
    {"@id": "urn:tg:exec:a1b2c3d4-...", "@type": ["...StepExecution"],
     "...status": [{"@value": "running"}],
     "...processed": [{"@value": "17"}],
     "...total": [{"@value": "30"}]}
  ]
}
```

### URI scheme

Explain entities use `urn:tg:` URIs with structured paths:

- `urn:tg:run:{run_id}` — the execution run
- `urn:tg:plan:{plan_id}` — the execution plan
- `urn:tg:step:{plan_id}:{step_id}` — a planned step within a plan
- `urn:tg:exec:{uuid}` — a step execution instance (minted fresh each
  time a step starts, so reruns produce distinct URIs)
- `urn:tg:exec:{uuid}/{handler-suffix}` — action detail node, derived
  from the step execution URI by appending the handler's suffix
- `urn:tg:action:{run_id}:{step_id}` — fallback base URI for action
  detail when invoked without an orchestrator (no `parent_uri`)

### Framework-level explain port injection

The action worker service injects an `explain` output port into every
capability handler at framework level.  Handlers do not need to declare
the port themselves — the service adds it automatically via
`_handler_outputs()` when the handler's `outputs` dict does not already
contain an `explain` key.  If a handler declares its own `explain` port
(e.g. for richer tier 3 output), the handler's declaration takes
precedence.

After each input delivery in `_deliver_inputs`, the service calls
`_emit_explain()`, which sends an explicit `input-consumed` signal on
the explain port:

```json
{"signal": "input-consumed", "count": 1}
```

The orchestrator recognises this signal, increments the step's
processed counter, and emits an assembled `StepExecution(running)`
triple with the current progress fraction.

This design means:

- **Progress tracking is automatic** — all current and future handlers
  get progress signals without writing any explain code.
- **Progress signals fire per input** — including during buffering
  phases, when the caller is most in the dark about what is happening.
- **Handlers emit detail separately** — after processing, handlers
  send structured JSON-LD detail nodes on the same `explain` port.
  The orchestrator distinguishes `input-consumed` signals from detail
  nodes by checking for the `signal` key vs. a `graph` key.
- **The signal is distinct from detail** — the `input-consumed`
  signal carries no graph data.  It is not a JSON-LD node.  The
  orchestrator never forwards it as `explain_detail`.

### Remote action explainability

Remote actions are external services that communicate over Pulsar via
the `RemoteActionRequest`/`RemoteActionResponse` protocol.  Explain
detail for remote actions works in two layers.

**Layer 1 — Proxy wrapper.**  The `RemoteActionHandler` in the action
worker emits a wrapper explain node after the remote action completes.
This node records the capability name, total duration, and an
`isRemote` flag.  It uses the URI suffix `/remote-action` and the type
`RemoteAction`.  This layer is automatic — every remote action gets a
wrapper node without any changes to the remote service.

**Layer 2 — Remote detail.**  The remote service itself can emit
explain detail using `invocation.send_explain(detail)` on its
`RemoteActionInvocation`.  This sends explain events over the
`RemoteActionResponse` stream using the `explain` key in the
artifacts JSON, with artifact type `SubgraphArtifact`.  These events
pass through the proxy transparently — the `RemoteActionHandler`
forwards all response messages to the orchestrator, so remote explain
detail arrives alongside the proxy's own wrapper node.

**Provenance linkage.**  The orchestrator passes the step execution
URI as `parent_uri` on `ActionRequest`.  The `RemoteActionHandler`
forwards it to the remote service via `RemoteActionRequest.parent_uri`.
The `RemoteActionService` base class threads it to the
`RemoteActionInvocation`, making `invocation.parent_uri` and
`invocation.explain_text_limit` available to remote service
implementations.

**Writing a remote action with explain detail:**

```python
from trustgraph.base import RemoteActionService
import time, json

class MyRemoteAction(RemoteActionService):
    inputs = {"query": {"artifact-type": "TextBlobArtifact"}}
    outputs = {"results": {"artifact-type": "TabularArtifact"}}

    async def process(self, invocation, inputs):
        t0 = time.monotonic()
        query = inputs["query"][0].get("text", "")

        # ... process query ...

        duration_ms = int((time.monotonic() - t0) * 1000)
        cap = invocation.explain_text_limit

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}"
               f":{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/my-query",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/MyQuery",
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/query": [
                {"@value": query[:cap]},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send_explain({"graph": [node]})

        return {"results": {"columns": [...], "rows": [...]}}
```

The `send_explain` method bypasses the output port check — it sends
directly on the response stream without requiring `explain` to be
declared in the service's `outputs` dict.

### CLI rendering

The `tg-invoke-orchestrator` CLI renders explain events inline as the
response streams:

```
Run:  f08013d6-...
Plan: 8d532a2a-...

[plan] Plan: 3 steps
[plan]   step 1: 1 (extract-definitions)
[plan]   step 2: 2 (graph-rag-query)
[plan]   step 3: 3 (llm-synthesis)
[step] 1 (extract-definitions): started
[step] 1: 1/40
[step] 1: 2/40
  ...
[step] 1: 40/40
[step] 1: complete (12340ms)
[step] 2 (graph-rag-query): started
[step] 2: complete (2100ms)
[step] 3 (llm-synthesis): started
[step] 3: 1/2
[step] 3: 2/2
--- 3/report (ReportArtifact) ---
  ...report content streams here...
[step] 3: complete (4192ms)
```

The CLI indexes the explain graph by `@id`, looks up the entry-point
URIs from `explain_events`, and dispatches rendering by `@type`.  Plan
nodes navigate to steps via `planStep` links.  Step execution nodes
render status transitions with timing.
