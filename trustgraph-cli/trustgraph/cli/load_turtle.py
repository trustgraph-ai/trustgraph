"""
Loads triples into the knowledge graph from Turtle files.
"""

import argparse
import os
import sys
import rdflib
from typing import Iterator

from trustgraph.api import Api, Triple
from trustgraph.api.types import Uri, Literal
from trustgraph.cli.turtle_stream import iter_turtle_triples
from trustgraph.cli.load_retry import (
    run_with_retries, DEFAULT_MAX_RETRIES, DEFAULT_RETRY_DELAY,
)
from trustgraph.log_level import LogLevel

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")
default_collection = 'default'

class Loader:

    def __init__(
            self,
            files,
            flow,
            collection,
            document_id,
            url=default_url,
            token=None, workspace="default",
    ):
        self.files = files
        self.flow = flow
        self.workspace = workspace
        self.collection = collection
        self.document_id = document_id
        self.url = url
        self.token = token
        # Number of files fully sent; run() starts after them, so a retry
        # does not send them again.
        self.completed = 0

    def load_triples_from_file(self, file) -> Iterator[Triple]:
        """Generator that yields Triple objects from a Turtle file.

        The file is parsed in pieces (see turtle_stream), so memory does
        not grow with the file size and the first triples are sent while
        the rest of the file is still being read.
        """

        for e in iter_turtle_triples(file):
            s_value = Uri(str(e[0]))
            p_value = Uri(str(e[1]))

            if isinstance(e[2], rdflib.term.Literal):
                o_value = Literal(
                    str(e[2]),
                    datatype=str(e[2].datatype) if e[2].datatype else None,
                    language=str(e[2].language) if e[2].language else None,
                )
            else:
                o_value = Uri(str(e[2]))

            yield Triple(s=s_value, p=p_value, o=o_value)

    def run(self):
        """Load triples using Python API.

        Files already sent by an earlier call are skipped.
        """

        api = Api(url=self.url, token=self.token, workspace=self.workspace)
        bulk = api.bulk()

        print("Loading triples...")
        if self.completed:
            print(f"  Skipping {self.completed} file(s) already loaded")

        for file in self.files[self.completed:]:
            print(f"  Processing {file}...")
            triples = self.load_triples_from_file(file)

            bulk.import_triples(
                flow=self.flow,
                triples=triples,
                metadata={
                    "id": self.document_id,
                    "metadata": [],
                    "collection": self.collection
                }
            )
            self.completed += 1

        print("Triples loaded.")

def main():

    parser = argparse.ArgumentParser(
        prog='tg-load-turtle',
        description=__doc__,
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

    parser.add_argument(
        '-i', '--document-id',
        required=True,
        help=f'Document ID)',
    )

    parser.add_argument(
        '-f', '--flow-id',
        default="default",
        help=f'Flow ID (default: default)'
    )

    parser.add_argument(
        '-C', '--collection',
        default=default_collection,
        help=f'Collection ID (default: {default_collection})'
    )

    parser.add_argument(
        '--max-retries',
        type=int,
        default=DEFAULT_MAX_RETRIES,
        help='Retries after a connection failure or timeout, counted '
             'since the last file that finished; other errors are not '
             f'retried (default: {DEFAULT_MAX_RETRIES})'
    )

    parser.add_argument(
        '--retry-delay',
        type=int,
        default=DEFAULT_RETRY_DELAY,
        help=f'Delay between retries in seconds '
             f'(default: {DEFAULT_RETRY_DELAY})'
    )

    parser.add_argument(
        'files', nargs='+',
        help=f'Turtle files to load'
    )

    args = parser.parse_args()

    loader = Loader(
        document_id=args.document_id,
        url=args.api_url,
        token=args.token,
        flow=args.flow_id,
        files=args.files,
        collection=args.collection,
        workspace=args.workspace,
    )

    try:
        run_with_retries(
            loader,
            max_retries=args.max_retries,
            retry_delay=args.retry_delay,
        )
    except Exception as e:
        print(f"Error: {e}", flush=True)
        sys.exit(1)

    print("File loaded.")

if __name__ == "__main__":
    main()
