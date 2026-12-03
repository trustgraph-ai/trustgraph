
import json
import logging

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
        response = await cloze.predict(
            model=model,
            query=query,
            timeout=300,
        )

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
        response = await scoring.score(
            state=state,
            questions=questions,
            timeout=300,
        )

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
        response = await extraction.extract(
            state=state,
            fields=fields,
            timeout=300,
        )

        return {
            "extracted": {
                "answers": response.answers,
                "model": response.model,
            }
        }
