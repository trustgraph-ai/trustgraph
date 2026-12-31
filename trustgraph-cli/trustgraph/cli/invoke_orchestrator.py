"""
Invoke the execution orchestrator with a goal and display the
resulting artifacts.
"""

import argparse
import json
import os
import sys
from trustgraph.api import Api

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")


def main():

    parser = argparse.ArgumentParser(
        prog='tg-invoke-orchestrator',
        description=__doc__,
    )

    parser.add_argument(
        '-u', '--url',
        default=default_url,
        help=f'API URL (default: {default_url})',
    )

    parser.add_argument(
        '-t', '--token',
        default=default_token,
        help='Authentication token (default: $TRUSTGRAPH_TOKEN)',
    )

    parser.add_argument(
        '-w', '--workspace',
        default=default_workspace,
        help=f'Workspace (default: {default_workspace})',
    )

    parser.add_argument(
        '-f', '--flow-id',
        default="default",
        help='Flow ID (default: default)',
    )

    parser.add_argument(
        '-r', '--run-id',
        default="",
        help='Run ID (default: auto-generated)',
    )

    parser.add_argument(
        '-j', '--json',
        action='store_true',
        help='Output as JSON',
    )

    parser.add_argument(
        '--operation',
        choices=['plan-execute', 'execute-plan', 'execute-workflow'],
        default='plan-execute',
        help='Operation mode (default: plan-execute)',
    )

    parser.add_argument(
        '--plan-file',
        help='Path to a JSON plan file (for execute-plan operation)',
    )

    parser.add_argument(
        '--workflow',
        help='Workflow name (for execute-workflow operation)',
    )

    parser.add_argument(
        '-e', '--effort',
        choices=['low', 'high'],
        default='',
        help='Planner effort level for plan-execute (default: service default)',
    )

    parser.add_argument(
        '--bindings-file',
        help='Path to a JSON bindings file (input values for parameterised plans)',
    )

    parser.add_argument(
        'goal',
        nargs='?',
        help='Goal for the orchestrator (or read from stdin if not provided)',
    )

    args = parser.parse_args()

    kwargs = {}

    if args.operation != 'plan-execute':
        kwargs['operation'] = args.operation

    if args.operation == 'execute-plan':
        if not args.plan_file:
            print("Error: --plan-file required for execute-plan",
                  file=sys.stderr)
            sys.exit(1)
        with open(args.plan_file) as f:
            kwargs['plan'] = f.read()

    if args.operation == 'execute-workflow':
        if not args.workflow:
            print("Error: --workflow required for execute-workflow",
                  file=sys.stderr)
            sys.exit(1)
        kwargs['workflow'] = args.workflow

    if args.effort:
        kwargs['effort'] = args.effort

    if args.bindings_file:
        with open(args.bindings_file) as f:
            kwargs['bindings'] = f.read()

    goal = args.goal or ""
    if args.operation == 'plan-execute':
        if goal is None or goal == "":
            if sys.stdin.isatty():
                print("Enter goal (Ctrl-D to finish):", file=sys.stderr)
            goal = sys.stdin.read().strip()
        if not goal:
            print("Error: no goal provided", file=sys.stderr)
            sys.exit(1)

    try:

        api = Api(
            url=args.url, token=args.token, workspace=args.workspace,
        )
        socket = api.socket()
        flow = socket.flow(args.flow_id)

        try:
            if args.json:
                _run_json(flow, goal, args.run_id, **kwargs)
            else:
                _run_streaming(flow, goal, args.run_id, **kwargs)
        finally:
            socket.close()

    except Exception as e:
        print("Exception:", e, flush=True)
        sys.exit(1)


def _run_json(flow, goal, run_id, **kwargs):
    result = flow.orchestrator(goal, run_id=run_id, **kwargs)
    print(json.dumps(result, indent=2))


