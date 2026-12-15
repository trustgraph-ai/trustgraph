from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from trustgraph.base import PromptResult

REFLECTION_PROMPT_ID: Final[str] = "multihop-reflect"

REFLECTION_STATUS_SUFFICIENT: Final[Literal["sufficient"]] = "sufficient"
REFLECTION_STATUS_FOLLOW_UP: Final[Literal["follow_up"]] = "follow_up"
VALID_REFLECTION_STATUSES: Final[tuple[Literal["sufficient"], Literal["follow_up"]]] = (
    REFLECTION_STATUS_SUFFICIENT,
    REFLECTION_STATUS_FOLLOW_UP,
)
_EXPECTED_REFLECTION_KEYS = frozenset({"status", "follow_up_queries"})
_MARKDOWN_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)

ReflectionStatus = Literal["sufficient", "follow_up"]

# Canonical strict-mode-compatible JSON Schema
# (see trustgraph.base.is_strict_mode_compatible):
# all properties are required, additionalProperties is False, and unsupported
# constraint keywords (e.g. minItems, maxItems, minLength) are intentionally
# omitted and enforced in Python below.
_REFLECTION_RESPONSE_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": [
                REFLECTION_STATUS_SUFFICIENT,
                REFLECTION_STATUS_FOLLOW_UP,
            ],
        },
        "follow_up_queries": {
            "type": "array",
            "items": {
                "type": "string",
            },
        },
    },
    "required": ["status", "follow_up_queries"],
    "additionalProperties": False,
}

if TYPE_CHECKING:
    REFLECTION_RESPONSE_SCHEMA: dict[str, Any]


def get_reflection_response_schema() -> dict[str, Any]:
    """Return a fresh defensive copy of the canonical reflection JSON Schema."""
    return copy.deepcopy(_REFLECTION_RESPONSE_SCHEMA)


def __getattr__(name: str) -> Any:
    if name == "REFLECTION_RESPONSE_SCHEMA":
        return get_reflection_response_schema()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"REFLECTION_RESPONSE_SCHEMA"})


@dataclass(frozen=True)
class ReflectionDecision:
    """Immutable, validated decision produced by a reflection prompt call."""

    status: ReflectionStatus
    follow_up_queries: tuple[str, ...] = ()


def _parse_json_text(text: Any) -> Any:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Reflection response text is empty")

    stripped = text.strip()
    fence_match = _MARKDOWN_JSON_FENCE_RE.fullmatch(stripped)
    if fence_match is not None:
        json_str = fence_match.group(1).strip()
        if not json_str:
            raise ValueError("Reflection response text is empty")
    else:
        json_str = stripped

    try:
        return json.loads(json_str)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Malformed reflection JSON response: {exc}"
        ) from exc


def _extract_reflection_payload(response: Any) -> dict[str, Any]:
    if isinstance(response, PromptResult):
        if response.response_type == "json":
            payload = response.object
        elif response.response_type == "text":
            payload = _parse_json_text(response.text)
        elif response.response_type == "jsonl":
            raise ValueError(
                "Reflection response must be a JSON object, got list"
            )
        else:
            raise ValueError(
                "Unsupported reflection response_type: "
                f"{response.response_type!r}"
            )
    elif isinstance(response, str):
        payload = _parse_json_text(response)
    elif isinstance(response, dict):
        payload = response
    else:
        raise ValueError(
            "Reflection response must be a PromptResult, JSON string, or "
            f"dict, got {type(response).__name__}"
        )

    if not isinstance(payload, dict):
        raise ValueError(
            "Reflection response must be a JSON object, "
            f"got {type(payload).__name__}"
        )

    return payload


def parse_reflection_response(
    response: PromptResult | dict[str, Any] | str,
) -> ReflectionDecision:
    """
    Parse and defensively validate a reflection response.

    Supports ``PromptResult`` objects with ``response_type="json"`` (reading
    ``result.object``) or ``response_type="text"`` (parsing JSON from
    ``result.text``), as well as raw JSON strings or dicts.
    """
    payload = _extract_reflection_payload(response)

    unexpected = set(payload.keys()) - _EXPECTED_REFLECTION_KEYS
    if unexpected:
        unexpected_keys = ", ".join(sorted(repr(k) for k in unexpected))
        raise ValueError(
            f"Reflection response contains unexpected properties: "
            f"{unexpected_keys}"
        )

    if "status" not in payload:
        raise ValueError("Reflection response missing required field 'status'")

    status = payload["status"]
    if not isinstance(status, str):
        raise ValueError(
            "Reflection response field 'status' must be a string, "
            f"got {type(status).__name__}"
        )
    if status not in VALID_REFLECTION_STATUSES:
        raise ValueError(
            f"Unsupported reflection status: {status!r}; "
            f"expected one of {VALID_REFLECTION_STATUSES}"
        )

    if "follow_up_queries" not in payload:
        raise ValueError(
            "Reflection response missing required field 'follow_up_queries'"
        )

    raw_queries = payload["follow_up_queries"]
    if not isinstance(raw_queries, list):
        raise ValueError(
            "Reflection response field 'follow_up_queries' must be a list, "
            f"got {type(raw_queries).__name__}"
        )

    deduped_queries: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_queries):
        if not isinstance(item, str):
            raise ValueError(
                f"Reflection follow_up_queries[{idx}] must be a string, "
                f"got {type(item).__name__}"
            )
        trimmed = item.strip()
        if not trimmed:
            raise ValueError(
                f"Reflection follow_up_queries[{idx}] must not be blank"
            )
        if trimmed not in seen:
            seen.add(trimmed)
            deduped_queries.append(trimmed)

    if status == REFLECTION_STATUS_SUFFICIENT:
        if deduped_queries:
            raise ValueError(
                "Reflection status 'sufficient' requires an empty "
                "'follow_up_queries' list"
            )
        return ReflectionDecision(
            status=REFLECTION_STATUS_SUFFICIENT,
            follow_up_queries=(),
        )

    if not deduped_queries:
        raise ValueError(
            "Reflection status 'follow_up' requires at least one "
            "follow-up query"
        )

    return ReflectionDecision(
        status=REFLECTION_STATUS_FOLLOW_UP,
        follow_up_queries=tuple(deduped_queries),
    )
