
import json
import logging
import time

from . common import ActionHandler, BufferingActionHandler, HandlerError

logger = logging.getLogger(__name__)


def _parse_state(value):
    try:
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return {"text": value}


class ClozeHandler(BufferingActionHandler):

    inputs = {
        "model": {"artifact-type": "TextBlobArtifact"},
        "query": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "classification": {"artifact-type": "ClassificationArtifact"},
    }

    async def process(self, invocation, inputs):

        if "model" not in inputs:
            raise HandlerError("cloze requires a 'model' input")
        if "query" not in inputs:
            raise HandlerError("cloze requires a 'query' input")

        model = inputs["model"][0]["text"]
        query = inputs["query"][0]["text"]

        if not query:
            raise HandlerError("cloze requires a non-empty 'query'")

        logger.info(
            f"Cloze classification: model={model}, "
            f"query={query[:80]}..."
        )

        cloze = invocation.flow("cloze-request")

        t0 = time.monotonic()

        response = await cloze.predict(
            model=model,
            query=query,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/cloze",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/Cloze",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Cloze Classification"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/clozeModel": [
                {"@value": model},
            ],
            "https://trustgraph.ai/ns/label": [
                {"@value": response.label},
            ],
            "https://trustgraph.ai/ns/confidence": [
                {"@value": str(response.confidence)},
            ],
        }

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {
            "classification": {
                "label": response.label,
                "confidence": response.confidence,
            }
        }


class DecisionScoringHandler(BufferingActionHandler):

    inputs = {
        "state": {"artifact-type": "TextBlobArtifact"},
        "questions": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "decision": {"artifact-type": "DecisionArtifact"},
    }

    async def process(self, invocation, inputs):

        if "state" not in inputs:
            raise HandlerError(
                "decision-scoring requires a 'state' input"
            )
        if "questions" not in inputs:
            raise HandlerError(
                "decision-scoring requires a 'questions' input"
            )

        state = _parse_state(inputs["state"][0]["text"])

        questions = json.loads(inputs["questions"][0]["text"])
        if not isinstance(questions, dict):
            raise HandlerError(
                "'questions' must be a JSON object"
            )

        logger.info(
            f"Decision scoring: {len(questions)} questions"
        )

        scoring = invocation.flow("decision-scoring-request")

        t0 = time.monotonic()

        response = await scoring.score(
            state=state,
            questions=questions,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/decision-scoring",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/DecisionScoring",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Decision Scoring"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/questionCount": [
                {"@value": str(len(questions))},
            ],
        }

        if response.model:
            node["https://trustgraph.ai/ns/llmModel"] = [
                {"@value": response.model},
            ]

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {
            "decision": {
                "answers": response.answers,
                "model": response.model,
            }
        }


class FieldExtractionHandler(BufferingActionHandler):

    inputs = {
        "state": {"artifact-type": "TextBlobArtifact"},
        "fields": {"artifact-type": "TextBlobArtifact"},
    }
    outputs = {
        "extracted": {"artifact-type": "ExtractedFieldsArtifact"},
    }

    async def process(self, invocation, inputs):

        if "state" not in inputs:
            raise HandlerError(
                "field-extraction requires a 'state' input"
            )
        if "fields" not in inputs:
            raise HandlerError(
                "field-extraction requires a 'fields' input"
            )

        state = _parse_state(inputs["state"][0]["text"])

        fields = json.loads(inputs["fields"][0]["text"])
        if not isinstance(fields, dict):
            raise HandlerError(
                "'fields' must be a JSON object"
            )

        logger.info(
            f"Field extraction: {len(fields)} fields"
        )

        extraction = invocation.flow("field-extraction-request")

        t0 = time.monotonic()

        response = await extraction.extract(
            state=state,
            fields=fields,
            timeout=300,
        )

        duration_ms = int((time.monotonic() - t0) * 1000)

        base_uri = (
            invocation.parent_uri
            or f"urn:tg:action:{invocation.run_id}:{invocation.step_id}"
        )

        node = {
            "@id": base_uri + "/field-extraction",
            "@type": [
                "http://www.w3.org/ns/prov#Entity",
                "https://trustgraph.ai/ns/FieldExtraction",
            ],
            "http://www.w3.org/2000/01/rdf-schema#label": [
                {"@value": "Field Extraction"},
            ],
            "https://trustgraph.ai/ns/durationMs": [
                {"@value": str(duration_ms)},
            ],
            "https://trustgraph.ai/ns/fieldCount": [
                {"@value": str(len(fields))},
            ],
        }

        if response.model:
            node["https://trustgraph.ai/ns/llmModel"] = [
                {"@value": response.model},
            ]

        if invocation.parent_uri:
            node["http://www.w3.org/ns/prov#wasDerivedFrom"] = [
                {"@id": invocation.parent_uri},
            ]

        await invocation.send("explain", {"graph": [node]})

        return {
            "extracted": {
                "answers": response.answers,
                "model": response.model,
            }
        }
