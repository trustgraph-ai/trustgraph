"""
SHACL-based policy evaluator.  Builds a small evaluation context graph
from the request, then runs SHACL shapes (policy rules) against it.

Supports the following SHACL target types:
  - sh:targetNode       — exact IRI match
  - sh:targetClass      — rdf:type membership
  - sh:targetSubjectsOf — subject has a given property
  - sh:targetObjectsOf  — subject is object of a given property
  - sh:SPARQLTarget     — full SPARQL SELECT for complex matching

Rules use sh:SPARQLRule (sh:construct) to produce results with
tg-exec-pol vocabulary terms for verdict, disclosure, etc.
"""

import json
import logging
from datetime import datetime, timezone
from rdflib import Graph, Namespace, URIRef, BNode, Literal, RDF, RDFS, XSD

from ... schema import ExecutionPlan, ExecutionPlanStep

logger = logging.getLogger(__name__)

SH = Namespace("http://www.w3.org/ns/shacl#")
TG_EXEC = Namespace("https://trustgraph.ai/ontology/exec/")
TG_EXEC_POL = Namespace("https://trustgraph.ai/ontology/exec-pol/")
TG_UC = Namespace("https://trustgraph.ai/ns/user-context/")

EVAL_NS = "urn:tg:eval:"
SUBJECT_IRI = URIRef(EVAL_NS + "subject")
CONTEXT_IRI = URIRef(EVAL_NS + "context")
STEP_IRI = URIRef(EVAL_NS + "step")

ARTIFACT_TYPE_MAP = {
    "TabularArtifact": TG_EXEC.TabularArtifact,
    "TextBlobArtifact": TG_EXEC.TextBlobArtifact,
    "SubgraphArtifact": TG_EXEC.SubgraphArtifact,
    "ExternalReferenceArtifact": TG_EXEC.ExternalReferenceArtifact,
    "CompositeArtifact": TG_EXEC.CompositeArtifact,
    "ReportArtifact": TG_EXEC.ReportArtifact,
}

EVAL_TYPE_MAP = {
    "plan-preflight": TG_EXEC_POL.PlanPreflight,
    "step-ingress": TG_EXEC_POL.StepIngress,
    "artifact-ingress": TG_EXEC_POL.ArtifactIngress,
    "step-egress": TG_EXEC_POL.StepEgress,
    "artifact-egress": TG_EXEC_POL.ArtifactEgress,
}

VERDICT_MAP = {
    str(TG_EXEC_POL.Allow): "ALLOW",
    str(TG_EXEC_POL.Filter): "FILTER",
    str(TG_EXEC_POL.RequireApproval): "REQUIRE_APPROVAL",
    str(TG_EXEC_POL.InlinePolicy): "INLINE_POLICY",
    str(TG_EXEC_POL.Deny): "DENY",
}

DISCLOSURE_MAP = {
    str(TG_EXEC_POL.Silent): "SILENT",
    str(TG_EXEC_POL.Opaque): "OPAQUE",
    str(TG_EXEC_POL.Transparent): "TRANSPARENT",
}

REDACTION_METHOD_MAP = {
    str(TG_EXEC_POL.Strip): "strip",
    str(TG_EXEC_POL.Mask): "mask",
    str(TG_EXEC_POL.Generalise): "generalise",
    str(TG_EXEC_POL.SyntheticReplace): "synthetic-replace",
}

DEFAULT_PREFIXES = f"""
PREFIX sh: <{SH}>
PREFIX rdf: <{RDF}>
PREFIX rdfs: <{RDFS}>
PREFIX xsd: <{XSD}>
PREFIX tg-exec: <{TG_EXEC}>
PREFIX tg-exec-pol: <{TG_EXEC_POL}>
PREFIX tg-uc: <{TG_UC}>
PREFIX eval: <{EVAL_NS}>
"""


class PolicyRule:

    def __init__(self, rule_id, order, targets, rules, prefixes=""):
        self.rule_id = rule_id
        self.order = order
        self.targets = targets
        self.rules = rules
        self.prefixes = prefixes


