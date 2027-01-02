"""
Gets a remote action configuration by key
"""

import argparse
import sys
import json
import os

from trustgraph.api import Api
from trustgraph.api.types import ConfigKey

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

CONFIG_TYPE = "remote-action"


def get_remote_action(url, key, format_type, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()

    config_key = ConfigKey(type=CONFIG_TYPE, key=key)
    values = api.get([config_key])

    if not values:
        raise Exception(f"Remote action not found: {key}")

    val = values[0].value
    if isinstance(val, str):
        val = json.loads(val)

    if format_type == "json":
        print(json.dumps({"key": key, **val}, indent=2))
    else:
        print(f"Key:            {key}")
        print(f"Request topic:  {val.get('request-topic', '')}")
        print(f"Response topic: {val.get('response-topic', '')}")
        inputs = val.get("inputs", {})
        if inputs:
            print("Inputs:")
            for port, desc in inputs.items():
                print(f"  {port}: {desc.get('artifact-type', '')}")
        outputs = val.get("outputs", {})
        if outputs:
            print("Outputs:")
            for port, desc in outputs.items():
                print(f"  {port}: {desc.get('artifact-type', '')}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-get-remote-action",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Remote action key",
    )

    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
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
        get_remote_action(
            url=args.api_url,
            key=args.key,
            format_type=args.format,
            token=args.token,
            workspace=args.workspace,
        )

    except Exception as e:
        print("Exception:", e, file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
