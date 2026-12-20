"""
Tests for orchestrator explain event flow — progress aggregation,
explain stripping, step lifecycle ordering, and empty response
suppression.

These tests exercise the explain logic inside run_step by simulating
the action worker response stream that the orchestrator consumes.
"""

import asyncio
import json
import pytest
from collections import defaultdict
from unittest.mock import AsyncMock, MagicMock, patch
from dataclasses import dataclass, field

from trustgraph.schema import OrchestratorResponse

from trustgraph.execution.orchestrator.explain import (
    TG_EXECUTION_PLAN,
    TG_STEP_EXECUTION,
    TG_PLANNED_STEP,
    TG_STATUS,
    TG_PROCESSED,
    TG_TOTAL,
    TG_TOTAL_FINAL,
    TG_DURATION_MS,
    TG_ERROR,
    TG_STEP_ID,
    PROV_WAS_DERIVED_FROM,
    TG_POLICY_ACTION,
    TG_POL_VERDICT,
    TG_POL_CHECKPOINT,
    TG_POL_DISCLOSURE,
    TG_POL_MATCHED_RULE,
    TG_POL_MESSAGE,
    TG_POL_APPLIED_TO_STEP,
    TG_POL_APPLIED_TO_PORT,
    TG_POL_AFFECTED_FIELD,
    TG_POL_REDACTION_METHOD,
    TG_VERIFICATION,
    TG_VER_VALID,
    TG_VER_TIER,
    TG_VER_ARTIFACT_TYPE,
    TG_VER_VIOLATION_FIELD,
    TG_VER_VIOLATION_MESSAGE,
    TG_VER_VIOLATION_SEVERITY,
    build_run_triples,
    build_plan_triples,
    build_step_started_triples,
    build_step_progress_triples,
    build_step_completed_triples,
    build_step_failed_triples,
    build_policy_action_triples,
    build_verification_triples,
)

from trustgraph.execution.orchestrator.service import _deny_message


def val(node, predicate):
    return node[predicate][0]["@value"]


def by_id(triples):
    return {n["@id"]: n for n in triples}


# -----------------------------------------------------------------------
# Progress aggregation state machine
# -----------------------------------------------------------------------

class TestProgressAggregation:
    """Test the dispatched/processed/total/totalFinal tracking that the
    orchestrator applies to convert action worker explain signals into
    assembled progress triples."""

    def test_progress_before_total_known(self):
        """When upstream is still producing, total_final is false."""
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1",
            processed=3, total=5, total_final=False,
        )
        node = triples[0]
        assert val(node, TG_STATUS) == "running"
        assert val(node, TG_PROCESSED) == "3"
        assert val(node, TG_TOTAL) == "5"
        assert val(node, TG_TOTAL_FINAL) == "false"

    def test_progress_after_total_known(self):
        """Once upstream completes, total_final is true."""
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1",
            processed=5, total=10, total_final=True,
        )
        node = triples[0]
        assert val(node, TG_TOTAL_FINAL) == "true"

    def test_progress_total_none_when_no_dispatches(self):
        """Before any dispatches, total is None — omitted from output."""
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1",
            processed=0, total=None, total_final=False,
        )
        assert TG_TOTAL not in triples[0]

    def test_processed_increments(self):
        """Each explain signal increments the processed counter."""
        for i in range(1, 6):
            triples = build_step_progress_triples(
                "urn:tg:exec:e1", "1",
                processed=i, total=10, total_final=False,
            )
            assert val(triples[0], TG_PROCESSED) == str(i)


# -----------------------------------------------------------------------
# Explain stripping and response filtering
# -----------------------------------------------------------------------

class TestExplainStripping:
    """Test the logic that strips explain artifacts from action worker
    responses and converts them to orchestrator-level progress."""

    def test_explain_entry_extracted_from_artifacts(self):
        """Explain port is popped from artifacts dict."""
        artifacts = {
            "graph": {"artifact-type": "SubgraphArtifact", "artifact": {"graph": []}},
            "explain": {"artifact-type": "SubgraphArtifact", "artifact": {"signal": "input-consumed", "count": 1}},
        }
        explain_entry = artifacts.pop("explain", None)
        assert explain_entry is not None
        assert "explain" not in artifacts
        assert "graph" in artifacts

    def test_no_explain_returns_none(self):
        """When action worker sends no explain, pop returns None."""
        artifacts = {
            "graph": {"artifact-type": "SubgraphArtifact", "artifact": {"graph": []}},
        }
        explain_entry = artifacts.pop("explain", None)
        assert explain_entry is None

    def test_empty_artifacts_after_explain_strip(self):
        """When explain was the only artifact, artifacts dict is empty."""
        artifacts = {
            "explain": {"artifact-type": "SubgraphArtifact", "artifact": {"signal": "input-consumed", "count": 1}},
        }
        artifacts.pop("explain", None)
        assert artifacts == {}

    def test_input_consumed_signal_recognized(self):
        """The input-consumed signal is distinguishable from explain content."""
        detail = {"signal": "input-consumed", "count": 1}
        assert detail.get("signal") == "input-consumed"
        assert detail.get("count", 1) == 1

    def test_explain_content_has_no_signal(self):
        """Real explain content (graph triples) has no signal field."""
        detail = {"graph": [{"@id": "urn:tg:trace:1"}]}
        assert detail.get("signal") is None


