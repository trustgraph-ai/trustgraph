"""
Gets a schema configuration by key, displaying fields in a table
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

CONFIG_TYPE = "schema"


def get_schema(url, key, format_type, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()

    config_key = ConfigKey(type=CONFIG_TYPE, key=key)
    values = api.get([config_key])

    if not values:
        raise Exception(f"Schema not found: {key}")

    val = values[0].value
    if isinstance(val, str):
        val = json.loads(val)

    if format_type == "json":
        print(json.dumps({"key": key, **val}, indent=2))
    else:
        print(f"Key:         {key}")
        print(f"Name:        {val.get('name', '')}")
        print(f"Description: {val.get('description', '')}")
        print()

        fields = val.get("fields", [])
        if fields:
            rows = []
            for f in fields:
                flags = []
                if f.get("primary_key"):
                    flags.append("PK")
                if f.get("required"):
                    flags.append("required")
                fk = f.get("foreign_key")
                if fk:
                    for table, col in fk.items():
                        flags.append(f"FK→{table}.{col}")
                rows.append((
                    f["name"],
                    f.get("type", ""),
                    ", ".join(flags),
                    f.get("description", ""),
                ))
            print(tabulate.tabulate(
                rows,
                headers=["Field", "Type", "Flags", "Description"],
                tablefmt="pretty",
                stralign="left",
            ))


def main():

    parser = argparse.ArgumentParser(
        prog="tg-get-schema",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Schema key",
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
        get_schema(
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
