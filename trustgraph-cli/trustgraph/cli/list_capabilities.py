"""
Lists configured planner capabilities
"""

import argparse
import json
import os

import tabulate

from trustgraph.api import Api
from trustgraph.api.types import ConfigKey

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

CONFIG_TYPE = "planner-capability"


def format_ports(ports):
    return ", ".join(
        f"{p['port']} ({p['artifact_type']})"
        for p in ports
    )


def list_capabilities(url, format_type, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()
    keys = api.list(CONFIG_TYPE)

    if not keys:
        if format_type == "json":
            print("[]")
        else:
            print("No capabilities configured")
        return

    config_keys = [
        ConfigKey(type=CONFIG_TYPE, key=k) for k in keys
    ]
    values = api.get(config_keys)

    rows = []
    for k, v in zip(keys, values):
        val = json.loads(v.value) if isinstance(v.value, str) else v.value
        action = val.get("action", "")
        inputs = format_ports(val.get("inputs", []))
        outputs = format_ports(val.get("outputs", []))
        rows.append((k, action, inputs, outputs))

    if format_type == "json":
        items = []
        for k, v in zip(keys, values):
            val = json.loads(v.value) if isinstance(v.value, str) else v.value
            items.append({"key": k, **val})
        print(json.dumps(items, indent=2))
    else:
        print(tabulate.tabulate(
            rows,
            headers=["Key", "Action", "Inputs", "Outputs"],
            tablefmt="pretty",
            stralign="left",
        ))


def main():

    parser = argparse.ArgumentParser(
        prog="tg-list-capabilities",
        description=__doc__,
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
        list_capabilities(
            url=args.api_url,
            format_type=args.format,
            token=args.token,
            workspace=args.workspace,
        )

    except Exception as e:
        print("Exception:", e, flush=True)


if __name__ == "__main__":
    main()