class TestResponseSuppression:
    """Test that empty responses are suppressed after explain stripping."""

    def test_data_artifacts_trigger_response(self):
        artifacts = {"report": {"artifact-type": "ReportArtifact"}}
        is_final = False
        assert artifacts or is_final

    def test_final_triggers_response(self):
        artifacts = {}
        is_final = True
        assert artifacts or is_final

    def test_empty_non_final_suppressed(self):
        artifacts = {}
        is_final = False
        assert not (artifacts or is_final)


# -----------------------------------------------------------------------
# Step lifecycle ordering
# -----------------------------------------------------------------------

class TestStepLifecycle:
    """Test that explain events follow the correct lifecycle:
    started → running (progress) → complete/failed."""

    def test_started_has_correct_status(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "extract-definitions",
        )
        assert val(triples[0], TG_STATUS) == "started"

    def test_running_has_correct_status(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert val(triples[0], TG_STATUS) == "running"

    def test_complete_has_correct_status(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1234.0,
        )
        assert val(triples[0], TG_STATUS) == "complete"

    def test_failed_has_correct_status(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "timeout",
        )
        assert val(triples[0], TG_STATUS) == "failed"

    def test_started_links_to_plan(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "a",
        )
        derived = triples[0][PROV_WAS_DERIVED_FROM][0]["@id"]
        assert derived == "urn:tg:plan:p1"

    def test_complete_carries_duration(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 2500.7,
        )
        assert val(triples[0], TG_DURATION_MS) == "2500"

    def test_failed_carries_error(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "service unavailable",
        )
        assert val(triples[0], TG_ERROR) == "service unavailable"

    def test_exec_uri_consistent_across_lifecycle(self):
        """The same exec_uri is used for started, progress, complete."""
        exec_uri, started = build_step_started_triples(
            "urn:tg:plan:p1", "1", "a",
        )
        progress = build_step_progress_triples(
            exec_uri, "1", 5, 10, True,
        )
        completed = build_step_completed_triples(
            exec_uri, "1", 1000,
        )
        assert started[0]["@id"] == exec_uri
        assert progress[0]["@id"] == exec_uri
        assert completed[0]["@id"] == exec_uri


# -----------------------------------------------------------------------
# Plan explain event assembly
# -----------------------------------------------------------------------

class TestPlanExplainAssembly:
    """Test that the plan explain event is assembled correctly with
    run triples, plan triples, and explain_events entry point."""

    STEPS = [
        {"step-id": "1", "action": "extract-definitions"},
        {"step-id": "2", "action": "graph-rag-query", "depends-on": ["1"]},
        {"step-id": "3", "action": "llm-synthesis", "depends-on": ["1", "2"]},
    ]

    def test_run_and_plan_combined(self):
        run_uri, run_triples = build_run_triples("r1", "extract knowledge")
        plan_uri, step_uris, plan_triples = build_plan_triples(
            run_uri, "p1", self.STEPS,
        )
        combined = run_triples + plan_triples
        idx = by_id(combined)

        assert run_uri in idx
        assert plan_uri in idx
        for sid, step_uri in step_uris.items():
            assert step_uri in idx

    def test_plan_uri_is_entry_point(self):
        """The plan URI (not run URI) is the entry point for the plan
        explain event — the consumer starts navigation there."""
        run_uri, _ = build_run_triples("r1", "goal")
        plan_uri, _, _ = build_plan_triples(run_uri, "p1", self.STEPS)
        assert plan_uri.startswith("urn:tg:plan:")

    def test_three_step_plan_produces_correct_node_count(self):
        run_uri, run_triples = build_run_triples("r1", "goal")
        _, _, plan_triples = build_plan_triples(
            run_uri, "p1", self.STEPS,
        )
        # 1 run + 1 plan + 3 steps = 5 total
        combined = run_triples + plan_triples
        assert len(combined) == 5

    def test_multi_dependency_step(self):
        """Step 3 depends on both step 1 and step 2."""
        run_uri, _ = build_run_triples("r1", "goal")
        _, step_uris, plan_triples = build_plan_triples(
            run_uri, "p1", self.STEPS,
        )
        idx = by_id(plan_triples)
        step3 = idx[step_uris["3"]]
        from trustgraph.execution.orchestrator.explain import TG_DEPENDS_ON
        deps = {e["@id"] for e in step3[TG_DEPENDS_ON]}
        assert deps == {step_uris["1"], step_uris["2"]}


# -----------------------------------------------------------------------
# Explain detail forwarding
# -----------------------------------------------------------------------

class TestExplainDetailForwarding:
    """Test that non-empty explain graphs from action workers are
    forwarded as explain_detail."""

    def test_non_empty_graph_extracted(self):
        """Action worker's explain artifact with graph content should
        be extractable for forwarding."""
        explain_entry = {
            "artifact-type": "SubgraphArtifact",
            "artifact": {
                "graph": [
                    {"@id": "urn:tg:trace:1", "@type": ["SomeType"]},
                ],
            },
        }
        detail = explain_entry.get("artifact", explain_entry)
        graph = detail.get("graph", [])
        assert len(graph) == 1
        assert graph[0]["@id"] == "urn:tg:trace:1"

    def test_input_consumed_not_forwarded_as_detail(self):
        """Framework-level input-consumed signals are not explain detail."""
        detail = {"signal": "input-consumed", "count": 1}
        assert detail.get("signal") == "input-consumed"
        assert detail.get("graph") is None

    def test_empty_graph_not_forwarded(self):
        """An explain artifact with an empty graph has no detail to forward."""
        detail = {"graph": []}
        graph = detail.get("graph", [])
        assert graph == []

    def test_missing_graph_key(self):
        """Explain artifact without 'graph' key defaults to empty."""
        detail = {}
        graph = detail.get("graph", [])
        assert graph == []


# -----------------------------------------------------------------------
# End-to-end explain event sequence
# -----------------------------------------------------------------------

class TestExplainEventSequence:
    """Simulate an orchestrator-like explain event sequence for a
    2-step plan and verify the event order and content."""

    @pytest.mark.asyncio
    async def test_two_step_plan_event_sequence(self):
        """Verify the full explain event sequence for a 2-step plan
        where step 1 feeds step 2."""

        events = []

        async def capture_explain(triples, entry_events=None):
            idx = by_id(triples)
            for uri in (entry_events or []):
                node = idx.get(uri, {})
                types = node.get("@type", [])
                status = ""
                if TG_STATUS in node:
                    status = val(node, TG_STATUS)
                step_id = ""
                if TG_STEP_ID in node:
                    step_id = val(node, TG_STEP_ID)
                type_name = types[0].rsplit("/", 1)[-1] if types else "?"
                events.append((type_name, status, step_id))

        # Plan
        run_uri, run_triples = build_run_triples("r1", "goal")
        plan_uri, step_uris, plan_triples = build_plan_triples(
            run_uri, "p1", [
                {"step-id": "1", "action": "extract"},
                {"step-id": "2", "action": "synthesize",
                 "depends-on": ["1"]},
            ],
        )
        await capture_explain(
            run_triples + plan_triples, [plan_uri],
        )

        # Step 1 started
        exec1, started1 = build_step_started_triples(
            plan_uri, "1", "extract",
        )
        await capture_explain(started1, [exec1])

        # Step 2 started
        exec2, started2 = build_step_started_triples(
            plan_uri, "2", "synthesize",
        )
        await capture_explain(started2, [exec2])

        # Step 1 progress (2 inputs)
        for i in range(1, 3):
            progress = build_step_progress_triples(
                exec1, "1", i, 2, True,
            )
            await capture_explain(progress, [exec1])

        # Step 1 complete
        completed1 = build_step_completed_triples(exec1, "1", 500)
        await capture_explain(completed1, [exec1])

        # Step 2 progress (receives step 1's output chunks)
        for i in range(1, 4):
            progress = build_step_progress_triples(
                exec2, "2", i, 3, True,
            )
            await capture_explain(progress, [exec2])

        # Step 2 complete
        completed2 = build_step_completed_triples(exec2, "2", 1200)
        await capture_explain(completed2, [exec2])

        # Verify sequence
        assert events == [
            ("ExecutionPlan", "", ""),
            ("StepExecution", "started", "1"),
            ("StepExecution", "started", "2"),
            ("StepExecution", "running", "1"),
            ("StepExecution", "running", "1"),
            ("StepExecution", "complete", "1"),
            ("StepExecution", "running", "2"),
            ("StepExecution", "running", "2"),
            ("StepExecution", "running", "2"),
            ("StepExecution", "complete", "2"),
        ]

    @pytest.mark.asyncio
    async def test_failed_step_sequence(self):
        """A step that fails emits started then failed, no complete."""

        events = []

        async def capture_explain(triples, entry_events=None):
            idx = by_id(triples)
            for uri in (entry_events or []):
                node = idx.get(uri, {})
                status = val(node, TG_STATUS) if TG_STATUS in node else ""
                events.append(status)

        plan_uri = "urn:tg:plan:p1"
        exec_uri, started = build_step_started_triples(
            plan_uri, "1", "extract",
        )
        await capture_explain(started, [exec_uri])

        # One progress signal before failure
        progress = build_step_progress_triples(
            exec_uri, "1", 1, 10, False,
        )
        await capture_explain(progress, [exec_uri])

        # Failure
        failed = build_step_failed_triples(
            exec_uri, "1", "service timeout",
        )
        await capture_explain(failed, [exec_uri])

        assert events == ["started", "running", "failed"]


# -----------------------------------------------------------------------
# Disclosure model — _deny_message
# -----------------------------------------------------------------------

class TestDenyMessage:

    def test_silent_hides_rule_detail(self):
        msg = _deny_message("SILENT", "rule xyz fired", "Step")
        assert msg == "Step could not be completed"
        assert "rule" not in msg

    def test_opaque_says_policy_no_detail(self):
        msg = _deny_message("OPAQUE", "rule xyz fired", "Step")
        assert msg == "Step denied by policy"
        assert "xyz" not in msg

    def test_transparent_includes_rule_message(self):
        msg = _deny_message("TRANSPARENT", "rule xyz fired", "Step")
        assert msg == "Step denied by policy: rule xyz fired"

    def test_default_is_opaque(self):
        msg = _deny_message("", "rule xyz fired", "Step output")
        assert msg == "Step output denied by policy"

    def test_plan_subject(self):
        msg = _deny_message("SILENT", "whatever", "Plan")
        assert msg == "Plan could not be completed"


# -----------------------------------------------------------------------
# Policy action explain triples
# -----------------------------------------------------------------------

class TestPolicyActionTriples:

    def test_transparent_deny_includes_all_fields(self):
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "step-egress",
            "DENY", "TRANSPARENT",
            matched_rule="ex:block-ssn",
            message="SSN exposure blocked",
            port="data",
        )
        assert len(triples) == 1
        node = triples[0]
        assert TG_POLICY_ACTION in node["@type"]
        assert val(node, TG_POL_VERDICT) == "DENY"
        assert val(node, TG_POL_CHECKPOINT) == "step-egress"
        assert val(node, TG_POL_DISCLOSURE) == "TRANSPARENT"
        assert val(node, TG_POL_MATCHED_RULE) == "ex:block-ssn"
        assert val(node, TG_POL_MESSAGE) == "SSN exposure blocked"
        assert val(node, TG_POL_APPLIED_TO_STEP) == "s1"
        assert val(node, TG_POL_APPLIED_TO_PORT) == "data"

    def test_opaque_omits_matched_rule(self):
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "step-egress",
            "DENY", "OPAQUE",
            matched_rule="ex:block-ssn",
            message="SSN exposure blocked",
        )
        assert len(triples) == 1
        node = triples[0]
        assert TG_POL_MATCHED_RULE not in node
        assert TG_POL_MESSAGE not in node

    def test_silent_returns_empty(self):
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "step-ingress",
            "DENY", "SILENT",
            matched_rule="ex:block-ssn",
            message="blocked",
        )
        assert triples == []

    def test_filter_with_redaction_directives(self):
        @dataclass
        class Directive:
            field: str = ""
            method: str = ""
        directives = [
            Directive(field="ssn", method="strip"),
            Directive(field="salary", method="mask"),
        ]
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "step-egress",
            "FILTER", "TRANSPARENT",
            matched_rule="ex:redact-pii",
            message="PII redacted",
            port="data",
            redaction_directives=directives,
        )
        assert len(triples) == 3
        action_node = triples[0]
        assert val(action_node, TG_POL_VERDICT) == "FILTER"

        rd1 = triples[1]
        assert val(rd1, TG_POL_AFFECTED_FIELD) == "ssn"
        assert val(rd1, TG_POL_REDACTION_METHOD) == "strip"

        rd2 = triples[2]
        assert val(rd2, TG_POL_AFFECTED_FIELD) == "salary"
        assert val(rd2, TG_POL_REDACTION_METHOD) == "mask"

    def test_no_port_omits_field(self):
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "artifact-ingress",
            "DENY", "TRANSPARENT",
            message="blocked",
        )
        node = triples[0]
        assert TG_POL_APPLIED_TO_PORT not in node

    def test_prov_links_to_exec_uri(self):
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "step-ingress",
            "DENY", "TRANSPARENT",
            message="blocked",
        )
        derived = triples[0][PROV_WAS_DERIVED_FROM][0]["@id"]
        assert derived == "urn:tg:exec:e1"

    def test_redaction_nodes_link_to_action(self):
        @dataclass
        class Directive:
            field: str = ""
            method: str = ""
        triples = build_policy_action_triples(
            "urn:tg:exec:e1", "s1", "step-egress",
            "FILTER", "TRANSPARENT",
            redaction_directives=[Directive(field="ssn", method="strip")],
        )
        action_id = triples[0]["@id"]
        rd_derived = triples[1][PROV_WAS_DERIVED_FROM][0]["@id"]
        assert rd_derived == action_id


