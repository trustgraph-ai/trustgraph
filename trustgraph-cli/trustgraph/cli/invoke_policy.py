"""
Invoke the policy engine with a plan or step.
Displays the policy attestation result.
User context is supplied by the auth token, not by CLI flags.
Use tg-mint-token to create a token with the desired user context.
"""

import argparse
import json
import os
import sys
from trustgraph.api import Api

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")


def main():

    parser = argparse.ArgumentParser(
        prog='tg-invoke-policy',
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
        '-r', '--run-id',
        default="run-cli",
        help='Run ID (default: run-cli)',
    )

    parser.add_argument(
        '-s', '--step-id',
        default="step-cli",
        help='Step ID (default: step-cli)',
    )

    parser.add_argument(
        '-e', '--evaluation-type',
        default="step-egress",
        choices=[
            "plan-preflight", "step-ingress",
            "step-egress", "artifact-egress",
        ],
        help='Evaluation type (default: step-egress)',
    )

    parser.add_argument(
        '-j', '--json',
        action='store_true',
        help='Output as JSON',
    )

    parser.add_argument(
        '--plan',
        default=None,
        help='Path to JSON plan file (for plan-preflight)',
    )

    parser.add_argument(
        '--step',
        default=None,
        help='Path to JSON step file (for step-ingress)',
    )

    args = parser.parse_args()

    plan = None
    step = None

    if args.plan:
        with open(args.plan) as f:
            plan = json.load(f)
    if args.step:
        with open(args.step) as f:
            step = json.load(f)

    if not plan and not step:
        if sys.stdin.isatty():
            print(
                "No --plan or --step given. "
                "Enter JSON for the evaluation type "
                f"({args.evaluation_type}) (Ctrl-D to finish):",
                file=sys.stderr,
            )
        data = json.loads(sys.stdin.read())
        if args.evaluation_type == "plan-preflight":
            plan = data
        else:
            step = data

    try:

        api = Api(
            url=args.url, token=args.token, workspace=args.workspace,
        )
        socket = api.socket()

        try:
            payload = {
                "run-id": args.run_id,
                "step-id": args.step_id,
                "evaluation-type": args.evaluation_type,
            }
            if plan:
                payload["plan"] = plan
            if step:
                payload["step"] = step

            result = socket._send_request_sync(
                "policy", args.flow_id,
                payload,
            )
        finally:
            socket.close()

        if result.get("error"):
            err = result["error"]
            print(
                f"Error: [{err.get('type', '?')}] {err.get('message', '?')}",
                file=sys.stderr,
            )
            sys.exit(1)

        if args.json:
            print(json.dumps(result, indent=2))
        else:
            verdict = result.get("verdict", "?")
            disclosure = result.get("disclosure", "?")
            boundary = result.get("boundary-failure", False)
            matched = result.get("matched-rules", [])
            message = result.get("message", "")
            directives = result.get("redaction-directives", [])

            print(f"Verdict:          {verdict}")
            print(f"Disclosure:       {disclosure}")
            print(f"Boundary failure: {boundary}")

            if matched:
                print(f"Matched rules:    {', '.join(matched)}")

            if message:
                print(f"Message:          {message}")

            if directives:
                print(f"\nRedaction directives ({len(directives)}):")
                for d in directives:
                    print(
                        f"  [{d.get('method', '?')}] "
                        f"{d.get('field', '?')}"
                    )
                    if d.get("message"):
                        print(f"    {d['message']}")

    except Exception as e:
        print("Exception:", e, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
