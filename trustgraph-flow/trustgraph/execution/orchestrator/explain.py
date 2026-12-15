"""
Explainability triple construction for the execution orchestrator.

Builds JSON-LD triples describing plans and step execution progress.
Uses the TrustGraph explainability vocabulary and PROV-O for
provenance linkage.
"""

import uuid
from datetime import datetime, timezone


TG = "https://trustgraph.ai/ns/"
PROV = "http://www.w3.org/ns/prov#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"

TG_EXECUTION_RUN = TG + "ExecutionRun"
TG_EXECUTION_PLAN = TG + "ExecutionPlan"
TG_PLANNED_STEP = TG + "PlannedStep"
TG_STEP_EXECUTION = TG + "StepExecution"

TG_GOAL = TG + "goal"
TG_RUN_ID = TG + "runId"
TG_PLAN_STEP = TG + "planStep"
TG_STEP_ID = TG + "stepId"
TG_ACTION = TG + "action"
TG_STEP_ORDER = TG + "stepOrder"
TG_DEPENDS_ON = TG + "dependsOn"
TG_STATUS = TG + "status"
TG_PROCESSED = TG + "processed"
TG_TOTAL = TG + "total"
TG_TOTAL_FINAL = TG + "totalFinal"
TG_DURATION_MS = TG + "durationMs"
TG_ERROR = TG + "error"

PROV_STARTED_AT_TIME = PROV + "startedAtTime"
PROV_WAS_DERIVED_FROM = PROV + "wasDerivedFrom"


def _iri(value):
    return {"@id": value}


def _literal(value):
    return {"@value": str(value)}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _mint_uri(prefix):
    return f"urn:tg:{prefix}:{uuid.uuid4()}"


def build_run_triples(run_id, goal):
    run_uri = f"urn:tg:run:{run_id}"
    return run_uri, [
        {
            "@id": run_uri,
            "@type": [TG_EXECUTION_RUN],
            TG_RUN_ID: [_literal(run_id)],
            TG_GOAL: [_literal(goal)],
            PROV_STARTED_AT_TIME: [_literal(_now())],
        },
    ]


def build_plan_triples(run_uri, plan_id, steps):
    plan_uri = f"urn:tg:plan:{plan_id}"

    step_nodes = []
    step_uris = {}

    for i, step in enumerate(steps):
        sid = step["step-id"]
        step_uri = f"urn:tg:step:{plan_id}:{sid}"
        step_uris[sid] = step_uri

        node = {
            "@id": step_uri,
            "@type": [TG_PLANNED_STEP],
            TG_STEP_ID: [_literal(sid)],
            TG_ACTION: [_literal(step.get("action", step.get("capability", "")))],
            TG_STEP_ORDER: [_literal(str(i + 1))],
        }

        deps = step.get("depends-on", [])
        if deps:
            node[TG_DEPENDS_ON] = [
                _iri(f"urn:tg:step:{plan_id}:{d}") for d in deps
            ]

        step_nodes.append(node)

    plan_node = {
        "@id": plan_uri,
        "@type": [TG_EXECUTION_PLAN],
        PROV_WAS_DERIVED_FROM: [_iri(run_uri)],
        PROV_STARTED_AT_TIME: [_literal(_now())],
        TG_PLAN_STEP: [_iri(uri) for uri in step_uris.values()],
    }

    return plan_uri, step_uris, [plan_node] + step_nodes


def build_step_started_triples(plan_uri, step_id, action):
    exec_uri = _mint_uri("exec")
    return exec_uri, [
        {
            "@id": exec_uri,
            "@type": [TG_STEP_EXECUTION],
            PROV_WAS_DERIVED_FROM: [_iri(plan_uri)],
            TG_STEP_ID: [_literal(step_id)],
            TG_ACTION: [_literal(action)],
            TG_STATUS: [_literal("started")],
            PROV_STARTED_AT_TIME: [_literal(_now())],
        },
    ]


def build_step_progress_triples(
    exec_uri, step_id, processed, total, total_final,
):
    node = {
        "@id": exec_uri,
        "@type": [TG_STEP_EXECUTION],
        TG_STEP_ID: [_literal(step_id)],
        TG_STATUS: [_literal("running")],
        TG_PROCESSED: [_literal(str(processed))],
    }
    if total is not None:
        node[TG_TOTAL] = [_literal(str(total))]
    node[TG_TOTAL_FINAL] = [_literal(str(total_final).lower())]
    return [node]


def build_step_completed_triples(exec_uri, step_id, duration_ms):
    return [
        {
            "@id": exec_uri,
            "@type": [TG_STEP_EXECUTION],
            TG_STEP_ID: [_literal(step_id)],
            TG_STATUS: [_literal("complete")],
            TG_DURATION_MS: [_literal(str(int(duration_ms)))],
        },
    ]


def build_step_failed_triples(exec_uri, step_id, error_message):
    return [
        {
            "@id": exec_uri,
            "@type": [TG_STEP_EXECUTION],
            TG_STEP_ID: [_literal(step_id)],
            TG_STATUS: [_literal("failed")],
            TG_ERROR: [_literal(error_message)],
        },
    ]
