# Execution Policy & Verification

Working notes on the policy engine and verification service: what
exists, what's wired, what's not, and use cases we want to support.

## Current state

### Policy engine

Standalone `FlowProcessor` service on its own Pulsar queues.
Rules are SHACL-AF shapes (Turtle), loaded from config per workspace.

**Evaluator flow:**

1. Builds an RDF graph from the request: subject (plan/step/artifact),
   user context (roles, entitlements, delegations, org units),
   evaluation type
2. Runs SHACL target matching (node, class, property, or full SPARQL)
   to find applicable rules
3. Executes `sh:SPARQLRule` CONSTRUCT queries to produce verdicts

**Vocabulary (defined, not all used):**

| Concept | Values | Status |
|---|---|---|
| Verdict | Allow, Filter, RequireApproval, Deny | Only Allow/Deny acted on |
| Disclosure | Silent, Opaque, Transparent | Not acted on |
| Redaction method | strip, mask, generalise, synthetic-replace | Not acted on |
| Evaluation type | plan-preflight, step-ingress, step-egress, artifact-egress | First two wired |

**Orchestrator integration points:**

| Checkpoint | When | Subject context | Wired? |
|---|---|---|---|
| plan-preflight | After planner, before execution | `{type: "ExecutionPlan", step-count, goal}` | Yes |
| step-ingress | Before each step dispatches | `{type: "Step", capability, params}` | Yes (ALLOW/DENY/INLINE_POLICY) |
| artifact-ingress | After buffered input ports complete, when step-ingress returned INLINE_POLICY | `{type: "Step", capability} + buffered artifacts` | Yes (phase 2: ALLOW/DENY/FILTER) |
| step-egress | On first chunk per output port | `{type: "Step", capability, outputPort, outputArtifactType}` | Yes (phase 1: ALLOW/DENY) |
| artifact-egress | After step completes, when step-egress returned INLINE_POLICY | `{type: "Step", capability, outputPort} + buffered artifacts` | Yes (phase 2: ALLOW/DENY) |

**What works today:**

- DENY a whole plan based on goal text, step count, user roles
- DENY a specific step based on capability name, user roles
- Rules are per-workspace, loaded from config, ordered by `sh:order`

**What works now (v3.2):**

- All four checkpoints wired (plan-preflight, step-ingress,
  step-egress, artifact-egress) plus artifact-ingress
- Step-ingress includes literal params for metadata-only decisions
- INLINE_POLICY two-phase pattern on both input and output sides
  with port-specific buffering
- FILTER verdict with redaction directives (strip, mask) applied
  per-chunk or to buffered output
- DENY blocks delivery and fails the plan
- Disclosure model (SILENT/OPAQUE/TRANSPARENT) controls user-visible
  error messages and semantic explain triples:
  - SILENT: generic "could not be completed", no explain triples
  - OPAQUE: "denied by policy", explain triples without rule ID
  - TRANSPARENT: full rule message, full semantic explain triples
  - Applies to both DENY and FILTER at all checkpoints
- Policy actions emit semantic explain triples (PolicyAction type)
  with verdict, checkpoint, matched rule, affected fields, redaction
  method — queryable via SPARQL

**Not yet implemented (future, when concrete use cases arise):**

- **REQUIRE_APPROVAL** — verdict exists in the map but nothing
  handles it.  Would need a workflow to pause execution, notify
  an approver, and resume or cancel based on their decision.
- **`generalise` redaction method** — replace values with less
  specific versions (e.g. salary bands, partial postcodes).
  Needs type-aware generalisation strategies.
- **`synthetic-replace` redaction method** — replace values with
  realistic fake data that preserves format.  Needs a faker/
  generator per data type.

### Verification service

Standalone `FlowProcessor` on its own Pulsar queues.  Deterministic
structural validators per artifact type ("tier 1").  No config, no
rules — hardcoded checks.

**What it validates:**

- TabularArtifact: columns list present, rows list present, row keys
  match declared columns
- TextBlobArtifact: text field present and is a string
- SubgraphArtifact: graph field present and is a list
- ReportArtifact: narrative field present
- QuerySpecArtifact: version and type fields present
- ExternalReferenceArtifact: uri field present
- CompositeArtifact: parts list present

**Integration:** Client spec registered in orchestrator but never
called.  The `VerificationRequest` has a `shape` field (empty today)
suggesting custom validation shapes were envisioned.

## Use cases

### What we want to be able to do

The following are concrete scenarios we want policy and/or
verification to support.  Each needs clear answers about where the
checkpoint fires, what context it sees, and what action it takes.

#### UC-1: Block access to a table by schema name

A user asks a question that the planner decomposes into a
duckdb-query step targeting the `hr_payroll` schema.  Policy should
deny that step for users without the `payroll-reader` role.

**Gap:** step-ingress subject doesn't include step params (schema
name comes from the step's input artifacts, not the capability).
Either enrich the ingress subject with params, or add artifact-level
policy that inspects the QuerySpecArtifact before it reaches the
action worker.

