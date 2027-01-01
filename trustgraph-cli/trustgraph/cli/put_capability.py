"""
Configures a planner capability
"""

import argparse
import json
import os
import sys

from trustgraph.api import Api
from trustgraph.api.types import ConfigValue

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

CONFIG_TYPE = "planner-capability"


def parse_port(spec):
    parts = spec.split(":", 1)
    if len(parts) != 2:
        raise ValueError(
            f"Invalid port spec '{spec}'. "
            f"Expected NAME:ARTIFACT_TYPE (e.g. query:QuerySpecArtifact)"
        )
    return {"port": parts[0], "artifact_type": parts[1]}


def put_capability(url, key, value, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()
    api.put([ConfigValue(type=CONFIG_TYPE, key=key, value=value)])

    print(f"Capability set: {key}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-put-capability",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Capability key (e.g. erp-finance-query)",
    )

    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "-f", "--file",
        help="Path to JSON capability file",
    )
    source.add_argument(
        "--stdin",
        action="store_true",
        help="Read capability JSON from standard input",
    )

    parser.add_argument(
        "--action",
        help="Action name (e.g. erp-finance)",
    )

    parser.add_argument(
        "-d", "--description",
        default="",
        help="Capability description",
    )

    parser.add_argument(
        "--type",
        dest="cap_type",
        help="Capability type (e.g. adapter)",
    )

    parser.add_argument(
        "-i", "--input",
        action="append",
        dest="inputs",
        metavar="NAME:TYPE",
        help="Input port (e.g. query:QuerySpecArtifact). Repeatable.",
    )

    parser.add_argument(
        "-o", "--output",
        action="append",
        dest="outputs",
        metavar="NAME:TYPE",
        help="Output port (e.g. results:TabularArtifact). Repeatable.",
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
        if args.file:
            with open(args.file) as f:
                value = f.read()
        elif args.stdin:
            value = sys.stdin.read()
        else:
            if not args.action:
                parser.error(
                    "Either --file/--stdin or --action with ports is required"
                )
            cap = {
                "name": args.key,
                "action": args.action,
                "description": args.description,
            }
            if args.cap_type:
                cap["type"] = args.cap_type
            if args.inputs:
                cap["inputs"] = [parse_port(s) for s in args.inputs]
            if args.outputs:
                cap["outputs"] = [parse_port(s) for s in args.outputs]
            value = json.dumps(cap)

        put_capability(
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
