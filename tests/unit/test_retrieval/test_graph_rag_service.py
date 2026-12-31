"""
Unit tests for GraphRAG service message format.
Tests the new message protocol with message_type, explain_id, and end_of_session.
Real-time explainability emission via callback.
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch

from trustgraph.retrieval.graph_rag.rag import Processor
from trustgraph.schema import GraphRagQuery, GraphRagResponse, Source


class TestGraphRagService:
    """Test GraphRAG service message protocol"""

    @patch('trustgraph.retrieval.graph_rag.rag.GraphRag')
    @pytest.mark.asyncio
    async def test_non_streaming_sends_chunk_then_provenance_messages(self, mock_graph_rag_class):
        """
        Test that non-streaming mode sends real-time provenance messages
        followed by chunk message with response.
        """
        # Setup processor
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            entity_limit=50,
            triple_limit=30,
            max_subgraph_size=150,
            max_path_length=2,
            store_explainability=True,
        )

        # Setup mock GraphRag instance that calls explain_callback
        mock_rag_instance = AsyncMock()
        mock_graph_rag_class.return_value = mock_rag_instance

        # Mock query() to call the explain_callback with each provenance event
        async def mock_query(**kwargs):
            explain_callback = kwargs.get('explain_callback')
            if explain_callback:
                # Simulate real-time provenance emission
                await explain_callback([], "urn:trustgraph:session:test")
                await explain_callback([], "urn:trustgraph:prov:retrieval:test")
                await explain_callback([], "urn:trustgraph:prov:selection:test")
                await explain_callback([], "urn:trustgraph:prov:answer:test")
            return "A small domesticated mammal.", {"in_token": None, "out_token": None, "model": None}, []

        mock_rag_instance.query.side_effect = mock_query

        # Setup message with non-streaming request
        msg = MagicMock()
        msg.value.return_value = GraphRagQuery(
            query="What is a cat?",
            collection="default",
            entity_limit=50,
            triple_limit=30,
            max_subgraph_size=150,
            max_path_length=2,
            streaming=False
        )
        msg.properties.return_value = {"id": "test-id"}

        # Setup flow mock
        consumer = MagicMock()
        flow = MagicMock()

        mock_response_producer = AsyncMock()
        mock_provenance_producer = AsyncMock()
        def flow_router(service_name):
            if service_name == "response":
                return mock_response_producer
            elif service_name == "explainability":
                return mock_provenance_producer
            return AsyncMock()
        flow.side_effect = flow_router

        # Execute
        await processor.on_request(msg, consumer, flow)

        # Verify: 5 messages sent (4 provenance + 1 combined chunk with end_of_session)
        assert mock_response_producer.send.call_count == 5

        # First 4 messages are explain (emitted in real-time during query)
        for i in range(4):
            prov_msg = mock_response_producer.send.call_args_list[i][0][0]
            assert prov_msg.message_type == "explain"
            assert prov_msg.explain_id is not None

        # 5th message is chunk with response and end_of_session
        chunk_msg = mock_response_producer.send.call_args_list[4][0][0]
        assert chunk_msg.message_type == "chunk"
        assert chunk_msg.response == "A small domesticated mammal."
        assert chunk_msg.end_of_stream is True
        assert chunk_msg.end_of_session is True
        assert chunk_msg.sources == []

        # Verify provenance triples were sent to provenance queue
        assert mock_provenance_producer.send.call_count == 4

    @patch('trustgraph.retrieval.graph_rag.rag.GraphRag')
    @pytest.mark.asyncio
    async def test_error_response_closes_session(self, mock_graph_rag_class):
        """
        Test that error responses set end_of_session=True.
        """
        # Setup processor
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            entity_limit=50,
            triple_limit=30,
            max_subgraph_size=150,
            max_path_length=2
        )

        # Setup mock GraphRag instance that raises an exception
        mock_rag_instance = AsyncMock()
        mock_graph_rag_class.return_value = mock_rag_instance
        mock_rag_instance.query.side_effect = Exception("Test error")

        # Setup message with non-streaming request
        msg = MagicMock()
        msg.value.return_value = GraphRagQuery(
            query="What is a cat?",
            collection="default",
            entity_limit=50,
            triple_limit=30,
            max_subgraph_size=150,
            max_path_length=2,
            streaming=False
        )
        msg.properties.return_value = {"id": "test-id"}

        # Setup flow mock
        consumer = MagicMock()
        flow = MagicMock()

        mock_response_producer = AsyncMock()
        mock_provenance_producer = AsyncMock()
        def flow_router(service_name):
            if service_name == "response":
                return mock_response_producer
            elif service_name == "explainability":
                return mock_provenance_producer
            return AsyncMock()
        flow.side_effect = flow_router

        # Execute
        await processor.on_request(msg, consumer, flow)

        # Verify: error response was sent with session closed
        mock_response_producer.send.assert_called_once()
        sent_response = mock_response_producer.send.call_args[0][0]
        assert isinstance(sent_response, GraphRagResponse)
        assert sent_response.message_type == "chunk"
        assert sent_response.error is not None
        assert sent_response.error.message == "Test error"
        assert sent_response.end_of_stream is True
        assert sent_response.end_of_session is True

    @patch('trustgraph.retrieval.graph_rag.rag.GraphRag')
    @pytest.mark.asyncio
    async def test_no_provenance_sends_empty_chunk_to_close(self, mock_graph_rag_class):
        """
        Test that when no provenance callback is invoked, an empty chunk closes the session.
        """
        # Setup processor
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            entity_limit=50,
            triple_limit=30,
            max_subgraph_size=150,
            max_path_length=2
        )

        # Setup mock GraphRag instance that doesn't call provenance callback
        mock_rag_instance = AsyncMock()
        mock_graph_rag_class.return_value = mock_rag_instance

        async def mock_query(**kwargs):
            # Don't call explain_callback
            return "Response text", {"in_token": None, "out_token": None, "model": None}, []

        mock_rag_instance.query.side_effect = mock_query

        # Setup message
        msg = MagicMock()
        msg.value.return_value = GraphRagQuery(
            query="Test query",
            collection="default",
            streaming=False
        )
        msg.properties.return_value = {"id": "test-id"}

        # Setup flow mock
        consumer = MagicMock()
        flow = MagicMock()

        mock_response_producer = AsyncMock()
        mock_provenance_producer = AsyncMock()
        def flow_router(service_name):
            if service_name == "response":
                return mock_response_producer
            elif service_name == "explainability":
                return mock_provenance_producer
            return AsyncMock()
        flow.side_effect = flow_router

        # Execute
        await processor.on_request(msg, consumer, flow)

        # Verify: 1 combined message (chunk with end_of_session)
        assert mock_response_producer.send.call_count == 1

        # Single message has response and end_of_session
        chunk_msg = mock_response_producer.send.call_args_list[0][0][0]
        assert chunk_msg.message_type == "chunk"
        assert chunk_msg.response == "Response text"
        assert chunk_msg.end_of_stream is True
        assert chunk_msg.end_of_session is True

    @patch('trustgraph.retrieval.graph_rag.rag.GraphRag')
    @pytest.mark.asyncio
    async def test_non_streaming_final_message_carries_sources(
            self, mock_graph_rag_class):
        """
        Test that the non-streaming response carries the source references
        returned by the query.
        """
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
        )

        mock_rag_instance = AsyncMock()
        mock_graph_rag_class.return_value = mock_rag_instance

        async def mock_query(**kwargs):
            return "Answer.", \
                {"in_token": None, "out_token": None, "model": None}, \
                [
                    {"uri": "urn:document:alpha",
                     "title": "Quantum Mechanics Primer"},
                    {"uri": "urn:document:beta", "title": ""},
                ]

        mock_rag_instance.query.side_effect = mock_query

        msg = MagicMock()
        msg.value.return_value = GraphRagQuery(
            query="Test query",
            collection="default",
            streaming=False
        )
        msg.properties.return_value = {"id": "test-id"}

        consumer = MagicMock()
        flow = MagicMock()

        mock_response_producer = AsyncMock()
        flow.side_effect = lambda service_name: mock_response_producer

        # Execute
        await processor.on_request(msg, consumer, flow)

        # Final (only) message carries the sources
        chunk_msg = mock_response_producer.send.call_args_list[0][0][0]
        assert chunk_msg.end_of_session is True
        assert chunk_msg.sources == [
            Source(uri="urn:document:alpha",
                   title="Quantum Mechanics Primer"),
            Source(uri="urn:document:beta", title=""),
        ]

    @patch('trustgraph.retrieval.graph_rag.rag.GraphRag')
    @pytest.mark.asyncio
    async def test_streaming_final_message_carries_sources(
            self, mock_graph_rag_class):
        """
        Test that in streaming mode only the final end_of_session message
        carries the source references.
        """
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
        )

        mock_rag_instance = AsyncMock()
        mock_graph_rag_class.return_value = mock_rag_instance

        async def mock_query(**kwargs):
            chunk_callback = kwargs.get('chunk_callback')
            await chunk_callback("Streamed answer.", True)
            return "Streamed answer.", \
                {"in_token": None, "out_token": None, "model": None}, \
                [{"uri": "urn:document:alpha", "title": "Primer"}]

        mock_rag_instance.query.side_effect = mock_query

        msg = MagicMock()
        msg.value.return_value = GraphRagQuery(
            query="Test query",
            collection="default",
            streaming=True
        )
        msg.properties.return_value = {"id": "test-id"}

        consumer = MagicMock()
        flow = MagicMock()

        mock_response_producer = AsyncMock()
        flow.side_effect = lambda service_name: mock_response_producer

        # Execute
        await processor.on_request(msg, consumer, flow)

        # 2 messages: streamed chunk, then end_of_session close
        assert mock_response_producer.send.call_count == 2

        chunk_msg = mock_response_producer.send.call_args_list[0][0][0]
        assert chunk_msg.end_of_session is False
        assert chunk_msg.sources == []

        final_msg = mock_response_producer.send.call_args_list[1][0][0]
        assert final_msg.end_of_session is True
        assert final_msg.sources == [
            Source(uri="urn:document:alpha", title="Primer"),
        ]



@pytest.mark.asyncio
@pytest.mark.parametrize("args, extraction, retrieval", [
    ([], 300, 300),
    (["--concept-extraction-timeout", "45"], 45, 300),
    (["--knowledge-retrieval-timeout", "720"], 300, 720),
])
async def test_graph_rag_timeouts_reach_clients(args, extraction, retrieval):
    """Exercise the CLI and the real per-request GraphRag together."""
    import argparse
    from trustgraph.base import PromptResult
    from trustgraph.schema import KnowledgeRetrievalResponse

    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    processor = Processor(taskgroup=MagicMock(), **vars(parser.parse_args(args)))
    clients = {name: AsyncMock() for name in (
        "concept-extraction-request", "knowledge-retrieval-request",
        "triples-request", "prompt-request", "response",
    )}
    extract = clients["concept-extraction-request"].extract
    extract.return_value = ["cat"]
    retrieve = clients["knowledge-retrieval-request"].retrieve
    retrieve.return_value = KnowledgeRetrievalResponse(edges=[], seed_entities=[])
    clients["prompt-request"].prompt.return_value = PromptResult(
        response_type="text", text="Answer",
    )
    flow = MagicMock(side_effect=clients.__getitem__)
    flow.librarian = AsyncMock()
    msg = MagicMock()
    msg.value.return_value = GraphRagQuery(query="What is a cat?")
    msg.properties.return_value = {"id": "timeout-test"}

    await processor.on_request(msg, MagicMock(), flow)

    extract.assert_awaited_once_with("What is a cat?", timeout=extraction)
    assert retrieve.await_args.kwargs["timeout"] == retrieval
    assert clients["response"].send.await_args.args[0].response == "Answer"


@pytest.mark.parametrize("params", [
    {"concept_extraction_timeout": 0},
    {"knowledge_retrieval_timeout": -1},
])
def test_graph_rag_rejects_nonpositive_timeouts(params):
    with pytest.raises(ValueError, match="timeouts must be positive"):
        Processor(taskgroup=MagicMock(), **params)
