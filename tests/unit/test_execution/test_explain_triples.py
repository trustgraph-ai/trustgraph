"""
Tests for the orchestrator explain triple builder — verifies URI
structure, JSON-LD shape, provenance linkage, and property values
for all entity types.
"""

import pytest
from unittest.mock import patch

from trustgraph.execution.orchestrator.explain import (
    build_run_triples,
    build_plan_triples,
    build_step_started_triples,
    build_step_progress_triples,
    build_step_completed_triples,
    build_step_failed_triples,
    TG_EXECUTION_RUN,
    TG_EXECUTION_PLAN,
    TG_PLANNED_STEP,
    TG_STEP_EXECUTION,
    TG_GOAL,
    TG_RUN_ID,
    TG_PLAN_STEP,
    TG_STEP_ID,
    TG_ACTION,
    TG_STEP_ORDER,
    TG_DEPENDS_ON,
    TG_STATUS,
    TG_PROCESSED,
    TG_TOTAL,
    TG_TOTAL_FINAL,
    TG_DURATION_MS,
    TG_ERROR,
    PROV_STARTED_AT_TIME,
    PROV_WAS_DERIVED_FROM,
)


def val(node, predicate):
    """Extract the first @value from a predicate's value list."""
    return node[predicate][0]["@value"]


def iri(node, predicate):
    """Extract the first @id from a predicate's value list."""
    return node[predicate][0]["@id"]


def by_id(triples):
    """Index a triple list by @id."""
    return {n["@id"]: n for n in triples}


class TestBuildRunTriples:

    def test_returns_uri_and_triples(self):
        uri, triples = build_run_triples("run-123", "extract knowledge")
        assert uri == "urn:tg:run:run-123"
        assert len(triples) == 1

    def test_node_type(self):
        _, triples = build_run_triples("run-1", "goal")
        assert triples[0]["@type"] == [TG_EXECUTION_RUN]

    def test_node_id_matches_returned_uri(self):
        uri, triples = build_run_triples("run-1", "goal")
        assert triples[0]["@id"] == uri

    def test_goal_stored(self):
        _, triples = build_run_triples("run-1", "extract from doc")
        assert val(triples[0], TG_GOAL) == "extract from doc"

    def test_run_id_stored(self):
        _, triples = build_run_triples("run-42", "goal")
        assert val(triples[0], TG_RUN_ID) == "run-42"

    def test_has_timestamp(self):
        _, triples = build_run_triples("run-1", "goal")
        assert PROV_STARTED_AT_TIME in triples[0]


