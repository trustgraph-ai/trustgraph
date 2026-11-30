"""
Shared entity-context extraction from RDF triples.

Extracts (entity, context_text, rdf_types) tuples from a set of triples,
filtering to a configurable predicate whitelist so that only semantically
meaningful text is used for graph embeddings.
"""

import rdflib

DEFAULT_CONTEXT_PREDICATES = frozenset({
    str(rdflib.RDFS.label),
    str(rdflib.RDFS.comment),
    "http://schema.org/description",
    "http://purl.org/dc/terms/description",
    str(rdflib.SKOS.prefLabel),
    str(rdflib.SKOS.altLabel),
})


def extract_entity_contexts(triples, context_predicates=None):
    """Yield (entity, context_text, rdf_types) from parsed RDF triples.

    Args:
        triples: iterable of (s, p, o) rdflib terms.
        context_predicates: set of predicate IRI strings to include.
            Defaults to DEFAULT_CONTEXT_PREDICATES.

    Yields:
        (entity_iri: str, context_text: str, rdf_types: list[str])
    """
    if context_predicates is None:
        context_predicates = DEFAULT_CONTEXT_PREDICATES

    RDF_TYPE = rdflib.RDF.type

    type_map = {}
    for s, p, o in triples:
        if p == RDF_TYPE and isinstance(o, rdflib.term.URIRef):
            type_map.setdefault(str(s), []).append(str(o))

    for s, p, o in triples:
        if not isinstance(o, rdflib.term.Literal):
            continue
        if str(p) not in context_predicates:
            continue
        yield (str(s), str(o), type_map.get(str(s), []))
