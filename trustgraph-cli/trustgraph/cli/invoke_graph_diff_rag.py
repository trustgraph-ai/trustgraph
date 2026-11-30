"""
Uses the Graph Diff RAG service to explain changes between two graph versions.
"""

import argparse
import os
import sys
from trustgraph.api import Api, RAGChunk

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")
default_collection = 'default'


def question(
        url, flow_id, query, named_graph, v1, v2,
        collection, triple_limit=0,
        streaming=True, token=None, show_usage=False,
        workspace="default",
):

    api = Api(url=url, token=token, workspace=workspace)

    if streaming:
        socket = api.socket()
        flow = socket.flow(flow_id)

        try:
            response = flow.graph_diff_rag(
                query=query,
                named_graph=named_graph,
                v1=v1,
                v2=v2,
                collection=collection,
                triple_limit=triple_limit,
                streaming=True,
            )

            last_chunk = None
            for chunk in response:
                print(chunk.content, end="", flush=True)
                last_chunk = chunk
            print()

            if show_usage and last_chunk:
                if last_chunk.in_token is not None:
                    print(
                        f"Tokens: in={last_chunk.in_token} "
                        f"out={last_chunk.out_token}",
                        file=sys.stderr,
                    )
                if last_chunk.model:
                    print(
                        f"Model: {last_chunk.model}",
                        file=sys.stderr,
                    )

        finally:
            socket.close()

    else:
        flow = api.flow().id(flow_id)

        result = flow.graph_diff_rag(
            query=query,
            named_graph=named_graph,
            v1=v1,
            v2=v2,
            collection=collection,
            triple_limit=triple_limit,
        )

        print(result.text)

        if show_usage:
            if result.in_token is not None:
                print(
                    f"Tokens: in={result.in_token} out={result.out_token}",
                    file=sys.stderr,
                )
            if result.model:
                print(f"Model: {result.model}", file=sys.stderr)


def main():

    parser = argparse.ArgumentParser(
        prog='tg-invoke-graph-diff-rag',
        description=__doc__,
    )

    parser.add_argument(
        '-u', '--api-url',
        default=default_url,
        help=f'API URL (default: {default_url})',
    )

    parser.add_argument(
        '-t', '--token',
        default=default_token,
        help='Auth token (default: $TRUSTGRAPH_TOKEN)',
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
        '-C', '--collection',
        default=default_collection,
        help=f'Collection (default: {default_collection})',
    )

    parser.add_argument(
        '-g', '--named-graph',
        required=True,
        help='Named graph IRI',
    )

    parser.add_argument(
        '--v1',
        required=True,
        help='First version (older)',
    )

    parser.add_argument(
        '--v2',
        required=True,
        help='Second version (newer)',
    )

    parser.add_argument(
        '-q', '--query',
        default='What changed?',
        help='Question about the changes (default: "What changed?")',
    )

    parser.add_argument(
        '--triple-limit',
        type=int,
        default=0,
        help='Max triples per side sent to the LLM (0 = service default)',
    )

    parser.add_argument(
        '--no-streaming',
        action='store_true',
        help='Disable streaming output',
    )

    parser.add_argument(
        '--show-usage',
        action='store_true',
        help='Show token usage after response',
    )

    args = parser.parse_args()

    question(
        url=args.api_url,
        flow_id=args.flow_id,
        query=args.query,
        named_graph=args.named_graph,
        v1=args.v1,
        v2=args.v2,
        collection=args.collection,
        triple_limit=args.triple_limit,
        streaming=not args.no_streaming,
        token=args.token,
        show_usage=args.show_usage,
        workspace=args.workspace,
    )


if __name__ == "__main__":
    main()
