"""
Configures a remote action service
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

CONFIG_TYPE = "remote-action"


def parse_port(spec):
    parts = spec.split(":", 1)
    if len(parts) != 2:
        raise ValueError(
            f"Invalid port spec '{spec}'. "
            f"Expected NAME:ARTIFACT_TYPE (e.g. query:QuerySpecArtifact)"
        )
    return parts[0], {"artifact-type": parts[1]}


def put_remote_action(url, key, request_topic, response_topic,
                      inputs, outputs, token=None, workspace="default"):

    value = {
        "request-topic": request_topic,
        "response-topic": response_topic,
    }
    if inputs:
        value["inputs"] = dict(parse_port(s) for s in inputs)
    if outputs:
        value["outputs"] = dict(parse_port(s) for s in outputs)

    api = Api(url, token=token, workspace=workspace).config()
    api.put([ConfigValue(
        type=CONFIG_TYPE, key=key, value=json.dumps(value),
    )])

    print(f"Remote action set: {key}")


def main():

    parser = argparse.ArgumentParser(
        prog="tg-put-remote-action",
        description=__doc__,
    )

    parser.add_argument(
        "key",
        help="Remote action key (e.g. erp-finance)",
    )

    parser.add_argument(
        "--request-topic",
        required=True,
        help="Request topic (e.g. request:tg:demo-erp)",
    )

    parser.add_argument(
        "--response-topic",
        required=True,
        help="Response topic (e.g. response:tg:demo-erp)",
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
        put_remote_action(
            url=args.api_url,
            key=args.key,
            request_topic=args.request_topic,
            response_topic=args.response_topic,
            inputs=args.inputs,
            outputs=args.outputs,
            token=args.token,
            workspace=args.workspace,
        )

    except Exception as e:
        print("Exception:", e, file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