def parse_rules(rules_turtle):

    g = Graph()
    g.parse(data=rules_turtle, format="turtle")

    shapes = list(g.subjects(RDF.type, SH.NodeShape))

    rules = []
    for shape_iri in shapes:
        rule_id = str(shape_iri)

        order_val = g.value(shape_iri, SH.order)
        order = int(order_val) if order_val else 0

        prefix_decls = _extract_prefixes(g, shape_iri)

        targets = _extract_targets(g, shape_iri)
        shape_rules = _extract_rules(g, shape_iri)

        rules.append(PolicyRule(
            rule_id=rule_id,
            order=order,
            targets=targets,
            rules=shape_rules,
            prefixes=prefix_decls,
        ))

    rules.sort(key=lambda r: r.order)
    return rules


def _extract_prefixes(g, shape_iri):

    lines = []
    for prefix_node in g.objects(shape_iri, SH.prefixes):
        for decl in g.objects(prefix_node, SH.declare):
            pfx = g.value(decl, SH.prefix)
            ns = g.value(decl, SH.namespace)
            if pfx is not None and ns is not None:
                lines.append(f"PREFIX {pfx}: <{ns}>")
    return "\n".join(lines)


def _extract_targets(g, shape_iri):

    targets = []

    for node in g.objects(shape_iri, SH.targetNode):
        targets.append(("targetNode", str(node)))

    for cls in g.objects(shape_iri, SH.targetClass):
        targets.append(("targetClass", str(cls)))

    for prop in g.objects(shape_iri, SH.targetSubjectsOf):
        targets.append(("targetSubjectsOf", str(prop)))

    for prop in g.objects(shape_iri, SH.targetObjectsOf):
        targets.append(("targetObjectsOf", str(prop)))

    for target_node in g.objects(shape_iri, SH.target):
        target_type = g.value(target_node, RDF.type)
        if target_type == SH.SPARQLTarget:
            select = g.value(target_node, SH.select)
            if select:
                targets.append(("SPARQLTarget", str(select)))

    return targets


def _extract_rules(g, shape_iri):

    rules = []
    for rule_node in g.objects(shape_iri, SH.rule):
        rule_type = g.value(rule_node, RDF.type)
        if rule_type == SH.SPARQLRule:
            construct = g.value(rule_node, SH.construct)
            if construct:
                rules.append(("SPARQLRule", str(construct)))

    return rules


def _add_artifact(g, parent, artifact_dict):
    """Emit typed artifact triples from a canonical artifact dict."""
    artifact_type = artifact_dict.get("artifact-type", "")
    artifact_body = artifact_dict.get("artifact", {})

    art_node = BNode()
    g.add((parent, TG_EXEC.artifact, art_node))

    type_iri = ARTIFACT_TYPE_MAP.get(artifact_type)
    if type_iri:
        g.add((art_node, RDF.type, type_iri))
    else:
        g.add((art_node, TG_EXEC.artifactType, Literal(artifact_type)))

    if isinstance(artifact_body, dict):
        for k, v in artifact_body.items():
            if isinstance(v, str):
                g.add((art_node, TG_EXEC[k], Literal(v)))
            elif isinstance(v, (int, float)):
                g.add((art_node, TG_EXEC[k], Literal(v)))
            elif isinstance(v, dict):
                _add_artifact_field(g, art_node, k, v)
            elif isinstance(v, list):
                for item in v:
                    if isinstance(item, dict):
                        _add_artifact_field(g, art_node, k, item)
                    else:
                        g.add((art_node, TG_EXEC[k], Literal(str(item))))


def _add_artifact_field(g, parent, key, value):
    """Emit a nested dict field within an artifact body."""
    field_node = BNode()
    g.add((parent, TG_EXEC[key], field_node))
    for k, v in value.items():
        if isinstance(v, str):
            g.add((field_node, TG_EXEC[k], Literal(v)))
        elif isinstance(v, (int, float)):
            g.add((field_node, TG_EXEC[k], Literal(v)))
        elif isinstance(v, dict):
            _add_artifact_field(g, field_node, k, v)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    _add_artifact_field(g, field_node, k, item)
                else:
                    g.add((field_node, TG_EXEC[k], Literal(str(item))))


def _add_param_value(g, parent, key, value):
    """Add a step parameter to the graph as a typed artifact."""
    param_node = BNode()
    g.add((parent, TG_EXEC.param, param_node))
    g.add((param_node, TG_EXEC.paramKey, Literal(key)))
    if isinstance(value, dict) and "artifact-type" in value:
        _add_artifact(g, param_node, value)
    elif isinstance(value, str) and value.startswith("ref:"):
        g.add((param_node, TG_EXEC.paramRef, Literal(value[4:])))
    elif isinstance(value, str) and value.startswith("input:"):
        g.add((param_node, TG_EXEC.paramBinding, Literal(value[6:])))
    elif isinstance(value, str):
        raise ValueError(
            f"Bare string param '{key}': '{value}'. "
            f"Params must be artifact dicts, ref: or input: strings."
        )
    else:
        raise ValueError(
            f"Unsupported param type for '{key}': "
            f"{type(value).__name__}. "
            f"Params must be artifact dicts, ref: or input: strings."
        )


