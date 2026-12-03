"""
Uses the MultiHop RAG service to answer a question (Part 1: single-hop execution).
"""

import argparse
import os
import sys
from trustgraph.api import (
    Api,
    ExplainabilityClient,
    RAGChunk,
    ProvenanceEvent,
    Question,
    Grounding,
    Exploration,
    Focus,
    Synthesis,
)

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")
default_collection = "default"
default_doc_limit = 0
default_fetch_limit = 0
default_max_hops = 0
default_total_doc_limit = 0

MAX_SUPPORTED_HOPS = 1


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"invalid integer value: {value!r}"
        ) from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError(
            f"value must be a non-negative integer, got {parsed}"
        )
    return parsed


def _max_hops_arg(value: str) -> int:
    parsed = _non_negative_int(value)
    if parsed > MAX_SUPPORTED_HOPS:
        raise argparse.ArgumentTypeError(
            f"max-hops={parsed} is not supported in Part 1 "
            f"(maximum supported value is {MAX_SUPPORTED_HOPS}; "
            "use 0 for the processor default)"
        )
    return parsed


def question_explainable(
    url,
    flow_id,
    question_text,
    collection,
    doc_limit=0,
    fetch_limit=0,
    max_hops=0,
    total_doc_limit=0,
    token=None,
    debug=False,
    show_usage=False,
    workspace="default",
):
    """Execute MultiHop RAG with explainability - shows provenance events inline."""
    api = Api(url=url, token=token, workspace=workspace)
    socket = api.socket()
    flow = socket.flow(flow_id)
    explain_client = ExplainabilityClient(flow, retry_delay=0.2, max_retries=10)

    try:
        last_chunk = None
        for item in flow.multihop_rag_explain(
            query=question_text,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
        ):
            if isinstance(item, RAGChunk):
                print(item.content, end="", flush=True)
                last_chunk = item

            elif isinstance(item, ProvenanceEvent):
                prov_id = item.explain_id
                explain_graph = item.explain_graph or "urn:graph:retrieval"

                entity = item.entity
                if entity is None:
                    entity = explain_client.fetch_entity(
                        prov_id,
                        graph=explain_graph,
                        collection=collection,
                    )

                if entity is None:
                    if debug:
                        print(
                            f"\n  [warning] Could not fetch entity: {prov_id}",
                            file=sys.stderr,
                        )
                    continue

                if isinstance(entity, Question):
                    print(f"\n  [question] {prov_id}", file=sys.stderr)
                    if entity.query:
                        print(f"    Query: {entity.query}", file=sys.stderr)
                    if entity.timestamp:
                        print(f"    Time: {entity.timestamp}", file=sys.stderr)

                elif isinstance(entity, Grounding):
                    print(f"\n  [grounding] {prov_id}", file=sys.stderr)
                    if entity.concepts:
                        for concept in entity.concepts:
                            print(f"    Concept: {concept}", file=sys.stderr)

                elif isinstance(entity, Exploration):
                    print(f"\n  [exploration] {prov_id}", file=sys.stderr)
                    if entity.chunk_count:
                        print(
                            f"    Chunks retrieved: {entity.chunk_count}",
                            file=sys.stderr,
                        )

                elif isinstance(entity, Focus):
                    print(f"\n  [focus] {prov_id}", file=sys.stderr)

                elif isinstance(entity, Synthesis):
                    print(f"\n  [synthesis] {prov_id}", file=sys.stderr)
                    if entity.document:
                        print(
                            f"    Document: {entity.document}",
                            file=sys.stderr,
                        )

                else:
                    if debug:
                        print(
                            f"\n  [unknown] {prov_id} (type: {entity.entity_type})",
                            file=sys.stderr,
                        )

        print()

        if show_usage and last_chunk:
            print(
                f"Input tokens: {last_chunk.in_token}  "
                f"Output tokens: {last_chunk.out_token}  "
                f"Model: {last_chunk.model}",
                file=sys.stderr,
            )

    finally:
        socket.close()


