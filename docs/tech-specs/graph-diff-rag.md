---
layout: default
title: "Graph Diff RAG Service"
parent: "Tech Specs"
---

# Graph Diff RAG Service

## Overview

A RAG service that explains what changed between two graph versions.
Takes a version pair and a question, retrieves the diff (added/removed
triples), optionally re-ranks for relevance, and synthesises an LLM
summary.

Use cases:

1. **Changelog** — "what changed between v3 and v5?"
2. **Focused audit** — "did any compliance-related entities change?"
3. **Impact analysis** — "what was removed since the last release?"

## Technical Design

### Pipeline

```
question + v1 + v2
    │
    ▼
┌──────────┐
│  Diff    │  TriplesClient.diff(named_graph, v1, v2)
│  Fetch   │  → {added: [...], removed: [...]}
└────┬─────┘
     │
     ▼
┌──────────┐
│ Re-rank  │  Optional: when question != default.
│ (triple) │  Rank individual triples by relevance to question.
└────┬─────┘  Apply triple limit to bound LLM context.
     │
     ▼
┌──────────┐
│ Format   │  Two sections: "Added triples", "Removed triples".
│ Context  │  Each triple rendered as "subject predicate object".
└────┬─────┘
     │
     ▼
┌──────────┐
│ LLM      │  Prompt with question + formatted diff context.
│ Synthesis│  Streaming output.
└──────────┘
```

### Schema

```python
@dataclass
class GraphDiffRagQuery:
    query: str = ""                 # Default: "What changed?"
    collection: str = ""
    named_graph: str = ""
    v1: str = ""                    # Version A (number or label)
    v2: str = ""                    # Version B (number or label)
    triple_limit: int = 0           # Max triples per side (0 = no limit)
    streaming: bool = False

@dataclass
class GraphDiffRagResponse:
    error: Error | None = None
    response: str | None = ""
    added_count: int = 0            # Triples added between v1→v2
    removed_count: int = 0          # Triples removed between v1→v2
    end_of_stream: bool = False
    end_of_session: bool = False
    message_type: str = ""          # "chunk" | "end"
    in_token: int | None = None
    out_token: int | None = None
    model: str | None = None
```

### Diff Retrieval

The service calls `TriplesClient.diff()` — a new method that sends a
`TriplesQueryRequest` with `operation="diff"`, `v1`, `v2`, and
`named_graph`.  Returns `{"added": [...], "removed": [...]}` where
each entry is a wire-format triple dict.

### Re-ranking

When the query is a focused question (not the default "what changed?"),
the service re-ranks triples by relevance:

- Render each triple as text: `"subject predicate object"`
- Score against the question using the reranker client
- Keep the top N per side (governed by `triple_limit`)

When no reranker is available or the query is the default, all triples
pass through (up to `triple_limit` if set).

### Context Formatting

The diff is formatted as two labelled sections for the LLM prompt:

```
Added triples (N):
  subject1 predicate1 object1
  subject2 predicate2 object2

Removed triples (M):
  subject3 predicate3 object3
```

### Traversal Limits

- `triple_limit` bounds the number of triples per side sent to the
  LLM.  Large diffs are truncated after re-ranking (or arbitrarily
  if no reranker).
- The diff fetch itself is bounded by what the triples service returns.

## Components

| Component | Location |
|---|---|
| Schema | `trustgraph-base/trustgraph/schema/retrieval.py` |
| Translator | `trustgraph-base/trustgraph/messaging/translators/retrieval.py` |
| TriplesClient.diff() | `trustgraph-base/trustgraph/base/triples_client.py` |
| Service | `trustgraph-flow/trustgraph/retrieval/graph_diff_rag/` |
| CLI | `trustgraph-cli/trustgraph/cli/invoke_graph_diff_rag.py` |
| Socket API | `trustgraph-base/trustgraph/api/socket_client.py` |
| REST API | `trustgraph-base/trustgraph/api/flow.py` |

## CLI

```
tg-invoke-graph-diff-rag \
    -g urn:graph:source \
    --v1 3 --v2 5 \
    -q "What compliance-related changes were made?"
```

Flags: `-g` named graph, `--v1`/`--v2` versions, `-q` question
(default: "What changed?"), `--triple-limit`, standard API/auth flags.

## Open Questions

- Label-to-version resolution: should the service resolve labels
  itself, or require numeric versions?  Leaning toward accepting
  both (consistent with other version-aware services).
- Whether to include entity labels alongside IRIs in the formatted
  context (lookup cost vs. readability for the LLM).