def _run_streaming(flow, goal, run_id, **kwargs):
    header_printed = False

    for chunk in flow.orchestrator_stream(goal, run_id=run_id, **kwargs):
        if not header_printed:
            print(f"Run:  {chunk.get('run-id', '?')}")
            print(f"Plan: {chunk.get('plan-id', '?')}")
            print()
            header_printed = True

        explain_events = chunk.get("explain-events", [])
        explain = chunk.get("explain", [])
        if explain:
            _print_explain(explain, explain_events)

        explain_detail = chunk.get("explain-detail", [])
        if explain_detail:
            step_id = chunk.get("step-id", "?")
            print(f"  [{step_id}] detail: "
                  f"{len(explain_detail)} triples", flush=True)

        step_id = chunk.get("step-id", "?")
        artifacts = chunk.get("artifacts", {})

        for port, art in artifacts.items():
            artifact_type = art.get("artifact-type", "?")
            artifact = art.get("artifact", {})

            print(f"--- {step_id}/{port} ({artifact_type}) ---")

            if artifact_type in ("ReportArtifact", "TextBlobArtifact"):
                text = artifact.get(
                    "narrative" if artifact_type == "ReportArtifact"
                    else "text", ""
                )
                print(text, end="", flush=True)
            elif artifact_type == "TabularArtifact":
                _print_tabular(artifact)
            elif artifact_type == "SubgraphArtifact":
                _print_subgraph(artifact)
            elif artifact_type == "GeoJsonArtifact":
                _print_geojson(artifact)
            else:
                print(json.dumps(artifact, indent=2))

        if chunk.get("is-final"):
            print()


TG = "https://trustgraph.ai/ns/"
TG_EXECUTION_RUN = TG + "ExecutionRun"
TG_EXECUTION_PLAN = TG + "ExecutionPlan"
TG_PLANNED_STEP = TG + "PlannedStep"
TG_STEP_EXECUTION = TG + "StepExecution"


def _print_explain(triples, event_ids=None):
    by_id = {node["@id"]: node for node in triples if "@id" in node}

    events = event_ids or []
    if not events:
        events = list(by_id.keys())

    for event_id in events:
        node = by_id.get(event_id)
        if not node:
            continue
        types = node.get("@type", [])

        if TG_EXECUTION_PLAN in types:
            _print_plan(node, by_id)
        elif TG_STEP_EXECUTION in types:
            _print_step_execution(node)


def _print_plan(plan_node, by_id):
    run_ref = plan_node.get(
        "http://www.w3.org/ns/prov#wasDerivedFrom", [],
    )
    if run_ref:
        run_id = run_ref[0].get("@id", "")
        run_node = by_id.get(run_id)
        if run_node:
            goal = _explain_val(run_node, TG + "goal")
            if goal:
                print(f"[plan] Goal: {goal}")

    step_refs = plan_node.get(TG + "planStep", [])
    print(f"[plan] Plan: {len(step_refs)} steps")

    step_nodes = []
    for ref in step_refs:
        step_node = by_id.get(ref.get("@id", ""))
        if step_node:
            step_nodes.append(step_node)

    step_nodes.sort(
        key=lambda n: _explain_val(n, TG + "stepOrder"),
    )
    for step_node in step_nodes:
        sid = _explain_val(step_node, TG + "stepId")
        action = _explain_val(step_node, TG + "action")
        order = _explain_val(step_node, TG + "stepOrder")
        print(f"[plan]   step {order}: {sid} ({action})")


def _print_step_execution(node):
    sid = _explain_val(node, TG + "stepId")
    status = _explain_val(node, TG + "status")

    if status == "started":
        action = _explain_val(node, TG + "action")
        print(f"[step] {sid} ({action}): started", flush=True)
    elif status == "running":
        processed = _explain_val(node, TG + "processed")
        total = _explain_val(node, TG + "total")
        total_final = _explain_val(node, TG + "totalFinal")
        if total and total_final == "true":
            print(
                f"[step] {sid}: {processed}/{total}",
                flush=True,
            )
        else:
            print(
                f"[step] {sid}: {processed} processed",
                flush=True,
            )
    elif status == "complete":
        duration = _explain_val(node, TG + "durationMs")
        if duration:
            print(
                f"[step] {sid}: complete ({int(duration)}ms)",
                flush=True,
            )
        else:
            print(f"[step] {sid}: complete", flush=True)
    elif status == "failed":
        error = _explain_val(node, TG + "error")
        print(
            f"[step] {sid}: FAILED — {error}",
            flush=True,
        )


