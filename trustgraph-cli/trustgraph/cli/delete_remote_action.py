"""
Deletes a remote action configuration by key
"""

import argparse
import sys
import os

from trustgraph.api import Api
from trustgraph.api.types import ConfigKey

default_url = os.getenv("TRUSTGRAPH_URL", "http://localhost:8888/")
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

CONFIG_TYPE = "remote-action"


def delete_remote_action(url, key, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()
    api.delete([ConfigKey(type=CONFIG_TYPE, key=key)])

    print(f"Remote action deleted: {key}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-delete-remote-action",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Remote action key to delete",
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
        delete_remote_action(
            url=args.api_url,
            key=args.key,
            token=args.token,
            workspace=args.workspace,
        )

    except Exception as e:
        print("Exception:", e, file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
