
import json
import logging

from rdflib import Dataset, URIRef, Literal as RdfLiteral, BNode

logger = logging.getLogger(__name__)


class HandlerError(Exception):
    pass


class ActionHandler:

    inputs = {}
    outputs = {}

    async def on_input(self, invocation, port, artifact, is_final):
        pass

    async def on_inputs_complete(self, invocation):
        raise NotImplementedError

    async def on_timeout(self, invocation):
        pass


class BufferingActionHandler(ActionHandler):

    def __init__(self):
        self._buffers = {}

    async def on_input(self, invocation, port, artifact, is_final):
        key = (invocation.run_id, invocation.step_id)

        if key not in self._buffers:
            self._buffers[key] = {}

        buf = self._buffers[key]
        if port not in buf:
            buf[port] = []

        if artifact is not None:
            buf[port].append(artifact)

    async def on_inputs_complete(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        inputs = self._buffers.pop(key, {})

        result = await self.process(invocation, inputs)
        if result is not None:
            for port_name, artifact_data in result.items():
                await invocation.send(
                    port_name, artifact_data, is_final=True,
                )
        if not invocation.all_outputs_closed:
            await invocation.close()

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def process(self, invocation, inputs):
        raise NotImplementedError


def get_param(params, key, required=True):
    value = params.get(key, "")
    if required and not value:
        raise HandlerError(f"Missing required parameter: {key}")
    return value


def term_to_str(term):
    if hasattr(term, 'type'):
        if term.type == 'i':
            return term.iri
        elif term.type == 'l':
            return term.value
        elif term.type == 'b':
            return term.id
    return str(term)


def get_param_list(params, key):
    value = params.get(key, "")
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


def get_param_int(params, key, default):
    value = params.get(key, "")
    if not value:
        return default
    return int(value)


def parse_param_json(params, key, expected_type=None):
    value = params.get(key, "")
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as e:
        raise HandlerError(
            f"Parameter '{key}' is not valid JSON: {e}"
        )
    if expected_type and not isinstance(parsed, expected_type):
        type_name = expected_type.__name__
        raise HandlerError(
            f"Parameter '{key}' must be a JSON {type_name}, "
            f"got {type(parsed).__name__}"
        )
    return parsed


def schema_term_to_dict(term):
    if term is None:
        return None
    if term.type == 'i':
        return {"type": "iri", "iri": term.iri}
    elif term.type == 'l':
        d = {"type": "literal", "value": term.value}
        if term.language:
            d["language"] = term.language
        if term.datatype:
            d["datatype"] = term.datatype
        return d
    elif term.type == 'b':
        return {"type": "blank", "id": term.id}
    elif term.type == 't' and term.triple:
        return {
            "type": "triple",
            "triple": {
                "s": schema_term_to_dict(term.triple.s),
                "p": schema_term_to_dict(term.triple.p),
                "o": schema_term_to_dict(term.triple.o),
            }
        }
    return {"type": "unknown", "value": str(term)}


def _schema_term_to_rdflib(term):
    if term is None:
        return None
    if term.type == 'i':
        return URIRef(term.iri)
    elif term.type == 'l':
        kwargs = {}
        if term.language:
            kwargs["lang"] = term.language
        elif term.datatype:
            kwargs["datatype"] = URIRef(term.datatype)
        return RdfLiteral(term.value, **kwargs)
    elif term.type == 'b':
        return BNode(term.id)
    return RdfLiteral(str(term))


def schema_triples_to_jsonld(triples):
    ds = Dataset()
    for t in triples:
        s = _schema_term_to_rdflib(t.s)
        p = _schema_term_to_rdflib(t.p)
        o = _schema_term_to_rdflib(t.o)
        if s is not None and p is not None and o is not None:
            if t.g:
                ds.add((s, p, o, URIRef(t.g)))
            else:
                ds.add((s, p, o))
    return json.loads(ds.serialize(format="json-ld"))


def _knowledge_term_to_rdflib(val):
    if val is None:
        return None
    if hasattr(val, 'is_uri') and val.is_uri():
        return URIRef(str(val))
    return RdfLiteral(str(val))


def knowledge_triples_to_jsonld(triples):
    ds = Dataset()
    for t in triples:
        s = _knowledge_term_to_rdflib(t.s)
        p = _knowledge_term_to_rdflib(t.p)
        o = _knowledge_term_to_rdflib(t.o)
        if s is not None and p is not None and o is not None:
            if t.g:
                ds.add((s, p, o, URIRef(t.g)))
            else:
                ds.add((s, p, o))
    return json.loads(ds.serialize(format="json-ld"))



def format_tabular(artifact):
    columns = artifact.get("columns", [])
    rows = artifact.get("rows", [])
    col_names = [c.get("name", "?") for c in columns]
    lines = [" | ".join(col_names)]
    lines.append(" | ".join("---" for _ in col_names))
    for row in rows:
        lines.append(" | ".join(str(row.get(c, "")) for c in col_names))
    return "\n".join(lines)
