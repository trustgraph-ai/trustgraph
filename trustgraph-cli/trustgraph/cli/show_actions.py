"""
Displays the registered action handlers in the action worker,
including their input/output port definitions.
"""

import argparse
import json
import os
import sys
from trustgraph.api import Api

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")


def _send_action_meta(socket, flow_id, operation, params=None):

    body = {
        "run-id": "",
        "step-id": "",
        "capability": "",
        "operation": operation,
    }
    if params:
        body["params"] = params

    for chunk in socket._send_request_sync(
        "action", flow_id, body, streaming_raw=True,
    ):
        if chunk.get("error"):
            err = chunk["error"]
            print(
                f"Error: [{err.get('type', '?')}] "
                f"{err.get('message', '?')}",
                file=sys.stderr,
            )
            sys.exit(1)

        return chunk.get("artifacts", {})

    return {}


def _format_port(name, spec):
    artifact_type = spec.get("artifact-type", "?")
    if isinstance(artifact_type, list):
        artifact_type = " | ".join(artifact_type)
    optional = spec.get("optional", False)
    suffix = " (optional)" if optional else ""
    return f"  {name}: {artifact_type}{suffix}"


def show_actions(url, token, workspace, flow_id, action_name, as_json):

    api = Api(url, token=token, workspace=workspace)
    socket = api.socket()

    try:

        if action_name:
            result = _send_action_meta(
                socket, flow_id, "describe",
                params={"action": action_name},
            )
            actions = [result]
        else:
            result = _send_action_meta(
                socket, flow_id, "describe",
            )
            actions = result.get("actions", [])

        if as_json:
            print(json.dumps(
                actions if not action_name else actions[0],
                indent=2,
            ))
            return

        for entry in actions:
            name = entry.get("action", "?")
            inputs = entry.get("inputs", {})
            outputs = entry.get("outputs", {})

            print(f"\n{name}")
            print("=" * len(name))

            if inputs:
                print("  Inputs:")
                for port_name, spec in inputs.items():
                    print(f"  {_format_port(port_name, spec)}")

            if outputs:
                print("  Outputs:")
                for port_name, spec in outputs.items():
                    print(f"  {_format_port(port_name, spec)}")

        print()

    finally:
        socket.close()


def main():

    parser = argparse.ArgumentParser(
        prog='tg-show-actions',
        description=__doc__,
    )

    parser.add_argument(
        '-u', '--url',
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

    parser.add_argument(
        '-f', '--flow-id',
        default="default",
        help='Flow ID (default: default)',
    )

    parser.add_argument(
        '-j', '--json',
        action='store_true',
        help='Output as JSON',
    )

    parser.add_argument(
        'action',
        nargs='?',
        default=None,
        help='Action name to describe (omit for all)',
    )

    args = parser.parse_args()

    try:
        show_actions(
            url=args.url,
            token=args.token,
            workspace=args.workspace,
            flow_id=args.flow_id,
            action_name=args.action,
            as_json=args.json,
        )
    except Exception as e:
        print("Exception:", e, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
