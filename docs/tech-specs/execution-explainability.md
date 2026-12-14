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

Each action handler may emit explainability triples on its `explain`
output port.  These describe what the underlying service did to produce
its result — using the service's own abstract vocabulary, not
implementation details.

The root entity of an action's trace links back to its StepExecution
via `prov:wasDerivedFrom`.  From there, the service's own provenance
chain takes over.

Examples of what different actions might emit:

- **GraphRAG query** — the existing trace: Question → Grounding →
  Exploration → Focus → Synthesis.  Concepts extracted, edges
  retrieved, edges selected and scored, final answer synthesised.
- **Document RAG query** — Question → Grounding → Exploration →
  Synthesis.  Similar to GraphRAG but without the focus/scoring step.
- **Knowledge extraction** — which ontology subset was selected, what
  entities and relationships were extracted from the text, what the
  LLM was given.
- **LLM synthesis** — what prompt was constructed, what context was
  provided, what the model produced.
- **Chunking** — how many chunks were produced, what strategy was used
  (size, overlap).

Each service owns its own explainability vocabulary.  The execution
layer does not define what actions say about themselves — it just
provides the port and the linkage.

### Service changes

Today, services like GraphRAG write explainability triples directly to
the graph store as a side effect of processing a request.  For the
execution path, the service needs to **return** those triples to the
caller instead, so the action handler can route them through its
`explain` port.

A flag on the service request controls the behaviour:

- **Flag not set (default)** — the service writes explainability
  triples to the graph directly, as it does today.  Existing
  direct-call paths are unaffected.
- **Flag set** — the service includes explainability triples in its
  response.  It does not write them to the graph.  The action handler
  extracts them and sends them on the `explain` port.  The plan's
  wiring decides where they end up.

This gives a clean transition path.  Existing callers that invoke
services directly continue to work unchanged.  The execution layer
sets the flag and takes responsibility for routing.

### Scope of service changes

Not every service needs to support the flag immediately.  The
execution layer works without action-level explainability — tier 1
(plan) and tier 2 (progress) are useful on their own.  Services can
add the return-triples flag incrementally:

1. **First** — services that already emit rich explainability
   (GraphRAG, document RAG) since they have the most to surface.
2. **Then** — extraction and ontology services, which have
   meaningful internal decisions to explain.
3. **Later** — simpler services (chunking, LLM calls) where the
   explainability value is lower.

Actions whose services do not yet support the flag simply have no
tier 3 detail.  The explain port exists but emits nothing beyond
the progress signals.
