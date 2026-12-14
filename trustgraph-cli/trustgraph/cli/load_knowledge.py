"""
Loads triples and entity contexts into the knowledge graph.
"""

import argparse
import os
import sys
import rdflib
from typing import Iterator, Tuple

from trustgraph.api import Api, Triple
from trustgraph.api.types import Uri, Literal
from trustgraph.log_level import LogLevel
from trustgraph.cli.entity_contexts import (
    extract_entity_contexts, DEFAULT_CONTEXT_PREDICATES,
)
from trustgraph.cli.load_retry import (
    run_with_retries, DEFAULT_MAX_RETRIES, DEFAULT_RETRY_DELAY,
)

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")
default_collection = 'default'

class KnowledgeLoader:

    def __init__(
            self,
            files,
            flow,
            collection,
            document_id,
            url=default_url,
            token=None, workspace="default",
            graph="",
            format="turtle",
            context_predicates=None,
    ):
        self.files = files
        self.flow = flow
        self.collection = collection
        self.document_id = document_id
        self.url = url
        self.token = token
        self.workspace = workspace
        self.graph = graph
        self.format = format
        self.context_predicates = context_predicates
        # The load is a list of steps (see steps()). completed is the number
        # of steps fully sent; run() starts after them, so a retry does not
        # send them again.
        self.completed = 0
        self.total_triples = 0
        self.total_contexts = 0

    def _make_triple(self, s, p, o, graph=""):
        s_value = Uri(str(s))
        p_value = Uri(str(p))

        if isinstance(o, rdflib.term.Literal):
            o_value = Literal(
                str(o),
                datatype=str(o.datatype) if o.datatype else None,
                language=str(o.language) if o.language else None,
            )
        else:
            o_value = Uri(str(o))

        return Triple(s=s_value, p=p_value, o=o_value, g=graph)

    def load_triples_from_file(self, file) -> Iterator[Triple]:
        """Generator that yields Triple objects from a data file."""

        if self.format == "trig":
            ds = rdflib.Dataset()
            ds.parse(file, format="trig")
            for s, p, o, g in ds.quads((None, None, None, None)):
                graph_id = g.identifier if hasattr(g, 'identifier') else g
                graph = str(graph_id) if graph_id else ""
                if graph == "urn:x-rdflib:default":
                    graph = ""
                yield self._make_triple(s, p, o, graph)
        else:
            g = rdflib.Graph()
            g.parse(file, format="turtle")
            for s, p, o in g:
                yield self._make_triple(s, p, o, self.graph)

    def load_entity_contexts_from_file(self, file):
        """Generator that yields (entity, context, rdf_types) tuples from a data file."""

        if self.format == "trig":
            ds = rdflib.Dataset()
            ds.parse(file, format="trig")
            triples = [(s, p, o) for s, p, o, _g in ds.quads((None, None, None, None))]
        else:
            g = rdflib.Graph()
            g.parse(file, format="turtle")
            triples = list(g)

        yield from extract_entity_contexts(
            triples, context_predicates=self.context_predicates,
        )

    def steps(self):
        """The load in order: the triples of every file, then the entity
        contexts of every file, as (kind, file) pairs."""
        return (
            [("triples", file) for file in self.files] +
            [("contexts", file) for file in self.files]
        )

    def _metadata(self):
        return {
            "id": self.document_id,
            "metadata": [],
            "collection": self.collection
        }

    def _import_triples(self, bulk, file):
        count = 0

        def counting_triples():
            nonlocal count
            for triple in self.load_triples_from_file(file):
                count += 1
                yield triple

        bulk.import_triples(
            flow=self.flow,
            triples=counting_triples(),
            metadata=self._metadata(),
        )
        return count

    def _import_entity_contexts(self, bulk, file):
        count = 0

        def entity_context_generator():
            nonlocal count
            for entity, context, rdf_types in self.load_entity_contexts_from_file(file):
                count += 1
                ent = {
                    "entity": {"t": "i", "i": entity},
                    "context": context,
                }
                if rdf_types:
                    ent["rdf_type"] = rdf_types
                yield ent

        bulk.import_entity_contexts(
            flow=self.flow,
            contexts=entity_context_generator(),
            metadata=self._metadata(),
        )
        return count

    def run(self):
        """Load triples and entity contexts using Python API.

        Steps already sent by an earlier call are skipped.
        """

        api = Api(url=self.url, token=self.token, workspace=self.workspace)
        bulk = api.bulk()

        steps = self.steps()
        if self.completed:
            print(f"Skipping {self.completed} of {len(steps)} step(s) "
                  "already loaded")

        n_files = len(self.files)
        start = self.completed

        for index in range(start, len(steps)):
            kind, file = steps[index]

            if index == start or index == n_files:
                print("Loading triples..." if kind == "triples"
                      else "Loading entity contexts...")

            print(f"  Processing {file}...")

            if kind == "triples":
                count = self._import_triples(bulk, file)
                print(f"    Loaded {count} triples")
                self.total_triples += count
            else:
                count = self._import_entity_contexts(bulk, file)
                print(f"    Loaded {count} entity contexts")
                self.total_contexts += count

            self.completed += 1

            if index == n_files - 1:
                print(f"Triples loaded. Total: {self.total_triples}")
            if index == len(steps) - 1:
                print(f"Entity contexts loaded. Total: {self.total_contexts}")

def main():

    parser = argparse.ArgumentParser(
        prog='tg-load-knowledge',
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
        '-g', '--graph',
        default="",
        help='Named graph URI (e.g. urn:graph:policy). Default: default graph'
    )

    parser.add_argument(
        '-F', '--format',
        choices=["turtle", "trig"],
        default="turtle",
        help='Input format (default: turtle)'
    )

    parser.add_argument(
        '--context-predicate',
        action='append',
        default=None,
        dest='context_predicates',
        help='Predicate IRI for entity context extraction (repeatable, '
             'overrides defaults). Defaults: rdfs:label, rdfs:comment, '
             'schema:description, dcterms:description, skos:prefLabel, '
             'skos:altLabel',
    )

    parser.add_argument(
        '--max-retries',
        type=int,
        default=DEFAULT_MAX_RETRIES,
        help='Retries after a connection failure or timeout, counted '
             'since the last step that finished; other errors are not '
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
        help=f'Data files to load'
    )

    args = parser.parse_args()

    if args.format == "trig" and args.graph:
        parser.error("--format trig and --graph are incompatible: "
                      "named graphs come from the TriG data")

    context_preds = (
        frozenset(args.context_predicates)
        if args.context_predicates else None
    )

    loader = KnowledgeLoader(
        document_id=args.document_id,
        url=args.api_url,
        token=args.token,
        flow=args.flow_id,
        files=args.files,
        collection=args.collection,
        workspace=args.workspace,
        graph=args.graph,
        format=args.format,
        context_predicates=context_preds,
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

    print("Triples and entity contexts loaded.")

if __name__ == "__main__":
    main()