#### UC-2: Block sensitive column access

A query targets `employees.salary` or `employees.ssn`.  Policy
should deny or redact based on schema+column combination.

**Gap:** Same as UC-1 for blocking.  For redaction: the
RedactionDirective schema exists and can name fields, but nothing
applies it.  Needs artifact-egress + redaction application code.

#### UC-3: Sanitise output (remove sensitive columns)

The query runs, but the result has columns the user shouldn't see.
Policy returns FILTER verdict with redaction directives to strip
named columns from the TabularArtifact before forwarding.

**Gap:** Orchestrator ignores FILTER verdict and redaction
directives.  Needs: (a) orchestrator handles FILTER, (b) redaction
application code that mutates TabularArtifact/SubgraphArtifact
based on directives.

#### UC-4: Filter rows and columns

Similar to UC-3 but also removes rows matching criteria (e.g. rows
where `department = "Executive"`).  Row-level filtering needs
richer directives than field+method.

**Gap:** RedactionDirective only has field + method.  Row filtering
would need a predicate/condition field, or a separate mechanism.

#### UC-5: Silent denial (don't tell the user why)

A query is blocked but the user shouldn't know the data exists.
Response should look like "no results" rather than "access denied."

**Gap:** Disclosure model (Silent/Opaque/Transparent) exists in
the response schema.  Orchestrator always sends the policy message
in the error.  Needs: orchestrator respects disclosure — SILENT
returns a generic error or empty result, OPAQUE says "denied" with
no reason, TRANSPARENT gives full detail.

#### UC-6: Transparent filtering

Columns are redacted but the user is told which columns were
removed and why.  "3 columns redacted per data access policy."

**Gap:** Needs FILTER + TRANSPARENT + redaction applied.  The
explain/provenance system could carry the redaction notice as an
explain node.

#### UC-7: Block a step mid-flight

Step-ingress DENY already works.  The step raises RuntimeError,
which the orchestrator catches and reports as an error.

**Status: works today.**

#### UC-8: Block a whole plan

Plan-preflight DENY already works.  The orchestrator sends an error
response and returns without executing.

**Status: works today.**

#### UC-9: Cost/resource governance — cap plan complexity

A plan has 12 LLM synthesis steps.  Policy should cap plan
complexity per user tier — by step count, estimated token usage, or
estimated cost.  Plan-preflight sees step-count today but has no
cost dimension.

**Gap:** Subject would need estimated cost or token budget.  The
planner could annotate steps with cost estimates, or the policy
engine could look up per-capability cost weights.

#### UC-10: Output size limits

A step returns 100k rows.  Policy at egress should enforce maximum
result sizes before the data floods downstream steps or the user's
session.

**Gap:** Needs step-egress wired.  The subject would need to include
result row count or payload size.  Could also be a verification
check (structural, not access-control).

#### UC-11: Composite plan safety

Individual steps are benign, but the combination reveals sensitive
info — query employees + query salaries + join on employee_id.
Per-step policy wouldn't catch this; plan-preflight would need to
see the full DAG structure including which schemas/tables are
referenced across steps.

**Gap:** Plan-preflight subject only carries step-count and goal
text.  Would need the full step list with capabilities and params
so the SPARQL rule can reason about step combinations.

#### UC-12: Cross-collection boundaries

User's workspace permits collections "public-data" and "sales-data"
but a step targets "hr-data".  Policy should deny at step-ingress.

**Gap:** Step-ingress subject doesn't include step params.  Same
root cause as UC-1 — enrich the ingress subject with collection
name from the step's input artifacts.

#### UC-13: Audit without blocking

Log that someone accessed certain data, but don't deny the request.
An ALLOW-with-audit-flag: the execution continues, but a record is
emitted for compliance.

**Gap:** PolicyEngineResponse has no audit/notification side-channel.
Could use a new verdict (ALLOW_AUDIT), or a separate field.  The
explain/provenance system could carry audit events as provenance
nodes — a natural fit.

#### UC-14: Approval workflows

A query runs but results are held pending manager approval before
delivery.  The RequireApproval verdict exists in the vocabulary.

**Gap:** Needs an entirely new interaction pattern — async hold,
notification to approver, resume on approval, timeout on no
response.  The orchestrator would need to pause mid-execution and
persist state.

#### UC-15: Output PII detection

An LLM synthesis step produces text containing a phone number or
SSN.  Structural verification (tier 1) won't catch this — it needs
content-level PII detection.

**Gap:** This is tier 2 verification.  The `tier` field on
VerificationResponse was designed for this.  Would need either a
regex/NER-based detector or an LLM judge call, plus the
verification service wired into the orchestrator at step-egress.

#### UC-16: Time/context-based access

Data is only accessible during business hours, or access expires
after a date.  Policy rules should be able to express temporal
constraints.

