"""
Loads a schema from a JSON file
"""

import argparse
import os
import sys

from trustgraph.api import Api
from trustgraph.api.types import ConfigValue

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

CONFIG_TYPE = "schema"


def put_schema(url, key, value, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()
    api.put([ConfigValue(type=CONFIG_TYPE, key=key, value=value)])

    print(f"Schema set: {key}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-put-schema",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Schema key (e.g. projects, general_ledger)",
    )

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "-f", "--file",
        help="Path to JSON schema file",
    )
    source.add_argument(
        "--stdin",
        action="store_true",
        help="Read schema JSON from standard input",
    )

    parser.add_argument(
        "-u", "--api-url",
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

    args = parser.parse_args()

    try:
        if args.stdin:
            value = sys.stdin.read()
        else:
            with open(args.file) as f:
                value = f.read()

        put_schema(
            url=args.api_url,
            key=args.key,
            value=value,
            token=args.token,
            workspace=args.workspace,
        )

    except Exception as e:
        print("Exception:", e, file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