def question(
    url,
    flow_id,
    question_text,
    collection,
    doc_limit=0,
    fetch_limit=0,
    max_hops=0,
    total_doc_limit=0,
    streaming=True,
    token=None,
    explainable=False,
    debug=False,
    show_usage=False,
    workspace="default",
):
    if explainable:
        question_explainable(
            url=url,
            flow_id=flow_id,
            question_text=question_text,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
            token=token,
            debug=debug,
            show_usage=show_usage,
            workspace=workspace,
        )
        return

    api = Api(url=url, token=token, workspace=workspace)

    if streaming:
        socket = api.socket()
        flow = socket.flow(flow_id)

        try:
            response = flow.multihop_rag(
                query=question_text,
                collection=collection,
                doc_limit=doc_limit,
                fetch_limit=fetch_limit,
                max_hops=max_hops,
                total_doc_limit=total_doc_limit,
                streaming=True,
            )

            last_chunk = None
            for chunk in response:
                print(chunk.content, end="", flush=True)
                last_chunk = chunk
            print()

            if show_usage and last_chunk:
                print(
                    f"Input tokens: {last_chunk.in_token}  "
                    f"Output tokens: {last_chunk.out_token}  "
                    f"Model: {last_chunk.model}",
                    file=sys.stderr,
                )

        finally:
            socket.close()
    else:
        flow = api.flow().id(flow_id)
        result = flow.multihop_rag(
            query=question_text,
            collection=collection,
            doc_limit=doc_limit,
            fetch_limit=fetch_limit,
            max_hops=max_hops,
            total_doc_limit=total_doc_limit,
        )
        print(result.text)

        if show_usage:
            print(
                f"Input tokens: {result.in_token}  "
                f"Output tokens: {result.out_token}  "
                f"Model: {result.model}",
                file=sys.stderr,
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tg-invoke-multihop-rag",
        description=__doc__,
    )

    parser.add_argument(
        "-u", "--url",
        default=default_url,
        help=f"API URL (default: {default_url})",
    )

    parser.add_argument(
        "-t", "--token",
        default=default_token,
        help="Authentication token (default: $TRUSTGRAPH_TOKEN)",
    )

    parser.add_argument(
        "-w", "--workspace",
        default=default_workspace,
        help=f"Workspace (default: {default_workspace})",
    )

    parser.add_argument(
        "-f", "--flow-id",
        default="default",
        help="Flow ID (default: default)",
    )

    parser.add_argument(
        "-q", "--question", "--query",
        dest="question",
        required=True,
        help="Question to answer",
    )

    parser.add_argument(
        "-C", "--collection",
        default=default_collection,
        help=f"Collection ID (default: {default_collection})",
    )

    parser.add_argument(
        "-d", "--doc-limit",
        type=_non_negative_int,
        default=default_doc_limit,
        help="Documents selected into the prompt, capped by --total-doc-limit "
             "(or the processor's configured total-doc-limit) "
             "(default: 0, use processor configuration)",
    )

    parser.add_argument(
        "--fetch-limit",
        type=_non_negative_int,
        default=default_fetch_limit,
        help="Candidate documents fetched before reranking or hybrid RRF fusion "
             "(default: 0, derive from doc-limit)",
    )

    parser.add_argument(
        "--max-hops",
        type=_max_hops_arg,
        default=default_max_hops,
        help="Maximum retrieval hops; Part 1 supports 0 (processor default) or 1 "
             "(default: 0)",
    )

    parser.add_argument(
        "--total-doc-limit",
        type=_non_negative_int,
        default=default_total_doc_limit,
        help="Maximum total unique documents across retrieval; caps effective "
             "--doc-limit (default: 0, use processor configuration)",
    )

    parser.add_argument(
        "--no-streaming",
        action="store_true",
        help="Disable streaming (use non-streaming REST mode)",
    )

    parser.add_argument(
        "-x", "--explainable",
        action="store_true",
        help="Show provenance events: Question, Grounding, Exploration, Focus, Synthesis "
             "(implies streaming)",
    )

    parser.add_argument(
        "--debug",
        action="store_true",
        help="Show debug output for troubleshooting",
    )

    parser.add_argument(
        "--show-usage",
        action="store_true",
        help="Show token usage and model on stderr",
    )

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.question.strip():
        parser.error("question must be a non-empty string")

    try:
        question(
            url=args.url,
            flow_id=args.flow_id,
            question_text=args.question,
            collection=args.collection,
            doc_limit=args.doc_limit,
            fetch_limit=args.fetch_limit,
            max_hops=args.max_hops,
            total_doc_limit=args.total_doc_limit,
            streaming=not args.no_streaming,
            token=args.token,
            explainable=args.explainable,
            debug=args.debug,
            show_usage=args.show_usage,
            workspace=args.workspace,
        )
    except Exception as e:
        print(f"Exception: {e}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
