"""
Action worker service.  Single service that dispatches step execution
to capability handlers.  Built-in handlers wrap existing TrustGraph
services.  Uses the invocation model: each (run_id, step_id) gets a
stateful invocation that tracks per-port streaming state.
"""

import asyncio
import json
import logging

from ... schema import ActionRequest, ActionResponse, Error
from ... base import (
    ActionService,
    RemoteActionClient,
    TextCompletionClientSpec,
    PromptClientSpec,
    ImageToTextClientSpec,
    TriplesClientSpec,
    SparqlClientSpec,
    ChunkerClientSpec,
    ClozeClientSpec,
    DecisionScoringClientSpec,
    FieldExtractionClientSpec,
    QueryFormulationClientSpec,
    DocumentDecoderClientSpec,
    ExtractionClientSpec,
    RerankerClientSpec,
    ConceptExtractionClientSpec,
    KnowledgeRetrievalClientSpec,
    GraphRagClientSpec,
    EmbeddingsClientSpec,
    GraphEmbeddingsClientSpec,
    DocumentRagClientSpec,
    ToolClientSpec,
)
from ... base.librarian_spec import LibrarianSpec

from . handlers import BUILTIN_HANDLERS
from . common import HandlerError
from . invocation import DEFAULT_RAG_TIMEOUT, Invocation
from . remote_handler import RemoteActionHandler

logger = logging.getLogger(__name__)

default_ident = "action"
DEFAULT_IDLE_TIMEOUT = 90


def _positive_timeout(name, value):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return value