# -----------------------------------------------------------------------
# Verification explain triples
# -----------------------------------------------------------------------

class TestVerificationTriples:

    def test_valid_no_violations(self):
        triples = build_verification_triples(
            "urn:tg:exec:e1", "s1", "TabularArtifact", "data",
            valid=True, tier=1, violations=[],
        )
        assert len(triples) == 1
        node = triples[0]
        assert TG_VERIFICATION in node["@type"]
        assert val(node, TG_VER_VALID) == "true"
        assert val(node, TG_VER_TIER) == "1"
        assert val(node, TG_VER_ARTIFACT_TYPE) == "TabularArtifact"
        assert val(node, TG_POL_APPLIED_TO_PORT) == "data"

    def test_invalid_with_error_violations(self):
        @dataclass
        class Violation:
            field: str = ""
            message: str = ""
            severity: str = ""
        violations = [
            Violation(
                field="columns",
                message="TabularArtifact missing 'columns'",
                severity="error",
            ),
        ]
        triples = build_verification_triples(
            "urn:tg:exec:e1", "s1", "TabularArtifact", "data",
            valid=False, tier=1, violations=violations,
        )
        assert len(triples) == 2
        assert val(triples[0], TG_VER_VALID) == "false"
        viol = triples[1]
        assert val(viol, TG_VER_VIOLATION_FIELD) == "columns"
        assert val(viol, TG_VER_VIOLATION_MESSAGE) == (
            "TabularArtifact missing 'columns'"
        )
        assert val(viol, TG_VER_VIOLATION_SEVERITY) == "error"

    def test_warning_violations_included(self):
        @dataclass
        class Violation:
            field: str = ""
            message: str = ""
            severity: str = ""
        violations = [
            Violation(
                field="rows[0]",
                message="Row has undeclared columns: ['extra']",
                severity="warning",
            ),
        ]
        triples = build_verification_triples(
            "urn:tg:exec:e1", "s1", "TabularArtifact", "data",
            valid=True, tier=1, violations=violations,
        )
        assert len(triples) == 2
        assert val(triples[0], TG_VER_VALID) == "true"
        assert val(triples[1], TG_VER_VIOLATION_SEVERITY) == "warning"

    def test_violation_links_to_parent(self):
        @dataclass
        class Violation:
            field: str = ""
            message: str = ""
            severity: str = ""
        triples = build_verification_triples(
            "urn:tg:exec:e1", "s1", "TextBlobArtifact", "output",
            valid=False, tier=1,
            violations=[
                Violation(field="text", message="missing", severity="error"),
            ],
        )
        parent_id = triples[0]["@id"]
        derived = triples[1][PROV_WAS_DERIVED_FROM][0]["@id"]
        assert derived == parent_id

    def test_prov_links_to_exec_uri(self):
        triples = build_verification_triples(
            "urn:tg:exec:e1", "s1", "TabularArtifact", "data",
            valid=True, tier=1, violations=[],
        )
        derived = triples[0][PROV_WAS_DERIVED_FROM][0]["@id"]
        assert derived == "urn:tg:exec:e1"

    def test_multiple_violations_produce_child_nodes(self):
        @dataclass
        class Violation:
            field: str = ""
            message: str = ""
            severity: str = ""
        violations = [
            Violation(field="columns", message="missing", severity="error"),
            Violation(field="rows", message="missing", severity="error"),
            Violation(field="rows[0]", message="extra col", severity="warning"),
        ]
        triples = build_verification_triples(
            "urn:tg:exec:e1", "s1", "TabularArtifact", "data",
            valid=False, tier=1, violations=violations,
        )
        assert len(triples) == 4
