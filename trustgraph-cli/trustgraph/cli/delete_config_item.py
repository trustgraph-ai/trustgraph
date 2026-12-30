"""
Deletes a configuration item
"""

import argparse
import sys
import os
from trustgraph.api import Api
from trustgraph.api.types import ConfigKey

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")

def delete_config_item(url, config_type, key, token=None, workspace="default"):

    api = Api(url, token=token, workspace=workspace).config()

    config_key = ConfigKey(type=config_type, key=key)
    api.delete([config_key])

    print(f"Configuration item deleted: {config_type}/{key}")

def main():

    parser = argparse.ArgumentParser(
        prog='tg-delete-config-item',
        description=__doc__,
    )

    parser.add_argument(
        '--type',
        required=True,
        help='Configuration type',
    )

    parser.add_argument(
        '--key',
        required=True,
        help='Configuration key',
    )

    parser.add_argument(
        '-u', '--api-url',
        default=default_url,
        help=f'API URL (default: {default_url})',
    )

    parser.add_argument(
        '-t', '--token',
        default=default_token,
        help='Authentication token (default: $TRUSTGRAPH_TOKEN)',
    )

    parser.add_argument(
        '-w', '--workspace',
        default=default_workspace,
        help=f'Workspace (default: {default_workspace})',
    )

    args = parser.parse_args()

    try:

        delete_config_item(
            url=args.api_url,
            config_type=args.type,
            key=args.key,
            token=args.token,

            workspace=args.workspace,
        )

    except Exception as e:

        print("Exception:", e, file=sys.stderr, flush=True)
        sys.exit(1)

if __name__ == "__main__":
    main()