class Processor(ActionService):

    def __init__(self, **params):

        super(Processor, self).__init__(**params)

        self.register_specification(
            TextCompletionClientSpec(
                request_name="text-completion-request",
                response_name="text-completion-response",
                optional=Exception,
            )
        )

        self.register_specification(
            PromptClientSpec(
                request_name="prompt-request",
                response_name="prompt-response",
            )
        )

        self.register_specification(
            ImageToTextClientSpec(
                request_name="image-to-text-request",
                response_name="image-to-text-response",
                optional=Exception,
            )
        )

        self.register_specification(
            TriplesClientSpec(
                request_name="triples-request",
                response_name="triples-response",
                optional=Exception,
            )
        )

        self.register_specification(
            SparqlClientSpec(
                request_name="sparql-request",
                response_name="sparql-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ChunkerClientSpec(
                request_name="chunker-request",
                response_name="chunker-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ClozeClientSpec(
                request_name="cloze-request",
                response_name="cloze-response",
                optional=Exception,
            )
        )

        self.register_specification(
            DecisionScoringClientSpec(
                request_name="decision-scoring-request",
                response_name="decision-scoring-response",
                optional=Exception,
            )
        )

        self.register_specification(
            FieldExtractionClientSpec(
                request_name="field-extraction-request",
                response_name="field-extraction-response",
                optional=Exception,
            )
        )

        self.register_specification(
            QueryFormulationClientSpec(
                request_name="query-formulation-request",
                response_name="query-formulation-response",
                optional=Exception,
            )
        )

        self.register_specification(
            DocumentDecoderClientSpec(
                request_name="document-decode-request",
                response_name="document-decode-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ExtractionClientSpec(
                request_name="extract-definitions-request",
                response_name="extract-definitions-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ExtractionClientSpec(
                request_name="extract-relationships-request",
                response_name="extract-relationships-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ExtractionClientSpec(
                request_name="extract-ontology-request",
                response_name="extract-ontology-response",
                optional=Exception,
            )
        )

        self.register_specification(
            RerankerClientSpec(
                request_name="reranker-request",
                response_name="reranker-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ConceptExtractionClientSpec(
                request_name="concept-extraction-request",
                response_name="concept-extraction-response",
                optional=Exception,
            )
        )

        self.register_specification(
            KnowledgeRetrievalClientSpec(
                request_name="knowledge-retrieval-request",
                response_name="knowledge-retrieval-response",
                optional=Exception,
            )
        )

        self.register_specification(
            GraphRagClientSpec(
                request_name="graph-rag-request",
                response_name="graph-rag-response",
                optional=Exception,
            )
        )

        self.register_specification(
            EmbeddingsClientSpec(
                request_name="embeddings-request",
                response_name="embeddings-response",
                optional=Exception,
            )
        )

        self.register_specification(
            GraphEmbeddingsClientSpec(
                request_name="graph-embeddings-request",
                response_name="graph-embeddings-response",
                optional=Exception,
            )
        )

        self.register_specification(
            DocumentRagClientSpec(
                request_name="document-rag-request",
                response_name="document-rag-response",
                optional=Exception,
            )
        )

        self.register_specification(
            ToolClientSpec(
                request_name="mcp-tool-request",
                response_name="mcp-tool-response",
                optional=Exception,
            )
        )

        self.register_specification(
            LibrarianSpec()
        )

        self.handlers = dict(BUILTIN_HANDLERS)

        self.remote_actions = {}

        self.register_config_handler(
            self.on_remote_action_config,
            types=["remote-action"],
        )

        self._idle_timeout = _positive_timeout(
            "idle_timeout", params.get("idle_timeout", DEFAULT_IDLE_TIMEOUT),
        )
        self._rag_timeout = _positive_timeout(
            "rag_timeout", params.get("rag_timeout", DEFAULT_RAG_TIMEOUT),
        )

        self._invocations = {}
        self._timers = {}
        self._explain_text_limit = params.get(
            "explain_text_limit", 1000,
        )

    async def on_remote_action_config(
        self, workspace, config, version,
    ):

        logger.info(
            f"Loading remote action config for workspace "
            f"{workspace} (version {version})"
        )

        old_clients = self.remote_actions.get(workspace, {})
        for client in old_clients.values():
            await client.close()

        remote_config = config.get("remote-action", {})
        clients = {}

        for capability, raw in remote_config.items():
            try:
                desc = json.loads(raw)
                request_topic = desc["request-topic"]
                response_topic = desc["response-topic"]

                client = RemoteActionClient(
                    backend=self.async_backend,
                    request_topic=request_topic,
                    response_topic=response_topic,
                )

                clients[capability] = client

                self.handlers[capability] = RemoteActionHandler(
                    client=client,
                    capability=capability,
                    inputs=desc.get("inputs", {}),
                    outputs=desc.get("outputs", {}),
                )

                logger.info(
                    f"Registered remote action '{capability}' "
                    f"({request_topic})"
                )
            except Exception as e:
                logger.error(
                    f"Failed to configure remote action "
                    f"'{capability}': {e}"
                )

        self.remote_actions[workspace] = clients

        logger.info(
            f"Action worker has {len(clients)} remote actions "
            f"for workspace {workspace}"
        )

    EXPLAIN_PORT = {"artifact-type": "ExplainArtifact"}

    def _handler_outputs(self, handler):
        outputs = dict(handler.outputs)
        if "explain" not in outputs:
            outputs["explain"] = self.EXPLAIN_PORT
        return outputs

    def _describe_handler(self, name, handler):
        return {
            "action": name,
            "inputs": dict(handler.inputs),
            "outputs": self._handler_outputs(handler),
        }

    async def _handle_meta_operation(self, request, flow, msg_id):

        operation = request.operation

        if operation == "list":
            result = {
                "actions": sorted(self.handlers.keys()),
            }

        elif operation == "describe":
            inputs = (
                json.loads(request.inputs) if request.inputs else {}
            )
            action_name = inputs.get("action", "")

            if action_name:
                handler = self.handlers.get(action_name)
                if handler is None:
                    raise HandlerError(
                        f"Unknown action: {action_name}"
                    )
                result = self._describe_handler(action_name, handler)
            else:
                result = {
                    "actions": [
                        self._describe_handler(name, handler)
                        for name, handler in sorted(
                            self.handlers.items()
                        )
                    ],
                }

        else:
            raise HandlerError(
                f"Unknown operation: {operation}"
            )

        response = ActionResponse(
            run_id=request.run_id,
            step_id=request.step_id,
            artifacts=json.dumps(result),
            is_final=True,
        )

        await flow("response").send(
            response, properties={"id": msg_id},
        )

    async def on_message(self, msg, consumer, flow):

        msg_id = None

        try:

            request = msg.value()
            msg_id = msg.properties().get("id", "unknown")

            if request.operation and request.operation != "invoke":
                await self._handle_meta_operation(
                    request, flow, msg_id,
                )
                return

            key = (request.run_id, request.step_id)

            if key not in self._invocations:

                handler = self.handlers.get(request.capability)
                if handler is None:
                    raise HandlerError(
                        f"Unknown capability: {request.capability}"
                    )

                async def sender(response):
                    await flow("response").send(
                        response, properties={"id": msg_id},
                    )

                invocation = Invocation(
                    run_id=request.run_id,
                    step_id=request.step_id,
                    user_context=request.user_context,
                    input_ports=handler.inputs,
                    output_ports=self._handler_outputs(handler),
                    sender=sender,
                    flow=flow,
                    parent_uri=request.parent_uri,
                    explain_text_limit=self._explain_text_limit,
                    rag_timeout=self._rag_timeout,
                )

                self._invocations[key] = (invocation, handler)

            invocation, handler = self._invocations[key]

            await self._deliver_inputs(invocation, handler, request)

            if request.inputs_complete:
                invocation._mark_inputs_complete()
                await handler.on_inputs_complete(invocation)

                if not invocation.all_outputs_closed:
                    await invocation.close()

            self._reset_timer(key, handler)

            if invocation.all_outputs_closed:
                self._teardown(key)

        except Exception as e:

            logger.error(
                f"Exception in action service: {e}", exc_info=True,
            )

            r = ActionResponse(
                error=Error(
                    type="action-error",
                    message=str(e),
                ),
                run_id=request.run_id if request else "",
                step_id=request.step_id if request else "",
                is_final=True,
            )

            await flow("response").send(
                r, properties={"id": msg_id or "unknown"},
            )

            key = (
                (request.run_id, request.step_id)
                if request else None
            )
            if key:
                self._teardown(key)

    async def _deliver_inputs(self, invocation, handler, request):

        if request.port:
            inputs = (
                json.loads(request.inputs) if request.inputs else None
            )
            artifact = None
            if isinstance(inputs, dict) and "artifact" in inputs:
                artifact = inputs["artifact"]
            elif inputs is not None:
                artifact = inputs

            invocation._mark_input(request.port, request.is_final)
            await handler.on_input(
                invocation, request.port, artifact, request.is_final,
            )
            await self._emit_explain(invocation)

        else:
            inputs = (
                json.loads(request.inputs) if request.inputs else {}
            )

            for port_name, entry in inputs.items():
                if isinstance(entry, dict) and "artifact" in entry:
                    artifact = entry["artifact"]
                else:
                    artifact = entry

                invocation._mark_input(port_name, True)
                await handler.on_input(
                    invocation, port_name, artifact, True,
                )
                await self._emit_explain(invocation)

            request.inputs_complete = True

    async def _emit_explain(self, invocation):
        await invocation.send_progress("input-consumed", count=1)

    def _reset_timer(self, key, handler):
        old = self._timers.pop(key, None)
        if old:
            old.cancel()

        self._timers[key] = asyncio.get_event_loop().call_later(
            self._idle_timeout,
            lambda: asyncio.ensure_future(
                self._on_timeout(key, handler),
            ),
        )

    async def _on_timeout(self, key, handler):
        entry = self._invocations.get(key)
        if entry is None:
            return

        invocation, _ = entry

        logger.warning(
            f"Invocation timeout: run={invocation.run_id} "
            f"step={invocation.step_id}"
        )

        try:
            await handler.on_timeout(invocation)
        except Exception as e:
            logger.error(f"Error in on_timeout handler: {e}")

        if not invocation.all_outputs_closed:
            try:
                error_resp = ActionResponse(
                    error=Error(
                        type="timeout",
                        message=(
                            f"Invocation timed out after "
                            f"{self._idle_timeout}s"
                        ),
                    ),
                    run_id=invocation.run_id,
                    step_id=invocation.step_id,
                    is_final=True,
                )
                await invocation._sender(error_resp)
            except Exception as e:
                logger.error(f"Error sending timeout response: {e}")

        self._teardown(key)

    def _teardown(self, key):
        self._invocations.pop(key, None)
        timer = self._timers.pop(key, None)
        if timer:
            timer.cancel()

    @staticmethod
    def add_args(parser):
        ActionService.add_args(parser)

        parser.add_argument(
            '--rag-timeout',
            type=int,
            default=DEFAULT_RAG_TIMEOUT,
            help=(
                'Graph and document RAG request timeout in seconds '
                f'(default: {DEFAULT_RAG_TIMEOUT})'
            ),
        )

        parser.add_argument(
            '--idle-timeout',
            type=int,
            default=DEFAULT_IDLE_TIMEOUT,
            help=(
                'Invocation idle timeout in seconds '
                f'(default: {DEFAULT_IDLE_TIMEOUT})'
            ),
        )


def run():
    Processor.launch(default_ident, __doc__)