def _add_plan_step(g, plan_iri, step, index):
    """Add an ExecutionPlanStep as a typed RDF node linked to the plan."""
    step_node = BNode()
    g.add((plan_iri, TG_EXEC.hasStep, step_node))
    g.add((step_node, RDF.type, TG_EXEC.Step))
    g.add((step_node, TG_EXEC.stepIndex, Literal(index)))

    if step.step_id:
        g.add((step_node, TG_EXEC.stepId, Literal(step.step_id)))
    if step.capability:
        cap_iri = URIRef(f"urn:tg:cap:{step.capability}")
        g.add((step_node, TG_EXEC.invokesCapability, cap_iri))
        g.add((cap_iri, TG_EXEC.capabilityId, Literal(step.capability)))
    if step.action:
        g.add((step_node, TG_EXEC.action, Literal(step.action)))
    for dep in step.depends_on:
        g.add((step_node, TG_EXEC.dependsOn, Literal(dep)))
    for key, value in step.params.items():
        _add_param_value(g, step_node, key, value)


def _build_plan_subject(g, plan):
    """Build RDF triples for an ExecutionPlan subject."""
    g.add((SUBJECT_IRI, RDF.type, TG_EXEC.ExecutionPlan))
    if plan.goal:
        g.add((SUBJECT_IRI, TG_EXEC.goal, Literal(plan.goal)))
    g.add((SUBJECT_IRI, TG_EXEC.stepCount, Literal(len(plan.steps))))
    for index, step in enumerate(plan.steps):
        _add_plan_step(g, SUBJECT_IRI, step, index)


def _build_step_subject(g, step):
    """Build RDF triples for a standalone ExecutionPlanStep subject."""
    g.add((SUBJECT_IRI, RDF.type, TG_EXEC.Step))
    if step.step_id:
        g.add((SUBJECT_IRI, TG_EXEC.stepId, Literal(step.step_id)))
    if step.capability:
        cap_iri = URIRef(f"urn:tg:cap:{step.capability}")
        g.add((SUBJECT_IRI, TG_EXEC.invokesCapability, cap_iri))
        g.add((cap_iri, TG_EXEC.capabilityId, Literal(step.capability)))
    if step.action:
        g.add((SUBJECT_IRI, TG_EXEC.action, Literal(step.action)))
    if step.output_port:
        g.add((SUBJECT_IRI, TG_EXEC.outputPort, Literal(step.output_port)))
    if step.output_artifact_type:
        art_iri = ARTIFACT_TYPE_MAP.get(step.output_artifact_type)
        if art_iri:
            g.add((SUBJECT_IRI, TG_EXEC.outputArtifactType, art_iri))
        else:
            g.add((
                SUBJECT_IRI, TG_EXEC.outputArtifactType,
                Literal(step.output_artifact_type),
            ))
    for dep in step.depends_on:
        g.add((SUBJECT_IRI, TG_EXEC.dependsOn, Literal(dep)))
    for key, value in step.params.items():
        _add_param_value(g, SUBJECT_IRI, key, value)


def _build_artifact_content(g, artifacts_json):
    """Build RDF triples for buffered artifact content (phase 2)."""
    if not artifacts_json:
        return

    try:
        artifacts = json.loads(artifacts_json)
    except (json.JSONDecodeError, TypeError):
        return

    for port_name, chunks in artifacts.items():
        if not chunks:
            continue

        port_node = BNode()
        g.add((SUBJECT_IRI, TG_EXEC.outputArtifact, port_node))
        g.add((port_node, TG_EXEC.outputPort, Literal(port_name)))

        first = chunks[0] if isinstance(chunks, list) else chunks
        art_type = (
            first.get("artifact-type", "")
            if isinstance(first, dict) else ""
        )

        if art_type:
            art_iri = ARTIFACT_TYPE_MAP.get(art_type)
            if art_iri:
                g.add((port_node, RDF.type, art_iri))
            else:
                g.add((
                    port_node, TG_EXEC.outputArtifactType,
                    Literal(art_type),
                ))

        if art_type == "TabularArtifact":
            _build_tabular_metadata(g, port_node, chunks)