**Gap:** The SHACL evaluator could handle this if the evaluation
context graph included a timestamp.  The rule would be a SPARQL
condition comparing the current time against allowed windows.
`build_eval_graph` doesn't add a timestamp today.

#### UC-17: Context-bound data scoping

An analyst is "working on" client account #456.  All queries
should be scoped to #456's data, and all outputs (analysis,
memories, notes) should be tagged with #456 so they land in the
right file.  Switching to another account is a deliberate context
change.  This isn't a universal rule — it's a business rule for
certain roles/workflows (e.g. "one file open on the desk at a
time" to prevent cross-contamination).

User context declares the working account.  This flows through
the pipeline in three ways:

- **Input scoping** — queries filtered to #456's data
- **Output tagging** — results tagged with #456 for storage
- **Policy enforcement** — optionally, deny if output collection
  doesn't match working context

**Gap:** User context is currently only consumed by the policy
engine.  For this use case it also needs to be consumed by the
data layer (query scoping) and the output layer (tagging).
User context needs to be a first-class input to the whole
pipeline, not just to policy.

This also creates a feedback loop: the working context determines
what data is retrieved, which determines what analysis is
produced, which gets stored back under that context.  The context
binding is end-to-end.

## Rough roadmap

Ordered by value and dependency:

1. **Enrich step-ingress subject** — include step params so policy
   can see schema names, collection names, etc.  Unblocks UC-1,
   UC-12.
2. **Enrich plan-preflight subject** — include full step list with
   capabilities and params.  Unblocks UC-9, UC-11.
3. **Wire step-egress** — policy checkpoint after step output,
   before forwarding.  Unblocks UC-2 through UC-6, UC-10.
4. **Handle FILTER verdict** — orchestrator applies redaction
   directives to artifacts.  Start with column stripping on
   TabularArtifact.  Unblocks UC-3, UC-4, UC-6.
5. **Respect disclosure model** — orchestrator varies error/result
   presentation based on Silent/Opaque/Transparent.  Unblocks UC-5,
   UC-6.
6. **Wire verification** — call after step output, before
   forwarding.  Catches malformed artifacts before they propagate.
   Foundation for UC-10, UC-15.
7. **Audit side-channel** — ALLOW with audit flag, emitted as
   provenance nodes via explain.  Unblocks UC-13.
8. **Add timestamp to eval context** — `build_eval_graph` includes
   current time.  Unblocks UC-16.
9. **Richer redaction** — row-level filtering, SubgraphArtifact
   triple filtering, synthetic replacement.  Extends UC-4.
10. **Tier 2 verification** — content-level checks (PII detection).
    Unblocks UC-15.
11. **RequireApproval verdict** — step pauses, waits for human
    approval before proceeding.  Needs async hold, notification,
    resume.  Unblocks UC-14.

## Design notes

### Input vs output policy

Policy needs both input and output checkpoints — they serve
different use cases and compose.

**Input policy** (step-ingress, enriched):  Sees capability, step
params, input artifacts before execution.  Good for access control
decisions based on what's being *requested* — schema name,
collection, capability.  Unblocks UC-1, UC-12.  But can't always
know exactly what comes back (e.g. natural language query hasn't
been formulated into SQL yet).

**Output policy** (step-egress, new):  Sees what actually came back
— columns, row counts, content.  Required for redaction (UC-3,
UC-4), silent denial on results (UC-5), transparent filtering
(UC-6), output size limits (UC-10).

They compose: input policy allows a query to run, output policy
redacts the results before they flow downstream.

**QuerySpec checkpoint:**  When query formulation is a separate
orchestrated step, the QuerySpec artifact flows between steps.
Input policy on the DB accessor step could inspect it (actual SQL/
SPARQL, table and column names).  But if formulation and execution
happen inside a single remote action service, there's no
inter-step artifact — policy would need to be internal to the
service, or the action split into formulate + execute steps.

Current code: orchestrator has `literal_params[step_id]` assembled
before ingress (line 615 of `orchestrator/service.py`), so
enriching the subject with input artifacts is straightforward.

### Plan-level policy needs the full plan

Plan-preflight currently sends step-count and goal text.  That's
enough for simple caps but not for cross-step reasoning.

The policy engine needs to see the full plan: every step's
capability, params, target schemas/collections, and the DAG
structure (which step feeds which).  This enables:

- **Chinese wall / information barriers** — deny any plan that
  combines access to two data domains that must stay separated
  (e.g. wealth customer accounts + investment intelligence,
  advisory + proprietary trading)
- **Composite sensitivity** — individual steps are benign but the
  combination reveals sensitive info (UC-11: employees + salaries
  + join on employee_id)
- **Cost governance** — sum estimated cost/tokens across all steps,
  not just count them (UC-9)

The evaluation graph would represent each step as an RDF node
with capability, params, and edges for data flow.  SPARQL rules
can then pattern-match across the step graph — e.g. "DENY WHERE
plan contains step accessing schema A AND step accessing schema B
AND user lacks chinese-wall-override role."

This is a richer subject than the other checkpoints — it's a
graph, not a flat record.  But the SHACL-AF evaluator already
does full SPARQL, so the machinery is there.

### Output policy: streaming and artifact types

Two open questions for step-egress policy.

**Artifact type mapping:**  Step outputs are typed artifacts
(TabularArtifact, SubgraphArtifact, TextBlobArtifact, etc.).
The policy engine works on RDF evaluation graphs.  Need a way to
represent each artifact type as a subject in the evaluation
graph — e.g. TabularArtifact exposes column names, row count;
SubgraphArtifact exposes predicates/classes present;
TextBlobArtifact exposes length, maybe content hashes.  Each
artifact type needs a mapping to RDF subject properties that
policy rules can match on.

**Streaming tension:**  Steps stream output in batches.  Two
approaches for output policy:

- **Buffer then evaluate** — collect all output, run policy once,
  then forward or redact.  Simple, correct, but breaks streaming.
  Acceptable for small results; bad for large result sets or
  user-facing synthesis (latency).
- **Streaming evaluation** — evaluate policy per-chunk as it
  arrives.  Works for policies that only need metadata (column
  names, artifact type) or per-row checks.  Can't handle policies
  that need the full result (e.g. total row count, cross-row
  dedup, aggregate checks).

Probably need both: metadata-only policies apply per-chunk
(streaming), aggregate policies trigger buffering.  The policy
verdict could declare which mode it needs, or the orchestrator
could infer from the policy type.  Default to streaming where
possible — "streaming is an ethos."

### Redaction is a family of operations

FILTER verdict + redaction directives covers several distinct
modes, with different requirements:

**Structural (metadata-driven, streamable):**
- **Column strip** — remove named columns from TabularArtifact.
  Only needs column names, can apply per-chunk.
- **Column mask** — replace values in named columns with `***`.
  Same — needs column names, per-chunk.
- **Triple filtering** — remove triples matching a predicate/class
  from SubgraphArtifact.  Per-chunk on predicate match.

**Content-dependent (needs cell/value inspection):**
- **Pattern masking** — detect and mask SSNs, phone numbers, email
  addresses in cell values.  Regex/NER per value, streamable but
  more expensive.
- **PII detection** — LLM or NER-based, may need surrounding
  context.  Harder to stream, may need buffering.
- **Synthetic replacement** — replace sensitive values with
  realistic fakes (e.g. real name → generated name).  Needs
  consistency within a result set (same input → same fake), so
  requires at least a session-level mapping table.

**Aggregate (needs full result):**
- **Row filtering** — remove rows matching a predicate (e.g.
  `department = "Executive"`).  Per-row streamable if predicate
  is simple, but may need cross-row context.
- **Result capping** — truncate after N rows.  Streamable with a
  counter, but the policy needs to decide whether to silently
  truncate or error.

The RedactionDirective schema currently has field + method.
Content-dependent and aggregate modes will need richer directives
— patterns, predicates, replacement strategies.  Start with
structural (column strip/mask) since the TabularRedactHandler
already implements those two operations.

### Audit is a separate channel, not explain

Policy audit events (access attempts, silent denials, policy
triggers) are security signals for the cybersec team, not
user-facing explainability.  They must NOT go through the explain
channel because:

- **Silent denial contradiction** — UC-5 says don't tell the user
  the data exists.  An explain node saying "query denied by
  payroll access policy" defeats that.
- **Security posture leakage** — audit events reveal what policies
  exist, what they protect, and what triggered them.  That's
  useful to an attacker probing for boundaries.
- **Different audience** — explain is for the end user to
  understand how their answer was produced.  Audit is for
  compliance/security teams reviewing access patterns.

Needs a separate audit channel — a distinct topic/queue that
security tooling consumes.  Policy verdicts that carry an audit
flag emit to this channel with: timestamp, user context, plan/step
context, verdict, rule that fired, what was accessed or attempted.
The end user sees nothing.

This also means ALLOW_AUDIT (UC-13) is two things: allow the
request to proceed, AND emit an audit event.  The audit emission
is a side-effect of the verdict, not a modification to the
response.

### RequireApproval and plan checkpoint/restart

RequireApproval breaks the synchronous execution model — the
orchestrator currently runs a plan start-to-finish with no
pause points.

**Simplest version:** scope to plan-preflight only.  Hold the
whole plan pending approval before anything executes.  No state
persistence needed — just don't start.  Notify approver, wait
for response, timeout → deny.

**Stretch version:** checkpoint/restart for plans.  Serialise
a partly-completed plan: which steps finished, their output
artifacts, which steps are pending, and the approval gate.
When approval arrives, deserialise and resume from the
checkpoint.

This is useful beyond approvals:
- **Transient failure recovery** — step fails, retry from
  checkpoint rather than re-running the whole plan
- **Rate limiting** — pause when token/cost budget is
  exhausted, resume when budget refreshes
- **Long-running plans** — plans that span sessions or hit
  external async dependencies

Needs: a serialisation format for plan execution state, a
persistence layer (could be Pulsar topic or external store),
a resume path in the orchestrator, and a notification channel
for approvers (separate from both explain and audit — this is
a workflow signal, not a security event or user-facing detail).

Big lift, but the value extends well past the approval use case.

### User context is pipeline-wide, not just policy

User context currently feeds into policy evaluation only.  But
UC-17 shows it needs to be a first-class input across the whole
pipeline:

- **Policy** — roles, entitlements → access control decisions
- **Data layer** — working context (client account, project) →
  query scoping, collection filtering
- **Output layer** — working context → tagging outputs so they
  land in the right place
- **Business rules** — context-dependent workflow constraints
  (e.g. single-account working, mandatory tagging)

This isn't the same as workspace isolation (which is a hard
security boundary).  It's softer: the user might have permission
to access multiple accounts but their current working context
narrows what's in scope.  Policy can enforce the binding
("deny if output doesn't match working context") but the scoping
itself happens in the data and output layers.