def _explain_val(node, predicate):
    vals = node.get(predicate, [])
    if not vals:
        return ""
    v = vals[0]
    if isinstance(v, dict):
        return v.get("@value", v.get("@id", ""))
    return str(v)


def _print_tabular(artifact):
    columns = artifact.get("columns", [])
    rows = artifact.get("rows", [])
    col_names = [c.get("name", "?") for c in columns]

    if not col_names:
        print("(empty table)")
        return

    try:
        import tabulate
        table = [
            [row.get(c, "") for c in col_names]
            for row in rows
        ]
        print(tabulate.tabulate(
            table,
            headers=col_names,
            tablefmt="pretty",
            stralign="left",
        ))
    except ImportError:
        print(" | ".join(col_names))
        print(" | ".join("---" for _ in col_names))
        for row in rows:
            print(" | ".join(str(row.get(c, "")) for c in col_names))

    print(f"\n{len(rows)} rows")


def _print_text_blob(artifact):
    text = artifact.get("text", "")
    print(text)


def _jsonld_object_value(obj):
    if isinstance(obj, dict):
        if "@id" in obj:
            return obj["@id"]
        if "@value" in obj:
            return obj["@value"]
    return str(obj)


def _flatten_jsonld_nodes(graph):
    nodes = []
    for item in graph:
        if "@graph" in item:
            nodes.extend(item["@graph"])
        else:
            nodes.append(item)
    return nodes


def _print_subgraph(artifact):
    graph = artifact.get("graph", [])
    summary = artifact.get("summary", "")

    if summary:
        print("Summary:")
        print(summary)
        print()

    nodes = _flatten_jsonld_nodes(graph)

    count = 0
    for node in nodes:
        s = node.get("@id", "?")
        for pred, objs in node.items():
            if pred.startswith("@"):
                continue
            if not isinstance(objs, list):
                objs = [objs]
            for obj in objs:
                o = _jsonld_object_value(obj)
                print(f"  {s}  {pred}  {o}")
                count += 1
                if count >= 20:
                    print(f"  ... (truncated)")
                    return


def _print_report(artifact):
    fmt = artifact.get("format", "?")
    narrative = artifact.get("narrative", "")
    print(f"Format: {fmt}")
    print()
    print(narrative)


def _print_geojson(artifact):
    features = artifact.get("features", [])
    geojson_type = artifact.get("type", "?")

    if geojson_type != "FeatureCollection":
        print(json.dumps(artifact, indent=2))
        return

    for feat in features:
        props = feat.get("properties", {})
        geom = feat.get("geometry", {})
        geom_type = geom.get("type", "?")

        label = (
            props.get("label")
            or props.get("sitedesc")
            or props.get("notation")
            or "unnamed"
        )

        summary_parts = []
        for key in ("severity", "severityLevel", "county",
                     "operationalvoltage", "onanrating_kva", "dno"):
            if key in props:
                summary_parts.append(f"{key}={props[key]}")

        summary = ", ".join(summary_parts)
        coords = _format_coords(geom)

        print(f"  {label} ({geom_type}{coords})")
        if summary:
            print(f"    {summary}")

    print(f"\n{len(features)} features")


def _format_coords(geom):
    geom_type = geom.get("type", "")
    coords = geom.get("coordinates")
    if not coords:
        return ""
    if geom_type == "Point":
        return f" @ {coords[0]:.4f},{coords[1]:.4f}"
    if geom_type == "Polygon" and coords:
        ring = coords[0]
        lons = [p[0] for p in ring]
        lats = [p[1] for p in ring]
        return (
            f" [{min(lons):.3f},{min(lats):.3f}"
            f" to {max(lons):.3f},{max(lats):.3f}]"
        )
    return ""


if __name__ == "__main__":
    main()
