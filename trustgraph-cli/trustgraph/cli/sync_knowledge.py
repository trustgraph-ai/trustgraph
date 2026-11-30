"""
Sync triples and entity contexts to a named graph via diff-load.

Reads triples from one or more RDF files (Turtle by default), syncs them
to the graph store, then unconditionally submits entity contexts for every
entity whose triples were touched.

Modes:
  sync      (default) Insert new triples, delete absent triples.
            The graph at the current version will exactly match the input.
  additive  Insert new triples only; existing triples are left alone.

Examples:
  tg-sync-knowledge -g urn:graph:source data.ttl
  tg-sync-knowledge -g urn:graph:source --format nt data.nt
  tg-sync-knowledge -g urn:graph:source --mode additive data.ttl
  tg-sync-knowledge -g urn:graph:source a.ttl b.ttl
  tg-sync-knowledge -g urn:graph:source \\
      --context-predicate http://www.w3.org/2000/01/rdf-schema#label \\
      data.ttl
"""

import argparse
import os
import sys
import rdflib

from trustgraph.api import Api
from trustgraph.cli.sync_triples import (
    rdflib_term_to_wire, load_triples_from_file, chunk_by_subject,
    FORMAT_CHOICES,
)
from trustgraph.cli.entity_contexts import (
    extract_entity_contexts, DEFAULT_CONTEXT_PREDICATES,
)

default_url = os.getenv("TRUSTGRAPH_URL", 'http://localhost:8888/')
default_collection = 'default'
default_token = os.getenv("TRUSTGRAPH_TOKEN", None)
default_workspace = os.getenv("TRUSTGRAPH_WORKSPACE", "default")


def parse_rdf_files(paths, fmt):
    """Parse files and return (wire_triples, rdflib_triples)."""
    wire_triples = []
    rdflib_triples = []

    for path in paths:
        g = rdflib.Graph()
        if path == "-":
            g.parse(sys.stdin, format=fmt)
        else:
            g.parse(path, format=fmt)

        for s, p, o in g:
            wire_triples.append({
                "s": rdflib_term_to_wire(s),
                "p": rdflib_term_to_wire(p),
                "o": rdflib_term_to_wire(o),
            })
            rdflib_triples.append((s, p, o))

        if path != "-":
            print(
                f"Parsed {len(rdflib_triples)} triples from {path}",
                file=sys.stderr,
            )

    return wire_triples, rdflib_triples


def main():

    parser = argparse.ArgumentParser(
        prog='tg-sync-knowledge',
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        '-u', '--api-url',
        default=default_url,
        help=f'API URL (default: {default_url})',
    )

    parser.add_argument(
        '-f', '--flow-id',
        default="default",
        help='Flow ID (default: default)',
    )

    parser.add_argument(
        '-C', '--collection',
        default=default_collection,
        help=f'Collection (default: {default_collection})',
    )

    parser.add_argument(
        '-t', '--token',
        default=default_token,
        help='Auth token (default: $TRUSTGRAPH_TOKEN)',
    )

    parser.add_argument(
        '-w', '--workspace',
        default=default_workspace,
        help=f'Workspace (default: {default_workspace})',
    )

    parser.add_argument(
        '-g', '--named-graph',
        required=True,
        help='Named graph IRI',
    )

    parser.add_argument(
        '-i', '--document-id',
        required=True,
        help='Document ID for entity context metadata',
    )

    parser.add_argument(
        '--mode',
        choices=['sync', 'additive'],
        default='sync',
        help='Sync mode (default: sync)',
    )

    parser.add_argument(
        '--chunk-size',
        type=int,
        default=500,
        help='Distinct subjects per chunk (default: 500)',
    )

    parser.add_argument(
        '-F', '--format',
        choices=FORMAT_CHOICES,
        default='turtle',
        help='RDF format (default: turtle)',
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
        'files', nargs='*', default=['-'],
        help='RDF files to load (default: stdin)',
    )

    args = parser.parse_args()

    wire_triples, rdflib_triples = parse_rdf_files(args.files, args.format)

    if not wire_triples:
        print("No triples loaded", file=sys.stderr)
        sys.exit(1)

    context_predicates = (
        frozenset(args.context_predicates)
        if args.context_predicates else None
    )

    # Phase 1: Sync triples

    chunks = chunk_by_subject(wire_triples, args.chunk_size)
    is_sync = args.mode == "sync"

    try:
        api = Api(args.api_url, token=args.token, workspace=args.workspace)
        socket = api.socket()
        flow = socket.flow(args.flow_id)

        try:
            for i, (s_start, s_end, chunk_triples) in enumerate(chunks):
                result = flow.triples_query(
                    operation="sync-triples",
                    collection=args.collection,
                    sync=is_sync,
                    **{
                        "named-graph": args.named_graph,
                        "triples": chunk_triples,
                        "s-start": s_start,
                        "s-end": s_end,
                    },
                )

                if isinstance(result, dict) and "error" in result:
                    err = result["error"]
                    print(
                        f"Error on chunk {i+1}/{len(chunks)}: "
                        f"{err.get('message', err)}",
                        file=sys.stderr,
                    )
                    sys.exit(1)

                print(
                    f"Chunk {i+1}/{len(chunks)}: "
                    f"{len(chunk_triples)} triples "
                    f"[{s_start or '*'}..{s_end or '*'})",
                    file=sys.stderr,
                )

        finally:
            socket.close()

        print(
            f"Triple sync complete: {len(wire_triples)} input triples, "
            f"{len(chunks)} chunks, mode={args.mode}",
        )

        # Phase 2: Entity contexts

        contexts = list(extract_entity_contexts(
            rdflib_triples, context_predicates=context_predicates,
        ))

        if not contexts:
            print("No entity contexts to load")
            return

        print(f"Loading {len(contexts)} entity contexts...")

        bulk = api.bulk()

        def context_generator():
            for entity, context, rdf_types in contexts:
                ent = {
                    "entity": {"t": "i", "i": entity},
                    "context": context,
                }
                if rdf_types:
                    ent["rdf_type"] = rdf_types
                yield ent

        bulk.import_entity_contexts(
            flow=args.flow_id,
            contexts=context_generator(),
            metadata={
                "id": args.document_id,
                "metadata": [],
                "collection": args.collection,
            },
        )

        print(f"Entity contexts loaded. Total: {len(contexts)}")

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
