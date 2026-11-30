"""
Graph Diff RAG service.  Takes two graph versions, fetches the diff,
and uses an LLM to summarise what changed.
Input is query + version pair, output is streaming response.
"""

from __future__ import annotations

import logging
from argparse import ArgumentParser
from typing import Any

from ... schema import GraphDiffRagQuery, GraphDiffRagResponse, Error
from . graph_diff_rag import GraphDiffRag, DEFAULT_TRIPLE_LIMIT
from . graph_diff_rag import DEFAULT_MAX_RERANKER_INPUT
from ... base import FlowProcessor, ConsumerSpec, ProducerSpec
from ... base import TriplesClientSpec
from ... base import PromptClientSpec
from ... base import RerankerClientSpec

logger = logging.getLogger(__name__)

default_ident = "graph-diff-rag"
default_concurrency = 1
default_triple_limit = DEFAULT_TRIPLE_LIMIT
default_max_reranker_input = DEFAULT_MAX_RERANKER_INPUT


class Processor(FlowProcessor):

    def __init__(self, **params: Any) -> None:

        id = params.get("id", default_ident)
        concurrency = params.get("concurrency", default_concurrency)
        triple_limit = params.get("triple_limit", default_triple_limit)
        max_reranker_input = params.get(
            "max_reranker_input", default_max_reranker_input
        )

        super(Processor, self).__init__(
            **params | {
                "id": id,
                "concurrency": concurrency,
                "triple_limit": triple_limit,
                "max_reranker_input": max_reranker_input,
            }
        )

        self.triple_limit = triple_limit
        self.max_reranker_input = max_reranker_input

        self.register_specification(
            ConsumerSpec(
                name="request",
                schema=GraphDiffRagQuery,
                handler=self.on_request,
                concurrency=concurrency,
            )
        )

        self.register_specification(
            TriplesClientSpec(
                request_name="triples-request",
                response_name="triples-response",
            )
        )

        self.register_specification(
            PromptClientSpec(
                request_name="prompt-request",
                response_name="prompt-response",
            )
        )

        self.register_specification(
            RerankerClientSpec(
                request_name="reranker-request",
                response_name="reranker-response",
                optional=True,
            )
        )

        self.register_specification(
            ProducerSpec(
                name="response",
                schema=GraphDiffRagResponse,
            )
        )

        logger.info("Graph Diff RAG service initialized")

    async def on_request(self, msg: Any, consumer: Any, flow: Any) -> None:

        request_id: str | None = None

        try:
            props = msg.properties() or {}
            request_id = props.get("id")
            if not request_id:
                raise ValueError("Request message missing 'id' property")

            v = msg.value()
            if v is None:
                raise ValueError("Empty request payload")

            logger.info(f"Handling input {request_id}...")

            v1_str = v.v1 or ""
            v2_str = v.v2 or ""
            if not v1_str or not v2_str:
                raise ValueError("Both v1 and v2 are required")

            v1 = int(v1_str)
            v2 = int(v2_str)

            rag = GraphDiffRag(
                triples_client=flow("triples-request"),
                prompt_client=flow("prompt-request"),
                reranker_client=flow("reranker-request"),
                verbose=True,
                triple_limit=self.triple_limit,
                max_reranker_input=self.max_reranker_input,
            )

            if v.streaming:
                async def send_chunk(chunk: str, end_of_stream: bool) -> None:
                    await flow("response").send(
                        GraphDiffRagResponse(
                            response=chunk,
                            end_of_stream=end_of_stream,
                            message_type="chunk",
                            error=None,
                        ),
                        properties={"id": request_id},
                    )

                response, usage, added_count, removed_count = await rag.query(
                    query=v.query,
                    named_graph=v.named_graph,
                    v1=v1,
                    v2=v2,
                    collection=v.collection or "default",
                    triple_limit=v.triple_limit or 0,
                    streaming=True,
                    chunk_callback=send_chunk,
                )

                await flow("response").send(
                    GraphDiffRagResponse(
                        response=None,
                        added_count=added_count,
                        removed_count=removed_count,
                        end_of_session=True,
                        message_type="end",
                        in_token=usage.get("in_token"),
                        out_token=usage.get("out_token"),
                        model=usage.get("model"),
                    ),
                    properties={"id": request_id},
                )
            else:
                response, usage, added_count, removed_count = await rag.query(
                    query=v.query,
                    named_graph=v.named_graph,
                    v1=v1,
                    v2=v2,
                    collection=v.collection or "default",
                    triple_limit=v.triple_limit or 0,
                )

                await flow("response").send(
                    GraphDiffRagResponse(
                        response=response,
                        added_count=added_count,
                        removed_count=removed_count,
                        end_of_stream=True,
                        end_of_session=True,
                        error=None,
                        in_token=usage.get("in_token"),
                        out_token=usage.get("out_token"),
                        model=usage.get("model"),
                    ),
                    properties={"id": request_id},
                )

            logger.info("Request processing complete")

        except Exception as e:

            logger.error(
                f"Graph Diff RAG service exception: {e}", exc_info=True,
            )

            error_response = GraphDiffRagResponse(
                response=None,
                error=Error(
                    type="graph-diff-rag-error",
                    message=str(e) or type(e).__name__,
                ),
                end_of_stream=True,
                end_of_session=True,
            )

            properties = {"id": request_id} if request_id is not None else {}

            try:
                await flow("response").send(
                    error_response,
                    properties=properties,
                )
            except Exception as send_err:
                logger.error(
                    f"Failed to send error response: {send_err}",
                    exc_info=True,
                )

    @staticmethod
    def add_args(parser: ArgumentParser) -> None:

        FlowProcessor.add_args(parser)

        parser.add_argument(
            '--triple-limit',
            type=int,
            default=default_triple_limit,
            help=f'Max triples per side sent to the LLM '
                 f'(default: {default_triple_limit})',
        )

        parser.add_argument(
            '--max-reranker-input',
            type=int,
            default=default_max_reranker_input,
            help=f'Max candidate triples sent to reranker '
                 f'(default: {default_max_reranker_input})',
        )


def run() -> None:

    Processor.launch(default_ident, __doc__)