def _build_tabular_metadata(g, port_node, chunks):
    """Extract column names and row count from TabularArtifact chunks."""
    column_names = set()
    row_count = 0

    for chunk in (chunks if isinstance(chunks, list) else [chunks]):
        if not isinstance(chunk, dict):
            continue
        artifact = chunk.get("artifact", chunk)
        if not isinstance(artifact, dict):
            continue
        for col in artifact.get("columns", []):
            if isinstance(col, dict) and "name" in col:
                column_names.add(col["name"])
        rows = artifact.get("rows", [])
        if isinstance(rows, list):
            row_count += len(rows)

    for name in sorted(column_names):
        g.add((port_node, TG_EXEC.columnName, Literal(name)))

    g.add((
        port_node, TG_EXEC.rowCount,
        Literal(row_count, datatype=XSD.integer),
    ))


def _build_user_context(g, user_context):
    """Build RDF triples for the user context."""
    g.add((CONTEXT_IRI, RDF.type, TG_UC.UserContext))

    if user_context is None:
        return

    if user_context.user_id:
        user_id = user_context.user_id
        g.add((CONTEXT_IRI, TG_UC.userId, URIRef(user_id)
               if user_id.startswith("urn:") else Literal(user_id)))

    for role in user_context.roles:
        g.add((CONTEXT_IRI, TG_UC.role, Literal(role)))

    for ou in user_context.organisational_units:
        g.add((CONTEXT_IRI, TG_UC.organisationalUnit, Literal(ou)))

    if user_context.purpose:
        g.add((CONTEXT_IRI, TG_UC.purpose, Literal(user_context.purpose)))

    for assignment in user_context.assignments:
        a_node = BNode()
        g.add((CONTEXT_IRI, TG_UC.assignment, a_node))
        if assignment.resource:
            g.add((a_node, TG_UC.resource, Literal(assignment.resource)))
        if assignment.scope:
            g.add((a_node, TG_UC.scope, Literal(assignment.scope)))
        if assignment.status:
            g.add((a_node, TG_UC.status, Literal(assignment.status)))

    for entitlement in user_context.entitlements:
        e_node = BNode()
        g.add((CONTEXT_IRI, TG_UC.entitlement, e_node))
        if entitlement.resource_scope:
            g.add((
                e_node, TG_UC.resourceScope,
                Literal(entitlement.resource_scope),
            ))
        if entitlement.access_level:
            g.add((
                e_node, TG_UC.accessLevel,
                Literal(entitlement.access_level),
            ))

    for oa in user_context.override_authorities:
        oa_node = BNode()
        g.add((CONTEXT_IRI, TG_UC.overrideAuthority, oa_node))
        if oa.policy_area:
            g.add((
                oa_node, TG_UC.policyArea,
                Literal(oa.policy_area),
            ))
        if oa.condition:
            g.add((oa_node, TG_UC.condition, Literal(oa.condition)))

    if user_context.delegation:
        d_node = URIRef(EVAL_NS + "delegation")
        g.add((CONTEXT_IRI, TG_UC.delegation, d_node))
        if user_context.delegation.delegator_id:
            g.add((
                d_node, TG_UC.delegatorId,
                Literal(user_context.delegation.delegator_id),
            ))
        if user_context.delegation.scope:
            g.add((
                d_node, TG_UC.scope,
                Literal(user_context.delegation.scope),
            ))


def build_eval_graph(
    evaluation_type, plan, step, user_context, artifacts=None,
):

    g = Graph()

    g.bind("tg-exec", TG_EXEC)
    g.bind("tg-exec-pol", TG_EXEC_POL)
    g.bind("tg-uc", TG_UC)
    g.bind("sh", SH)
    g.bind("eval", URIRef(EVAL_NS))

    eval_type_iri = EVAL_TYPE_MAP.get(evaluation_type)
    if eval_type_iri:
        g.add((SUBJECT_IRI, TG_EXEC_POL.evaluationType, eval_type_iri))

    if plan:
        _build_plan_subject(g, plan)

    if step:
        _build_step_subject(g, step)

    if artifacts:
        _build_artifact_content(g, artifacts)

    g.add((
        CONTEXT_IRI, TG_UC.evaluationTime,
        Literal(datetime.now(timezone.utc), datatype=XSD.dateTime),
    ))

    _build_user_context(g, user_context)

    return g


