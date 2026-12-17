"""
Unit test for DocumentRAG service parameter passing fix.
Tests that the collection parameter from the message is correctly
passed to the DocumentRag.query() method.
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch, ANY

from trustgraph.base.document_rag_client import DocumentRagClient
from trustgraph.retrieval.document_rag.rag import Processor
from trustgraph.schema import DocumentRagQuery, DocumentRagResponse


class TestDocumentRagService:
    """Test DocumentRAG service parameter passing"""

    @patch('trustgraph.retrieval.document_rag.rag.DocumentRag')
    @pytest.mark.asyncio
    async def test_collection_parameter_passed_to_query(self, mock_document_rag_class):
        """
        Test that collection from message is passed to DocumentRag.query().

        This is a regression test for the bug where the collection parameter
        was ignored, causing wrong collection names like 'd_trustgraph_default_384'
        instead of one that reflects the requested collection.
        """
        # Setup processor
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10
        )

        # Setup mock DocumentRag instance
        mock_rag_instance = AsyncMock()
        mock_document_rag_class.return_value = mock_rag_instance
        mock_rag_instance.query.return_value = ("test response", {"in_token": None, "out_token": None, "model": None})

        # Setup message with custom collection
        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="test query",
            collection="test_coll_1",  # Custom collection (not default "default")
            doc_limit=5
        )
        msg.properties.return_value = {"id": "test-id"}
        
        # Setup flow mock
        consumer = MagicMock()
        flow = MagicMock()
        
        # Mock flow to return AsyncMock for clients and response producer
        mock_producer = AsyncMock()
        def flow_router(service_name):
            if service_name == "response":
                return mock_producer
            return AsyncMock()  # embeddings, doc-embeddings, prompt clients
        flow.side_effect = flow_router
        
        # Execute
        await processor.on_request(msg, consumer, flow)
        
        # Verify: DocumentRag.query was called with correct parameters
        mock_rag_instance.query.assert_called_once_with(
            "test query",
            workspace=ANY,            # Workspace comes from flow.workspace (mock)
            collection="test_coll_1", # Must be from message, not hardcoded default
            doc_limit=5,
            fetch_limit=0,            # Unset -> core derives the candidate pool
            explain_callback=ANY,     # Explainability callback is always passed
            save_answer_callback=ANY, # Librarian save callback is always passed
            parent_uri="",            # Provenance linkage URI
        )
        
        # Verify response was sent
        mock_producer.send.assert_called_once()
        sent_response = mock_producer.send.call_args[0][0]
        assert isinstance(sent_response, DocumentRagResponse)
        assert sent_response.response == "test response"
        assert sent_response.error is None

    @patch('trustgraph.retrieval.document_rag.rag.DocumentRag')
    @pytest.mark.asyncio
    async def test_non_streaming_mode_sets_end_of_stream_true(self, mock_document_rag_class):
        """
        Test that non-streaming mode sets end_of_stream=True in response.

        This is a regression test for the bug where non-streaming responses
        didn't set end_of_stream, causing clients to hang waiting for more data.
        """
        # Setup processor
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10
        )

        # Setup mock DocumentRag instance
        mock_rag_instance = AsyncMock()
        mock_document_rag_class.return_value = mock_rag_instance
        mock_rag_instance.query.return_value = ("A document about cats.", {"in_token": None, "out_token": None, "model": None})

        # Setup message with non-streaming request
        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="What is a cat?",
            collection="default",
            doc_limit=10,
            streaming=False  # Non-streaming mode
        )
        msg.properties.return_value = {"id": "test-id"}

        # Setup flow mock
        consumer = MagicMock()
        flow = MagicMock()

        mock_producer = AsyncMock()
        def flow_router(service_name):
            if service_name == "response":
                return mock_producer
            return AsyncMock()
        flow.side_effect = flow_router

        # Execute
        await processor.on_request(msg, consumer, flow)

        # Verify: response was sent with end_of_stream=True
        mock_producer.send.assert_called_once()
        sent_response = mock_producer.send.call_args[0][0]
        assert isinstance(sent_response, DocumentRagResponse)
        assert sent_response.response == "A document about cats."
        assert sent_response.end_of_stream is True, "Non-streaming response must have end_of_stream=True"
        assert sent_response.end_of_session is True
        assert sent_response.error is None

    def test_fetch_chunk_timeout_defaults_to_120(self):
        """Processor without fetch_chunk_timeout override uses default of 120."""
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10
        )
        assert processor.fetch_chunk_timeout == 120

    def test_fetch_chunk_timeout_uses_overridden_value(self):
        """Processor with fetch_chunk_timeout override stores that value."""
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10,
            fetch_chunk_timeout=45
        )
        assert processor.fetch_chunk_timeout == 45

    @patch('trustgraph.retrieval.document_rag.rag.DocumentRag')
    @pytest.mark.asyncio
    async def test_fetch_chunk_uses_configured_timeout(self, mock_document_rag_class):
        """
        Test that the fetch_chunk closure built in on_request calls
        flow.librarian.fetch_document_text with the configured
        fetch_chunk_timeout, not the old hardcoded 120.
        """
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10,
            fetch_chunk_timeout=45
        )

        mock_rag_instance = AsyncMock()
        mock_document_rag_class.return_value = mock_rag_instance
        mock_rag_instance.query.return_value = (
            "test response", {"in_token": None, "out_token": None, "model": None})

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="test query",
            collection="default",
            doc_limit=5
        )
        msg.properties.return_value = {"id": "test-id"}

        consumer = MagicMock()
        flow = MagicMock()
        flow.librarian.fetch_document_text = AsyncMock(return_value="chunk text")

        mock_producer = AsyncMock()

        def flow_router(service_name):
            if service_name == "response":
                return mock_producer
            return AsyncMock()
        flow.side_effect = flow_router

        await processor.on_request(msg, consumer, flow)

        # Retrieve the fetch_chunk callable that on_request built and passed into DocumentRag(...)
        fetch_chunk = mock_document_rag_class.call_args.kwargs["fetch_chunk"]
        await fetch_chunk("some-chunk-id")

        flow.librarian.fetch_document_text.assert_called_once_with(
            document_id="some-chunk-id", timeout=45,
        )

    @patch('trustgraph.retrieval.document_rag.rag.DocumentRag')
    @pytest.mark.asyncio
    async def test_non_streaming_response_sets_message_type_chunk_and_roundtrips_client(
        self, mock_document_rag_class
    ):
        """
        Regression test: non-streaming DocumentRagResponse must set
        message_type="chunk" so DocumentRagClient.rag() collects the answer
        instead of silently dropping it and returning "".
        """
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10,
        )

        mock_rag_instance = AsyncMock()
        mock_document_rag_class.return_value = mock_rag_instance
        mock_rag_instance.query.return_value = (
            "A document about cats.",
            {"in_token": 10, "out_token": 5, "model": "test-model"},
        )

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="What is a cat?",
            collection="default",
            doc_limit=10,
            streaming=False,
        )
        msg.properties.return_value = {"id": "test-id"}

        consumer = MagicMock()
        flow = MagicMock()
        mock_producer = AsyncMock()

        def flow_router(service_name):
            if service_name == "response":
                return mock_producer
            return AsyncMock()

        flow.side_effect = flow_router

        await processor.on_request(msg, consumer, flow)

        mock_producer.send.assert_called_once()
        sent_response = mock_producer.send.call_args[0][0]
        assert isinstance(sent_response, DocumentRagResponse)
        assert sent_response.message_type == "chunk"
        assert sent_response.end_of_stream is True
        assert sent_response.end_of_session is True

        # Round-trip through DocumentRagClient.rag() to verify the client
        # actually accumulates the response and terminates on end_of_session.
        client = DocumentRagClient()
        recipient_done = None

        async def fake_request(req, timeout=600, recipient=None):
            nonlocal recipient_done
            recipient_done = await recipient(sent_response)

        client.request = fake_request

        answer = await client.rag("What is a cat?")
        assert answer == "A document about cats."
        assert recipient_done is True

    @pytest.mark.parametrize("streaming", [False, True])
    @patch('trustgraph.retrieval.document_rag.rag.DocumentRag')
    @pytest.mark.asyncio
    async def test_error_response_sets_end_of_session_true(
        self, mock_document_rag_class, streaming
    ):
        """
        Regression test: error responses must set end_of_session=True in both
        streaming and non-streaming modes so callers do not hang waiting for
        session completion.
        """
        processor = Processor(
            taskgroup=MagicMock(),
            id="test-processor",
            doc_limit=10,
        )

        mock_rag_instance = AsyncMock()
        mock_document_rag_class.return_value = mock_rag_instance
        mock_rag_instance.query.side_effect = RuntimeError("retrieval failed")

        msg = MagicMock()
        msg.value.return_value = DocumentRagQuery(
            query="What is a cat?",
            collection="default",
            doc_limit=10,
            streaming=streaming,
        )
        msg.properties.return_value = {"id": "test-id"}

        consumer = MagicMock()
        flow = MagicMock()
        mock_producer = AsyncMock()

        def flow_router(service_name):
            if service_name == "response":
                return mock_producer
            return AsyncMock()

        flow.side_effect = flow_router

        await processor.on_request(msg, consumer, flow)

        mock_producer.send.assert_called_once()
        sent_response = mock_producer.send.call_args[0][0]
        assert isinstance(sent_response, DocumentRagResponse)
        assert sent_response.response is None
        assert sent_response.error is not None
        assert sent_response.error.type == "document-rag-error"
        assert sent_response.error.message == "retrieval failed"
        assert sent_response.end_of_session is True
        assert sent_response.end_of_stream is streaming
