"""
Gets a planner capability configuration by key
"""

import argparse
import sys
import json
import os

import tabulate

from trustgraph.api import Api
from trustgraph.api.types import ConfigKey

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

CONFIG_TYPE = "planner-capability"


def get_capability(url, key, format_type, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()

    config_key = ConfigKey(type=CONFIG_TYPE, key=key)
    values = api.get([config_key])

    if not values:
        raise Exception(f"Capability not found: {key}")

    val = values[0].value
    if isinstance(val, str):
        val = json.loads(val)

    if format_type == "json":
        print(json.dumps({"key": key, **val}, indent=2))
    else:
        print(f"Key:         {key}")
        print(f"Name:        {val.get('name', '')}")
        print(f"Action:      {val.get('action', '')}")
        cap_type = val.get("type", "")
        if cap_type:
            print(f"Type:        {cap_type}")
        print(f"Description: {val.get('description', '')}")

        inputs = val.get("inputs", [])
        if inputs:
            print()
            print("Inputs:")
            rows = [
                (p["port"], p["artifact_type"],
                 "optional" if p.get("optional") else "required")
                for p in inputs
            ]
            print(tabulate.tabulate(
                rows,
                headers=["Port", "Artifact Type", ""],
                tablefmt="pretty",
                stralign="left",
            ))

        outputs = val.get("outputs", [])
        if outputs:
            print()
            print("Outputs:")
            rows = [(p["port"], p["artifact_type"]) for p in outputs]
            print(tabulate.tabulate(
                rows,
                headers=["Port", "Artifact Type"],
                tablefmt="pretty",
                stralign="left",
            ))

        fixed = val.get("fixed-params", {})
        if fixed:
            print()
            print("Fixed params:")
            for k, v in fixed.items():
                print(f"  {k}: {v}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-get-capability",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Capability key",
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
        get_capability(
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
