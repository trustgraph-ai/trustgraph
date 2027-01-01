"""
Loads an execution policy rule from a Turtle file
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

CONFIG_TYPE = "execution-policy-rule"


def put_policy_rule(url, key, label, rule, token=None, workspace="default"):

    value = json.dumps({"label": label, "rule": rule})

    api = Api(url, token=token, workspace=workspace).config()
    api.put([ConfigValue(type=CONFIG_TYPE, key=key, value=value)])

    print(f"Policy rule set: {key}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-put-policy-rule",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Policy rule key (e.g. deny-gl-no-finance)",
    )

    parser.add_argument(
        "-l", "--label",
        default="",
        help="Human-readable label for the rule",
    )

    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "-f", "--file",
        help="Path to Turtle (.ttl) file containing the rule",
    )
    source.add_argument(
        "--stdin",
        action="store_true",
        help="Read Turtle rule from standard input",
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
            rule = sys.stdin.read()
        else:
            with open(args.file) as f:
                rule = f.read()

        put_policy_rule(
            url=args.api_url,
            key=args.key,
            label=args.label,
            rule=rule,
            token=args.token,
            workspace=args.workspace,
        )

    except Exception as e:
        print("Exception:", e, file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
