
import json
from uuid import uuid4

from rdflib import Dataset, Graph, URIRef, Literal as RdfLiteral, BNode, RDF

from ..schema.core.primitives import Term, Triple, IRI, BLANK, LITERAL, TRIPLE

RDF_STATEMENT = URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#Statement")
RDF_SUBJECT = URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#subject")
RDF_PREDICATE = URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#predicate")
RDF_OBJECT = URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#object")


def _term_to_rdflib(term, dataset):
    if term is None:
        return None
    if term.type == IRI:
        return URIRef(term.iri)
    elif term.type == LITERAL:
        kwargs = {}
        if term.language:
            kwargs["lang"] = term.language
        elif term.datatype:
            kwargs["datatype"] = URIRef(term.datatype)
        return RdfLiteral(term.value, **kwargs)
    elif term.type == BLANK:
        return BNode(term.id)
    elif term.type == TRIPLE and term.triple:
        node = BNode()
        s = _term_to_rdflib(term.triple.s, dataset)
        p = _term_to_rdflib(term.triple.p, dataset)
        o = _term_to_rdflib(term.triple.o, dataset)
        dataset.add((node, RDF.type, RDF_STATEMENT))
        dataset.add((node, RDF_SUBJECT, s))
        dataset.add((node, RDF_PREDICATE, p))
        dataset.add((node, RDF_OBJECT, o))
        return node
    return RdfLiteral(str(term))


def triples_to_jsonld(triples):
    ds = Dataset()
    for t in triples:
        s = _term_to_rdflib(t.s, ds)
        p = _term_to_rdflib(t.p, ds)
        o = _term_to_rdflib(t.o, ds)
        if s is not None and p is not None and o is not None:
            if t.g:
                ds.add((s, p, o, URIRef(t.g)))
            else:
                ds.add((s, p, o))
    return json.loads(ds.serialize(format="json-ld"))


def _rdflib_to_term(node):
    if isinstance(node, URIRef):
        return Term(type=IRI, iri=str(node))
    elif isinstance(node, RdfLiteral):
        t = Term(type=LITERAL, value=str(node))
        if node.language:
            t.language = str(node.language)
        elif node.datatype:
            t.datatype = str(node.datatype)
        return t
    elif isinstance(node, BNode):
        return Term(type=BLANK, id=str(node))
    return None


def _is_rdf_statement(node, graph):
    return (node, RDF.type, RDF_STATEMENT) in graph


def _statement_to_term(node, graph):
    s_node = graph.value(node, RDF_SUBJECT)
    p_node = graph.value(node, RDF_PREDICATE)
    o_node = graph.value(node, RDF_OBJECT)
    if s_node is None or p_node is None or o_node is None:
        return _rdflib_to_term(node)
    s = _resolve_rdflib_node(s_node, graph)
    p = _resolve_rdflib_node(p_node, graph)
    o = _resolve_rdflib_node(o_node, graph)
    return Term(type=TRIPLE, triple=Triple(s=s, p=p, o=o))


def _resolve_rdflib_node(node, graph):
    if isinstance(node, BNode) and _is_rdf_statement(node, graph):
        return _statement_to_term(node, graph)
    return _rdflib_to_term(node)


def jsonld_to_triples(jsonld_data):
    if isinstance(jsonld_data, dict):
        jsonld_data = [jsonld_data]

    ds = Dataset()
    ds.parse(data=json.dumps(jsonld_data), format="json-ld")

    statement_nodes = set()
    for s in ds.subjects(RDF.type, RDF_STATEMENT):
        statement_nodes.add(s)

    triples = []

    for g in ds.graphs():
        g_name = str(g.identifier)
        is_default = g_name == "urn:x-rdflib:default"

        for s, p, o in g:
            if isinstance(s, BNode) and s in statement_nodes:
                continue
            if p == RDF.type and o == RDF_STATEMENT:
                continue
            if p in (RDF_SUBJECT, RDF_PREDICATE, RDF_OBJECT):
                if isinstance(s, BNode) and s in statement_nodes:
                    continue

            s_term = _resolve_rdflib_node(s, ds)
            p_term = _resolve_rdflib_node(p, ds)
            o_term = _resolve_rdflib_node(o, ds)

            triple = Triple(
                s=s_term, p=p_term, o=o_term,
                g=None if is_default else g_name,
            )
            triples.append(triple)

    return triples


def term_to_dict(term):
    if term is None:
        return None
    if term.type == IRI:
        return {"type": "iri", "iri": term.iri}
    elif term.type == LITERAL:
        d = {"type": "literal", "value": term.value}
        if term.language:
            d["language"] = term.language
        if term.datatype:
            d["datatype"] = term.datatype
        return d
    elif term.type == BLANK:
        return {"type": "blank", "id": term.id}
    elif term.type == TRIPLE and term.triple:
        return {
            "type": "triple",
            "triple": {
                "s": term_to_dict(term.triple.s),
                "p": term_to_dict(term.triple.p),
                "o": term_to_dict(term.triple.o),
            }
        }
    return {"type": "unknown", "value": str(term)}


def dict_to_term(d):
    if d is None:
        return None
    t = d.get("type", "")
    if t == "iri":
        return Term(type=IRI, iri=d.get("iri", ""))
    elif t == "literal":
        return Term(
            type=LITERAL,
            value=d.get("value", ""),
            language=d.get("language", ""),
            datatype=d.get("datatype", ""),
        )
    elif t == "blank":
        return Term(type=BLANK, id=d.get("id", ""))
    elif t == "triple":
        inner = d.get("triple", {})
        return Term(
            type=TRIPLE,
            triple=Triple(
                s=dict_to_term(inner.get("s")),
                p=dict_to_term(inner.get("p")),
                o=dict_to_term(inner.get("o")),
            )
        )
    return None