def check_target(eval_graph, target_type, target_value, prefixes=""):

    if target_type == "targetNode":
        return SUBJECT_IRI == URIRef(target_value)

    elif target_type == "targetClass":
        target_cls = URIRef(target_value)
        return (SUBJECT_IRI, RDF.type, target_cls) in eval_graph

    elif target_type == "targetSubjectsOf":
        target_prop = URIRef(target_value)
        return any(eval_graph.objects(SUBJECT_IRI, target_prop))

    elif target_type == "targetObjectsOf":
        target_prop = URIRef(target_value)
        return any(eval_graph.subjects(target_prop, SUBJECT_IRI))

    elif target_type == "SPARQLTarget":
        query = DEFAULT_PREFIXES
        if prefixes:
            query += "\n" + prefixes
        query += "\n" + target_value
        try:
            results = eval_graph.query(
                query,
                initBindings={"this": SUBJECT_IRI},
            )
            return len(list(results)) > 0
        except Exception as e:
            logger.error(f"SPARQL target query failed: {e}")
            return False

    return False


def execute_rule(eval_graph, rule_type, rule_value, prefixes=""):

    if rule_type != "SPARQLRule":
        return Graph()

    query = DEFAULT_PREFIXES
    if prefixes:
        query += "\n" + prefixes
    query += "\n" + rule_value

    try:
        result_graph = eval_graph.query(
            query,
            initBindings={"this": SUBJECT_IRI},
        ).graph
        return result_graph if result_graph else Graph()
    except Exception as e:
        logger.error(f"SPARQL rule execution failed: {e}")
        return Graph()


def extract_attestation(result_graph):

    verdict = "ALLOW"
    disclosure = "SILENT"
    boundary_failure = False
    message = ""
    redaction_fields = []

    for result_node in result_graph.subjects(RDF.type, SH.ValidationResult):

        v = result_graph.value(result_node, TG_EXEC_POL.verdict)
        if v:
            verdict = VERDICT_MAP.get(str(v), str(v))

        d = result_graph.value(result_node, TG_EXEC_POL.disclosure)
        if d:
            disclosure = DISCLOSURE_MAP.get(str(d), str(d))

        bf = result_graph.value(result_node, TG_EXEC_POL.boundaryFailure)
        if bf is not None:
            boundary_failure = bf.toPython() if hasattr(bf, 'toPython') else bool(bf)

        msg = result_graph.value(result_node, SH.resultMessage)
        if msg:
            message = str(msg)

        field = result_graph.value(result_node, TG_EXEC_POL.affectedField)
        method = result_graph.value(result_node, TG_EXEC_POL.redactionMethod)
        if field:
            redaction_fields.append({
                "field": str(field),
                "method": REDACTION_METHOD_MAP.get(str(method), str(method)) if method else "strip",
            })

    inline_ports = []
    for result_node in result_graph.subjects(RDF.type, SH.ValidationResult):
        for port in result_graph.objects(result_node, TG_EXEC_POL.inlinePort):
            port_str = str(port)
            if port_str not in inline_ports:
                inline_ports.append(port_str)

    return {
        "verdict": verdict,
        "disclosure": disclosure,
        "boundary_failure": boundary_failure,
        "message": message,
        "redaction_fields": redaction_fields,
        "inline_ports": inline_ports,
    }


def evaluate_rules(
    rules, evaluation_type, plan, step, user_context, artifacts=None,
):

    eval_graph = build_eval_graph(
        evaluation_type, plan, step, user_context, artifacts=artifacts,
    )

    for rule in rules:

        target_matched = False
        for target_type, target_value in rule.targets:
            if check_target(eval_graph, target_type, target_value,
                            rule.prefixes):
                target_matched = True
                break

        if not target_matched:
            continue

        combined_results = Graph()
        for rule_type, rule_value in rule.rules:
            result_graph = execute_rule(
                eval_graph, rule_type, rule_value, rule.prefixes,
            )
            combined_results += result_graph

        if len(combined_results) > 0:
            attestation = extract_attestation(combined_results)
            attestation["matched_rule"] = rule.rule_id
            return attestation

    return {
        "verdict": "ALLOW",
        "disclosure": "SILENT",
        "boundary_failure": False,
        "message": "",
        "redaction_fields": [],
        "inline_ports": [],
        "matched_rule": None,
    }
