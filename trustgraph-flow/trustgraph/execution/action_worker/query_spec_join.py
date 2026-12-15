
import copy
import json
import logging
import time

from . common import BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)


def collect_schemas(spec):
    if spec.get("type") == "select":
        schema = spec.get("schema")
        if schema:
            return [schema]
        return []
    elif spec.get("type") == "join":
        return collect_schemas(spec["left"]) + collect_schemas(spec["right"])
    return []


def find_join_keys(left_schemas, right_schemas):
    for left_schema in left_schemas:
        left_table = left_schema.get("name", "")
        for right_schema in right_schemas:
            right_table = right_schema.get("name", "")

            for field in left_schema.get("fields", []):
                fk = field.get("foreign_key", {})
                if right_table in fk:
                    return (
                        left_table, field["name"],
                        right_table, fk[right_table],
                    )

            for field in right_schema.get("fields", []):
                fk = field.get("foreign_key", {})
                if left_table in fk:
                    return (
                        left_table, fk[left_table],
                        right_table, field["name"],
                    )

    return None, None, None, None


def ensure_column(spec, table_name, column_name):
    if spec.get("type") == "select":
        schema = spec.get("schema", {})
        if schema.get("name") == table_name:
            if column_name not in spec.get("columns", []):
                spec = copy.copy(spec)
                spec["columns"] = list(spec["columns"]) + [column_name]
            return spec
    elif spec.get("type") == "join":
        new_left = ensure_column(spec["left"], table_name, column_name)
        new_right = ensure_column(spec["right"], table_name, column_name)
        if new_left is not spec["left"] or new_right is not spec["right"]:
            spec = copy.copy(spec)
            spec["left"] = new_left
            spec["right"] = new_right
        return spec
    return spec


class QuerySpecJoinHandler(BufferingActionHandler):

    inputs = {
        "left": {"artifact-type": "QuerySpecArtifact"},
        "right": {"artifact-type": "QuerySpecArtifact"},
    }
    outputs = {
        "query-spec": {"artifact-type": "QuerySpecArtifact"},
    }

    async def process(self, invocation, inputs):

        if "left" not in inputs:
            raise HandlerError(
                "query-spec-join requires a 'left' input"
            )
        if "right" not in inputs:
            raise HandlerError(
                "query-spec-join requires a 'right' input"
            )

        left = inputs["left"][0]
        right = inputs["right"][0]

        left_schemas = collect_schemas(left)
        right_schemas = collect_schemas(right)

        if not left_schemas or not right_schemas:
            raise HandlerError(
                "Both query specs must have embedded schemas "
                "for join key discovery"
            )

        left_table, left_col, right_table, right_col = find_join_keys(
            left_schemas, right_schemas,
        )

        if left_col is None:
            left_names = [s.get("name") for s in left_schemas]
            right_names = [s.get("name") for s in right_schemas]
            raise HandlerError(
                f"No foreign key relationship found between "
                f"{left_names} and {right_names}"
            )

        left = ensure_column(left, left_table, left_col)
        right = ensure_column(right, right_table, right_col)

        logger.info(
            f"Query spec join: "
            f"{left_table}.{left_col} = {right_table}.{right_col}"
        )

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        joined_spec = {
            "version": "1",
            "type": "join",
            "left": left,
            "right": right,
            "on": [
                {
                    "left_column": left_col,
                    "right_column": right_col,
                }
            ],
        }

        cap = invocation.explain_text_limit

        def _cap(text):
            if len(text) <= cap:
                return text
            return text[:cap] + f"... [{len(text)} chars]"

        left_json = json.dumps(inputs["left"][0], indent=2)
        right_json = json.dumps(inputs["right"][0], indent=2)
        joined_json = json.dumps(joined_spec, indent=2)

        node = {
            "@id": base_uri + "/query-spec-join",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/QuerySpecJoin",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Query Spec Join"},
            ],
            "https://trustgraph.ai/ns/leftTable": [
                {"@value": left_table},
            ],
            "https://trustgraph.ai/ns/leftColumn": [
                {"@value": left_col},
            ],
            "https://trustgraph.ai/ns/rightTable": [
                {"@value": right_table},
            ],
            "https://trustgraph.ai/ns/rightColumn": [
                {"@value": right_col},
            ],
            "https://trustgraph.ai/ns/leftSpec": [
                {"@value": _cap(left_json)},
            ],
            "https://trustgraph.ai/ns/rightSpec": [
                {"@value": _cap(right_json)},
            ],
            "https://trustgraph.ai/ns/joinedSpec": [
                {"@value": _cap(joined_json)},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {"query-spec": joined_spec}