## Implementation design

Working through each roadmap item one at a time.

### Plan preflight policy (roadmap items 1, 2)

**Flow today:**
1. Orchestrator receives planner output (`planner_resp.steps`)
2. Calls `policy.evaluate()` with a minimal subject
3. If DENY, returns error; otherwise unpacks steps and executes

**What's available at preflight time:**
- `planner_resp.steps` — each step has: `step_id`, `capability`,
  `action`, `depends_on`, `params`, `output_transforms`,
  `input_transforms`
- `request.goal` — the user's original query text
- `request.user_context` — who's asking

**What's NOT available at preflight time:**
- Ref-source values (`ref:step-2:data`) — outputs of earlier
  steps, don't exist yet
- `input:` bindings — resolved later in `_execute_plan`

**Note:** Literal dict params from the planner (e.g.
`{"goal": {"text": "write a report about..."}}`) ARE available
— they're in `s.params` as-is, no resolution needed.  Only
`ref:` and `input:` params need later resolution.

So preflight sees the plan structure (capabilities, DAG edges,
raw param declarations) but not concrete input values.  That's
fine for:
- Chinese wall checks (capability + schema combinations)
- Step count / complexity caps
- DAG structure analysis (what feeds what)

It's NOT enough for:
- Blocking based on actual query text (that's a binding)
- Blocking based on specific column names in a QuerySpec
  (that's a step output, doesn't exist yet)

Those need step-ingress (enriched) or step-egress policy.

**Proposed subject:**
```python
subject={
    "type": "ExecutionPlan",
    "step-count": len(planner_resp.steps),
    "goal": request.goal,
    "steps": [
        {
            "step-id": s.step_id,
            "capability": s.capability,
            "action": s.action,
            "depends-on": s.depends_on,
            "params": s.params,  # raw, unresolved
        }
        for s in planner_resp.steps
    ],
}
```

**Policy engine side:** `build_eval_graph` needs to represent
steps as RDF sub-nodes of the plan.  [TBD: RDF mapping — step
nodes, capability properties, dependency edges.  The machinery
is there (rdflib, BNodes), just needs the schema defined.]

**Outcomes:** Same as today — verdict (ALLOW/DENY/FILTER),
disclosure model, message.  No new outcome types needed for
plan preflight.

### Step input policy (roadmap item 1)

**Problem:** Step-ingress currently only sees capability name.
We want policy to see step inputs (schema names, query specs,
etc.) but don't want to buffer all inputs on every step just
in case a rule needs them.

**Two-phase approach:**

**Phase 1 — metadata evaluation (always runs, no buffering):**
Orchestrator sends step metadata to policy engine:
- Capability name
- Literal params (from planner, available immediately)
- Step ID, evaluation type

Policy engine responds with one of:
- **Verdict** (ALLOW/DENY/FILTER) — done, no buffering needed.
  This is the fast path for most steps.
- **INLINE_POLICY** + list of port names — policy runs inline
  with the data flow on those ports.  The policy needs to
  observe the actual input data before deciding.

**Phase 2 — input evaluation (conditional, only when needed):**
Orchestrator buffers only the requested ports as they arrive
from upstream steps.  Once complete, sends the input artifacts
to the policy engine.  Policy engine returns a verdict.

Non-requested ports stream through normally, unbuffered.

**Fast path cost:** One policy call with metadata only, same as
today but enriched.  No buffering, no streaming disruption.

**Slow path cost:** Two policy calls + buffering on specific
ports.  Only triggered when input-dependent rules exist for
this step's capability.

**Policy engine side:** Needs to determine which rules require
inputs without executing them.  Options:
- Rules annotate their input requirements (custom SHACL property
  on the shape, e.g. `tg-exec-pol:requiresInputPorts`)
- Or: separate evaluation types for metadata-only vs with-inputs

[TBD: exact SHACL annotation scheme.  The semantic requirement
is that the policy engine can answer "do any rules for this
capability need input data, and if so which ports?" cheaply,
from rule metadata alone.]

**Example — UC-1 (block by schema name):**
- Phase 1: capability=`duckdb-query`, literal params include
  `schema: "hr_payroll"` → policy DENY.  No phase 2 needed.

**Example — UC-2 (block sensitive columns via QuerySpec):**
- Phase 1: capability=`duckdb-query`, no schema in literal
  params (it's in a QuerySpec from upstream) → policy responds
  INLINE_POLICY on port `query`.
- Orchestrator buffers the QuerySpec arriving on `query` port.
- Phase 2: policy inspects QuerySpec, sees `employees.ssn` →
  DENY (or FILTER with redaction directives).

### Step output policy (roadmap item 3)

**Problem:** After a step produces output, policy may need to
block, redact, or inspect the results before they flow
downstream.  But we don't want to buffer all output on every
step.

**Same two-phase pattern as input policy:**

**Phase 1 — metadata evaluation (always runs):**
Orchestrator sends output metadata to policy engine:
- Capability that produced the output
- Artifact type (TabularArtifact, SubgraphArtifact, etc.)
- Output port name
- Step ID, evaluation type (`step-egress`)

Policy engine responds with one of:
- **ALLOW** — forward output immediately, stream normally
- **DENY** — block output (respecting disclosure model)
- **FILTER** + redaction directives — apply structural redaction
  per-chunk, no buffering needed (e.g. strip named columns).
  Orchestrator applies directives as chunks stream through.
- **INLINE_POLICY** + port list — policy needs to observe the
  actual output data.  Orchestrator buffers output on those
  ports, sends to policy engine for phase 2.

**Phase 2 — content evaluation (conditional):**
Policy engine inspects buffered output artifacts and returns:
- **ALLOW** — forward the buffered output
- **DENY** — block (with disclosure)
- **FILTER** + redaction directives — apply redaction to the
  buffered output, then forward

**Where it sits:** After `resp.artifacts` is parsed in the
orchestrator receive loop, before forwarding to dependent
steps or the user.

**What each policy tier needs:**

| Policy type | Needs | Buffering | Streamable |
|---|---|---|---|
| Block by capability/type | Metadata only | None | Yes |
| Strip named columns | Column names (first chunk) | None | Yes |
| Mask column values | Column names | None | Yes |
| Row filtering by value | Cell values | Per-chunk | Yes |
| PII detection (regex) | Cell/text values | Per-chunk | Yes |
| Output size cap | Total row count | Full buffer | No |
| PII detection (LLM) | Full text | Full buffer | No |

**Streaming-compatible redaction (FILTER, no INLINE_POLICY):**
Structural redaction (strip/mask columns) can be applied as a
stream transform — the orchestrator applies directives to each
chunk as it arrives.  No buffering, no phase 2.  This covers
UC-3, UC-6.

**Buffered redaction (INLINE_POLICY):**
Content-dependent and aggregate policies need to observe output
data.  Orchestrator buffers the specified ports, sends to policy
engine.  Covers UC-4 (row filtering), UC-10 (size limits),
UC-15 (PII detection).

**Example — UC-3 (strip sensitive columns):**
- Phase 1: capability=`duckdb-query`, artifact=TabularArtifact
  → FILTER with directive `{field: "ssn", method: "strip"}`.
- Orchestrator strips `ssn` from each chunk as it streams.
  No phase 2.

**Example — UC-10 (output size limit):**
- Phase 1: capability=`duckdb-query`, artifact=TabularArtifact
  → INLINE_POLICY on output port `data`.
- Orchestrator buffers output chunks.
- Phase 2: policy sees 100k rows → DENY or FILTER with
  truncation directive.

**Example — UC-5 (silent denial):**
- Phase 1: capability=`duckdb-query` targeting blocked schema
  → DENY with disclosure=SILENT.
- Orchestrator returns empty result, user sees "no results."
  No phase 2.

### Separation of concerns: policy decides, orchestrator applies

**Policy engine** is the brain — it evaluates rules and returns
verdicts and directives.  It never modifies data.  Even with
INLINE_POLICY, it receives data for *inspection* and returns a
*decision*, not transformed data.

**Orchestrator** is the hands — it applies redaction directives
to artifacts as they flow through.  No round-tripping data
through the policy engine for transformation.

**Input policy** is gate-only:
- ALLOW — run the step
- DENY — don't run the step
- INLINE_POLICY — "send me the data, I'll return a verdict"
  (still gate-only: ALLOW or DENY after inspection)

FILTER doesn't apply to inputs — modifying a step's inputs
before it runs would change the step's behaviour unpredictably.

**Output policy** adds transformation:
- ALLOW — forward as-is
- DENY — block output
- FILTER + directives — orchestrator transforms the output
  per the directives, then forwards
- INLINE_POLICY — "send me the data, I'll return a verdict"
  (which may be ALLOW, DENY, or FILTER + directives)

**Redaction application in the orchestrator:**
The orchestrator needs code to apply directives to artifacts.
`TabularRedactHandler` already implements strip and mask for
TabularArtifact — extract as a shared utility that both the
handler and the orchestrator can use.

[TBD: redaction utilities for other artifact types —
SubgraphArtifact (triple filtering), TextBlobArtifact
(pattern masking)]

### Disclosure model

Three modes, set per rule in the policy response.  Controls
what the user sees when policy acts.

**SILENT** — user sees no indication that policy acted.
- DENY: return empty result or generic "no results found."
  No error, no mention of policy.
- FILTER: redacted columns/rows simply absent from output.
  No notification that anything was removed.
- Use case: UC-5 (data the user shouldn't know exists).

**OPAQUE** — user knows policy acted, but not why.
- DENY: "Request denied by policy."  No rule name, no
  detail about what was blocked or why.
- FILTER: "Some results were filtered by policy."  No
  detail about which columns/rows or what rule.
- Use case: standard access control where the user knows
  boundaries exist but doesn't see the rules.

**TRANSPARENT** — user sees full detail of what happened.
- DENY: "Step denied by payroll access policy: user lacks
  payroll-reader role."
- FILTER: structured redaction report describing what was
  changed and why.
- Use case: UC-6 (transparent filtering), compliance
  contexts where the user needs to know what was redacted.

**Default:** TRANSPARENT (matches current behaviour — the
orchestrator sends the full policy message today).

**Redaction report (TRANSPARENT + FILTER):**

When disclosure is TRANSPARENT and the verdict is FILTER,
the user gets a structured report of what was done.  This
travels via the explain channel as a provenance node:

```python
{
    "actions": [
        {
            "field": "ssn",
            "method": "strip",
            "reason": "PII column blocked by data access policy",
        },
        {
            "field": "salary",
            "method": "mask",
            "reason": "Sensitive column masked per HR policy",
        },
    ],
    "rule_id": "hr-data-redaction",
    "summary": "2 columns redacted per data access policy",
}
```

For SILENT: no report emitted.  For OPAQUE: summary only,
no field names or reasons.

[TBD: exact schema for the redaction report.  Needs to cover
column strip/mask, row filtering, truncation.  Should align
with RedactionDirective schema.]

**Where applied:**
- Plan preflight: DENY only (no FILTER on plans).
  Disclosure varies the error message.
- Step-ingress: DENY only (gate, no transformation).
  Disclosure varies the error message.
- Step-egress: DENY or FILTER.  Disclosure controls both
  the error/result presentation and whether a redaction
  report is emitted on the explain channel.

### Audit channel

Separate pubsub topic for security/compliance events.
Not consumed by TrustGraph services — consumed by external
SIEM, compliance dashboards, alerting.

**Topic:** [TBD: persistent vs non-persistent — persistent
if audit logs must survive broker restarts for compliance.]

**Emitted when:**
- Any DENY verdict (all disclosure modes — SILENT still
  audits even though the user sees nothing)
- Any ALLOW_AUDIT verdict
- Any FILTER verdict
- [TBD: configurable per rule?]

**Event payload:**
```python
{
    "timestamp": "...",
    "workspace": "...",
    "user_context": { ... },
    "evaluation_type": "step-ingress | step-egress | ...",
    "run_id": "...",
    "step_id": "...",
    "capability": "...",
    "verdict": "DENY | FILTER | ALLOW_AUDIT",
    "disclosure": "SILENT | OPAQUE | TRANSPARENT",
    "rule_id": "...",
    "message": "...",
    "subject": { ... },
}
```

The orchestrator emits to this topic as a side-effect of
policy evaluation.  One message per policy verdict that
triggers audit.  Fire and forget — the orchestrator doesn't
wait for acknowledgement.

### Verification (roadmap item 6)

**Current state:** Verification service exists as a standalone
FlowProcessor with Pulsar queues.  It runs deterministic structural
validators per artifact type (tier 1).  The client spec is registered
in the orchestrator (`optional=True`) but never called — the service
has no caller.

**Relationship to output policy:** Verification and output policy
are separate concerns that fire at the same point (after step output,
before forwarding):

- **Verification** = is the data well-formed?  Correctness gate.
- **Output policy** = is the data allowed?  Access control / redaction.

Verification fires first — no point policy-checking broken data.

**Validation policy:** Configurable per capability or artifact type,
with three depth tiers:

| Tier | What it checks | Data needed | Buffering |
|---|---|---|---|
| Type check | Artifact claims correct type | Metadata only (port declaration) | None |
| Structure check | Schema valid, columns declared, first rows match schema | First 1-2 chunks | Small head window |
| Full data check | Every row validates, PII scan, content checks | All chunks | Full buffer |

**Structure check and streaming:** The structure tier is naturally
streaming-compatible.  Buffer a small window at the head of the
output, validate, then:
- **Pass** — release buffered chunks and stream the rest through.
- **Fail** — abort early without consuming the full output.

This catches malformed output with minimal latency impact.

**Validator autonomy:** The validator decides pass/fail.  The
orchestrator trusts the decision — no second-guessing, no
"allow it anyway."  Validation is binary: the data is well-formed
or it isn't.  No redaction, no filtering, no disclosure model.

**What the orchestrator knows at plan time:** Action services
declare output ports with artifact types in their capability
registration.  The planner resolves output types via
`_get_output_type`.  So the orchestrator knows before execution
which steps produce which artifact types on which ports — enough
to pre-determine which validation tier applies.

**Implementation status:** Deferred.  The design direction is
clear but output policy is higher priority.  When we wire it:
1. Orchestrator calls verification client after step output
2. Validation policy (per capability/artifact type) determines
   the tier
3. Tier determines how much data the validator sees
4. Pass → continue to output policy.  Fail → abort step.

## Implementation blocks

Service-first approach: build and test each service change via CLI
before integrating into the orchestrator.

### Block 1: Enrich `build_eval_graph` for nested subjects

`build_eval_graph` currently flattens unknown keys into simple RDF
literals.  It can't represent a plan with nested step objects as
RDF sub-nodes.

- Extend `build_eval_graph` to handle nested dicts/lists as BNodes
  with properties (the rdflib machinery is already there)
- Add timestamp to evaluation context (`build_eval_graph` doesn't
  include one today; unblocks UC-16)
- Test via CLI: send a plan-preflight with a full step list,
  verify the evaluation graph is constructed correctly and SPARQL
  rules can match across steps

**Unblocks:** richer plan-preflight (item 2), timestamp (item 8).

### Block 2: Example SHACL rules for richer subjects

Write rules that exercise the nested subject structure from
Block 1.  Load via config, test via CLI.

Example rules:
- **Chinese wall** — deny plan combining capability A + capability
  B (e.g. wealth accounts + investment intelligence)
- **Step-count cap** — deny plans exceeding N steps per user tier
- **Schema blocking** — deny step with literal param
  `schema: "hr_payroll"` for users without `payroll-reader` role

Proves the policy engine handles richer subjects end-to-end
before touching the orchestrator.

**Unblocks:** UC-1, UC-9, UC-11, UC-12 (at the policy engine
level — orchestrator integration is Block 3).

### Block 3: Orchestrator integration — plan preflight + step ingress

Wire the richer subjects into the orchestrator:

- **Plan preflight:** send the full step list in the subject
  (the proposed subject dict is defined in the plan preflight
  design section above)
- **Step ingress:** include `literal_params[step_id]` in the
  step subject (code location: line 615-623 in
  `orchestrator/service.py`, params already assembled)

Small orchestrator changes — the policy engine already handles
the richer subjects after Blocks 1-2.

**Unblocks:** UC-1, UC-9, UC-11, UC-12 end-to-end.

### Block 4: Step-egress policy in the policy engine

New evaluation type, built and tested in the policy engine
before orchestrator integration.

- Add `step-egress` evaluation type to the evaluator
- Define artifact metadata subjects: capability that produced
  the output, artifact type (TabularArtifact etc.), output port
  name, structural metadata (column names for tabular, predicates
  for subgraph)
- Write SHACL rules: deny output from certain capabilities, flag
  certain column names
- Test via CLI

**Unblocks:** UC-2, UC-3, UC-5, UC-10 (at the policy engine
level).

### Block 5: Orchestrator integration — step egress

Wire step-egress into the orchestrator receive loop after step
output, before forwarding to dependent steps or the user.

- Start with metadata-only evaluation (phase 1 of the two-phase
  model) — no INLINE_POLICY, no buffering yet
- Handle ALLOW and DENY verdicts only — no FILTER/redaction
  in this block
- Respect disclosure model on DENY (SILENT returns empty result,
  OPAQUE returns generic denial, TRANSPARENT returns full detail)

Already useful for blocking sensitive output without redaction.
FILTER, INLINE_POLICY, and redaction application are subsequent
blocks.

**Unblocks:** UC-2 (block), UC-5 (silent denial), UC-7/UC-8
(already work but now with disclosure).

### Later blocks (not yet sequenced)

- **FILTER verdict + redaction application** — orchestrator
  applies redaction directives to streaming output.  Start with
  column strip/mask on TabularArtifact (items 4, 9)
- **INLINE_POLICY (phase 2)** — buffered input/output evaluation
  for content-dependent policy rules
- **Audit channel** — separate pubsub topic for security events
  (item 7)
- **Verification wiring** — design captured above, deferred
  behind output policy (item 6)
- **Richer redaction, tier 2 verification, approval workflows**
  — items 9-11, need further design
- **Context scoping (UC-17)** — user context as pipeline-wide
  input, not just policy
