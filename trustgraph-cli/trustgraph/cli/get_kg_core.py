"""
Uses the knowledge service to fetch a knowledge core which is saved
to a local file in msgpack format.
"""

import argparse
import os
import sys
import msgpack

from trustgraph.api import Api

from trustgraph.cli._core_download import CoreFetchError, write_core

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

def write_triple(f, data):
    msg = (
        "t",
        {
            "m": {
                "i": data["metadata"]["id"],
                "m": data["metadata"]["root"],
                "c": data["metadata"]["collection"],
            },
            "t": data["triples"],
        }
    )
    f.write(msgpack.packb(msg, use_bin_type=True))

def write_ge(f, data):
    msg = (
        "ge",
        {
            "m": {
                "i": data["metadata"]["id"],
                "m": data["metadata"]["root"],
                "c": data["metadata"]["collection"],
            },
            "e": [
                {
                    "e": ent["entity"],
                    "v": ent["vector"],
                }
                for ent in data["entities"]
            ]
        }
    )
    f.write(msgpack.packb(msg, use_bin_type=True))

def write_library_metadata(f, data):
    msg = (
        "lm",
        {
            "i": data["id"],
            "k": data.get("kind", ""),
            "t": data.get("title", ""),
            "p": data.get("parent-id", ""),
            "d": data.get("document-type", ""),
            "c": data.get("comments", ""),
            "g": data.get("tags", []),
        }
    )
    f.write(msgpack.packb(msg, use_bin_type=True))

def write_library_blob(f, data):
    msg = (
        "lb",
        {
            "i": data["id"],
            "d": data.get("data", b""),
        }
    )
    f.write(msgpack.packb(msg, use_bin_type=True))

def fetch(url, workspace, id, output, token=None):

    api = Api(url=url, token=token, workspace=workspace)
    socket = api.socket()

    try:
        counts = write_core(
            output,
            socket.get_kg_core(id),
            {
                "triples": write_triple,
                "graph-embeddings": write_ge,
                "library-metadata": write_library_metadata,
                "library-blob": write_library_blob,
            },
        )

        print(
            f"Got: {counts['triples']} triple, "
            f"{counts['graph-embeddings']} GE, "
            f"{counts['library-metadata']} library metadata, "
            f"{counts['library-blob']} library blob messages."
        )

    finally:
        socket.close()

def main():

    parser = argparse.ArgumentParser(
        prog='tg-get-kg-core',
        description=__doc__,
    )

    parser.add_argument(
        '-u', '--url',
        default=default_url,
        help=f'API URL (default: {default_url})',
    )

    parser.add_argument(
        '-w', '--workspace',
        default=default_workspace,
        help=f'Workspace (default: {default_workspace})',
    )

    parser.add_argument(
        '--id', '--identifier',
        required=True,
        help=f'Knowledge core ID',
    )

    parser.add_argument(
        '-o', '--output',
        required=True,
        help=f'Output file'
    )

    parser.add_argument(
        '-t', '--token',
        default=default_token,
        help='Authentication token (default: $TRUSTGRAPH_TOKEN)',
    )

    args = parser.parse_args()

    try:

        fetch(
            url=args.url,
            workspace=args.workspace,
            id=args.id,
            output=args.output,
            token=args.token,
        )

    except CoreFetchError as e:

        print(f"Error: {e}", flush=True)
        sys.exit(1)

    except Exception as e:

        print("Exception:", e, flush=True)
        sys.exit(1)

if __name__ == "__main__":
    main()