class TestBuildPlanTriples:

    STEPS = [
        {"step-id": "1", "action": "extract-definitions"},
        {"step-id": "2", "action": "graph-rag-query", "depends-on": ["1"]},
    ]

    def test_returns_plan_uri_and_step_uris(self):
        plan_uri, step_uris, _ = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        assert plan_uri == "urn:tg:plan:plan-1"
        assert step_uris == {
            "1": "urn:tg:step:plan-1:1",
            "2": "urn:tg:step:plan-1:2",
        }

    def test_plan_node_is_first(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        assert triples[0]["@type"] == [TG_EXECUTION_PLAN]

    def test_plan_derived_from_run(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        assert iri(triples[0], PROV_WAS_DERIVED_FROM) == "urn:tg:run:r1"

    def test_plan_links_to_steps(self):
        _, step_uris, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        plan_node = triples[0]
        linked = {e["@id"] for e in plan_node[TG_PLAN_STEP]}
        assert linked == set(step_uris.values())

    def test_step_node_count(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        step_nodes = [t for t in triples if TG_PLANNED_STEP in t["@type"]]
        assert len(step_nodes) == 2

    def test_step_type_and_id(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        idx = by_id(triples)
        node = idx["urn:tg:step:plan-1:1"]
        assert node["@type"] == [TG_PLANNED_STEP]
        assert val(node, TG_STEP_ID) == "1"

    def test_step_action(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        idx = by_id(triples)
        assert val(idx["urn:tg:step:plan-1:1"], TG_ACTION) == \
            "extract-definitions"
        assert val(idx["urn:tg:step:plan-1:2"], TG_ACTION) == \
            "graph-rag-query"

    def test_step_order(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        idx = by_id(triples)
        assert val(idx["urn:tg:step:plan-1:1"], TG_STEP_ORDER) == "1"
        assert val(idx["urn:tg:step:plan-1:2"], TG_STEP_ORDER) == "2"

    def test_dependencies(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        idx = by_id(triples)
        step2 = idx["urn:tg:step:plan-1:2"]
        deps = [e["@id"] for e in step2[TG_DEPENDS_ON]]
        assert deps == ["urn:tg:step:plan-1:1"]

    def test_no_dependencies_omits_field(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        idx = by_id(triples)
        step1 = idx["urn:tg:step:plan-1:1"]
        assert TG_DEPENDS_ON not in step1

    def test_capability_fallback(self):
        """Steps using 'capability' key instead of 'action'."""
        steps = [{"step-id": "1", "capability": "llm-synthesis"}]
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", steps,
        )
        idx = by_id(triples)
        assert val(idx["urn:tg:step:plan-1:1"], TG_ACTION) == \
            "llm-synthesis"

    def test_plan_has_timestamp(self):
        _, _, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", self.STEPS,
        )
        assert PROV_STARTED_AT_TIME in triples[0]

    def test_single_step_plan(self):
        steps = [{"step-id": "only", "action": "llm-synthesis"}]
        plan_uri, step_uris, triples = build_plan_triples(
            "urn:tg:run:r1", "plan-1", steps,
        )
        assert len(step_uris) == 1
        step_nodes = [t for t in triples if TG_PLANNED_STEP in t["@type"]]
        assert len(step_nodes) == 1


class TestBuildStepStartedTriples:

    def test_returns_exec_uri_and_triples(self):
        exec_uri, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "extract-definitions",
        )
        assert exec_uri.startswith("urn:tg:exec:")
        assert len(triples) == 1

    def test_unique_exec_uri(self):
        uri1, _ = build_step_started_triples("urn:tg:plan:p1", "1", "a")
        uri2, _ = build_step_started_triples("urn:tg:plan:p1", "1", "a")
        assert uri1 != uri2

    def test_node_type(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "extract-definitions",
        )
        assert triples[0]["@type"] == [TG_STEP_EXECUTION]

    def test_derived_from_plan(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "extract-definitions",
        )
        assert iri(triples[0], PROV_WAS_DERIVED_FROM) == "urn:tg:plan:p1"

    def test_step_id(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "42", "extract-definitions",
        )
        assert val(triples[0], TG_STEP_ID) == "42"

    def test_action(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "graph-rag-query",
        )
        assert val(triples[0], TG_ACTION) == "graph-rag-query"

    def test_status_is_started(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "a",
        )
        assert val(triples[0], TG_STATUS) == "started"

    def test_has_timestamp(self):
        _, triples = build_step_started_triples(
            "urn:tg:plan:p1", "1", "a",
        )
        assert PROV_STARTED_AT_TIME in triples[0]


class TestBuildStepProgressTriples:

    def test_returns_single_node(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert len(triples) == 1

    def test_uses_given_exec_uri(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert triples[0]["@id"] == "urn:tg:exec:e1"

    def test_node_type(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert triples[0]["@type"] == [TG_STEP_EXECUTION]

    def test_status_is_running(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert val(triples[0], TG_STATUS) == "running"

    def test_processed_count(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 17, 30, True,
        )
        assert val(triples[0], TG_PROCESSED) == "17"

    def test_total_count(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert val(triples[0], TG_TOTAL) == "10"

    def test_total_final_true(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        )
        assert val(triples[0], TG_TOTAL_FINAL) == "true"

    def test_total_final_false(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, False,
        )
        assert val(triples[0], TG_TOTAL_FINAL) == "false"

    def test_total_none_omits_field(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, None, False,
        )
        assert TG_TOTAL not in triples[0]

    def test_total_none_still_has_total_final(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, None, False,
        )
        assert TG_TOTAL_FINAL in triples[0]

    def test_step_id(self):
        triples = build_step_progress_triples(
            "urn:tg:exec:e1", "3", 5, 10, True,
        )
        assert val(triples[0], TG_STEP_ID) == "3"


class TestBuildStepCompletedTriples:

    def test_returns_single_node(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1234.5,
        )
        assert len(triples) == 1

    def test_uses_given_exec_uri(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1234.5,
        )
        assert triples[0]["@id"] == "urn:tg:exec:e1"

    def test_node_type(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1234.5,
        )
        assert triples[0]["@type"] == [TG_STEP_EXECUTION]

    def test_status_is_complete(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1234.5,
        )
        assert val(triples[0], TG_STATUS) == "complete"

    def test_duration_truncated_to_int(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1234.7,
        )
        assert val(triples[0], TG_DURATION_MS) == "1234"

    def test_step_id(self):
        triples = build_step_completed_triples(
            "urn:tg:exec:e1", "2", 500,
        )
        assert val(triples[0], TG_STEP_ID) == "2"


class TestBuildStepFailedTriples:

    def test_returns_single_node(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "timeout",
        )
        assert len(triples) == 1

    def test_uses_given_exec_uri(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "timeout",
        )
        assert triples[0]["@id"] == "urn:tg:exec:e1"

    def test_node_type(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "timeout",
        )
        assert triples[0]["@type"] == [TG_STEP_EXECUTION]

    def test_status_is_failed(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "timeout",
        )
        assert val(triples[0], TG_STATUS) == "failed"

    def test_error_message(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "1", "service unavailable",
        )
        assert val(triples[0], TG_ERROR) == "service unavailable"

    def test_step_id(self):
        triples = build_step_failed_triples(
            "urn:tg:exec:e1", "3", "boom",
        )
        assert val(triples[0], TG_STEP_ID) == "3"


class TestJsonLdShape:
    """Cross-cutting checks that all builders produce valid JSON-LD
    node structure."""

    def _all_nodes(self):
        nodes = []
        _, run = build_run_triples("r1", "goal")
        nodes.extend(run)
        _, _, plan = build_plan_triples("urn:tg:run:r1", "p1", [
            {"step-id": "1", "action": "a"},
        ])
        nodes.extend(plan)
        _, started = build_step_started_triples("urn:tg:plan:p1", "1", "a")
        nodes.extend(started)
        nodes.extend(build_step_progress_triples(
            "urn:tg:exec:e1", "1", 5, 10, True,
        ))
        nodes.extend(build_step_completed_triples(
            "urn:tg:exec:e1", "1", 1000,
        ))
        nodes.extend(build_step_failed_triples(
            "urn:tg:exec:e1", "1", "err",
        ))
        return nodes

    def test_all_nodes_have_id(self):
        for node in self._all_nodes():
            assert "@id" in node, f"Missing @id: {node}"

    def test_all_nodes_have_type(self):
        for node in self._all_nodes():
            assert "@type" in node, f"Missing @type: {node}"
            assert isinstance(node["@type"], list)

    def test_all_values_are_lists(self):
        """JSON-LD expanded form: every predicate value is a list."""
        skip = {"@id", "@type"}
        for node in self._all_nodes():
            for key, value in node.items():
                if key in skip:
                    continue
                assert isinstance(value, list), \
                    f"{key} should be a list, got {type(value)}: {value}"

    def test_literal_values_have_at_value(self):
        """Every literal in a predicate list has @value."""
        skip = {"@id", "@type"}
        for node in self._all_nodes():
            for key, values in node.items():
                if key in skip:
                    continue
                for v in values:
                    assert "@value" in v or "@id" in v, \
                        f"Value in {key} has neither @value nor @id: {v}"
