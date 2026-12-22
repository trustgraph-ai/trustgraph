"""
Unit tests for trustgraph.chunking.recursive
Testing parameter override functionality for chunk-size and chunk-overlap
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

# Import the service under test
from trustgraph.chunking.recursive.chunker import Processor
from trustgraph.provenance import TG_CHAR_OFFSET, TG_CHAR_LENGTH
from trustgraph.schema import TextDocument, Chunk, Metadata, ChunkerRequest


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get('id', 'test-service')
        self.specifications = []
        self.pubsub = MagicMock()
        self.taskgroup = params.get('taskgroup', MagicMock())


class TestRecursiveChunkerSimple(IsolatedAsyncioTestCase):
    """Test Recursive chunker functionality"""

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_processor_initialization_basic(self):
        """Test basic processor initialization"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 1500,
            'chunk_overlap': 150,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_chunk_size == 1500
        assert processor.default_chunk_overlap == 150

        # Verify parameter specs are registered
        param_specs = [spec for spec in processor.specifications
                      if hasattr(spec, 'name') and spec.name in ['chunk-size', 'chunk-overlap']]
        assert len(param_specs) == 2

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_document_with_chunk_size_override(self):
        """Test chunk_document with chunk-size parameter override"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 1000,  # Default chunk size
            'chunk_overlap': 100,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message and flow
        mock_message = MagicMock()
        mock_consumer = MagicMock()
        # Flow exposes parameter lookup via __call__: flow("chunk-size")
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 2000,  # Override chunk size
            "chunk-overlap": None  # Use default chunk overlap
        }.get(key)

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 1000, 100
        )

        # Assert
        assert chunk_size == 2000  # Should use overridden value
        assert chunk_overlap == 100  # Should use default value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_document_with_chunk_overlap_override(self):
        """Test chunk_document with chunk-overlap parameter override"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 1000,
            'chunk_overlap': 100,  # Default chunk overlap
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message and flow
        mock_message = MagicMock()
        mock_consumer = MagicMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": None,  # Use default chunk size
            "chunk-overlap": 200  # Override chunk overlap
        }.get(key)

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 1000, 100
        )

        # Assert
        assert chunk_size == 1000  # Should use default value
        assert chunk_overlap == 200  # Should use overridden value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_document_with_both_parameters_override(self):
        """Test chunk_document with both chunk-size and chunk-overlap overrides"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 1000,
            'chunk_overlap': 100,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message and flow
        mock_message = MagicMock()
        mock_consumer = MagicMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 1500,    # Override chunk size
            "chunk-overlap": 150   # Override chunk overlap
        }.get(key)

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 1000, 100
        )

        # Assert
        assert chunk_size == 1500   # Should use overridden value
        assert chunk_overlap == 150 # Should use overridden value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_uses_flow_parameters(self):
        """Test that on_message method uses parameters from flow"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 1000,
            'chunk_overlap': 100,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message with TextDocument
        mock_message = MagicMock()
        mock_text_doc = MagicMock()
        mock_text_doc.metadata = Metadata(
            id="test-doc-123",
            collection="test-collection"
        )
        mock_text_doc.text = b"This is test document content"
        mock_text_doc.document_id = ""  # No librarian fetch needed
        mock_message.value.return_value = mock_text_doc

        # Mock consumer and flow with parameter overrides
        mock_consumer = MagicMock()
        mock_producer = AsyncMock()
        mock_triples_producer = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 1500,
            "chunk-overlap": 150,
            "output": mock_producer,
            "triples": mock_triples_producer,
        }.get(key)
        mock_flow.librarian.save_child_document = AsyncMock(return_value="mock-doc-id")

        # Act
        await processor.on_message(mock_message, mock_consumer, mock_flow)

        # Assert - chunk was sent to output
        mock_producer.send.assert_called_once()
        sent_chunk = mock_producer.send.call_args[0][0]
        assert isinstance(sent_chunk, Chunk)

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_document_with_no_overrides(self):
        """Test chunk_document when no parameters are overridden (flow returns None)"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 1000,
            'chunk_overlap': 100,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message and flow that returns None for all parameters
        mock_message = MagicMock()
        mock_consumer = MagicMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: None  # No overrides

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 1000, 100
        )

        # Assert
        assert chunk_size == 1000   # Should use default value
        assert chunk_overlap == 100 # Should use default value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_request_reports_offsets_into_source_text(self):
        """Test on_chunk_request char_offset points at each chunk in the document"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 60,
            'chunk_overlap': 20,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        text = " ".join(f"word{i:02d}" for i in range(40))

        mock_message = MagicMock()
        mock_message.properties.return_value = {"id": "req-1"}
        mock_message.value.return_value = ChunkerRequest(
            document_id="doc-1", chunk_size=60, chunk_overlap=20,
        )

        saved = {}

        async def save_child_document(doc_id, content, **kwargs):
            saved[doc_id] = content.decode("utf-8")

        mock_response = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: mock_response
        mock_flow.librarian.fetch_document_text = AsyncMock(return_value=text)
        mock_flow.librarian.save_child_document = save_child_document

        # Act
        await processor.on_chunk_request(mock_message, MagicMock(), mock_flow)

        # Assert
        responses = [
            c[0][0] for c in mock_response.send.call_args_list
            if not c[0][0].end_of_stream
        ]
        assert len(responses) > 2
        for r in responses:
            chunk = saved[r.document_id]
            assert text[r.char_offset:r.char_offset + r.char_length] == chunk

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_request_offset_of_chunk_also_inside_previous_chunk(self):
        """Test a chunk whose text also occurs in the previous chunk gets its own offset"""
        # Arrange
        processor = Processor(
            id='test-chunker', chunk_size=2, chunk_overlap=1,
            concurrency=1, taskgroup=AsyncMock(),
        )

        text = "ab\n\nb"

        mock_message = MagicMock()
        mock_message.properties.return_value = {"id": "req-1"}
        mock_message.value.return_value = ChunkerRequest(
            document_id="doc-1", chunk_size=2, chunk_overlap=1,
        )

        mock_response = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: mock_response
        mock_flow.librarian.fetch_document_text = AsyncMock(return_value=text)
        mock_flow.librarian.save_child_document = AsyncMock()

        # Act
        await processor.on_chunk_request(mock_message, MagicMock(), mock_flow)

        # Assert
        offsets = [
            c[0][0].char_offset for c in mock_response.send.call_args_list
            if not c[0][0].end_of_stream
        ]
        assert offsets == [0, 4]

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_request_inline_text_saves_standalone_chunks(self):
        """Test on_chunk_request with inline text chunks without fetching from librarian"""
        config = {
            'id': 'test-chunker',
            'chunk_size': 60,
            'chunk_overlap': 20,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        text = " ".join(f"word{i:02d}" for i in range(40))

        mock_message = MagicMock()
        mock_message.properties.return_value = {"id": "req-inline-1"}
        mock_message.value.return_value = ChunkerRequest(
            text=text, chunk_size=60, chunk_overlap=20,
        )

        saved = {}

        async def save_document(doc_id, content, **kwargs):
            saved[doc_id] = content.decode("utf-8")

        mock_response = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: mock_response
        mock_flow.librarian.fetch_document_text = AsyncMock()
        mock_flow.librarian.save_child_document = AsyncMock()
        mock_flow.librarian.save_document = save_document

        await processor.on_chunk_request(mock_message, MagicMock(), mock_flow)

        mock_flow.librarian.fetch_document_text.assert_not_called()
        mock_flow.librarian.save_child_document.assert_not_called()

        all_sent = [c[0][0] for c in mock_response.send.call_args_list]
        assert all_sent[-1].end_of_stream is True
        assert all_sent[-1].error is None

        responses = [r for r in all_sent if not r.end_of_stream]
        assert len(responses) > 2
        for r in responses:
            chunk = saved[r.document_id]
            assert text[r.char_offset:r.char_offset + r.char_length] == chunk

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_reports_offsets_into_source_text(self):
        """Test on_message provenance char_offset points at each chunk in the document"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 60,
            'chunk_overlap': 20,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        text = (
            "Intro section.\n\n"
            + " ".join(f"word{i:02d}" for i in range(40))
        )

        mock_message = MagicMock()
        mock_text_doc = MagicMock()
        mock_text_doc.metadata = Metadata(
            id="doc-1",
            collection="test-collection",
        )
        mock_text_doc.text = text.encode("utf-8")
        mock_text_doc.document_id = ""
        mock_message.value.return_value = mock_text_doc

        mock_output = AsyncMock()
        mock_triples = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 60,
            "chunk-overlap": 20,
            "output": mock_output,
            "triples": mock_triples,
        }.get(key)
        mock_flow.librarian.save_child_document = AsyncMock()

        # Act
        await processor.on_message(mock_message, MagicMock(), mock_flow)

        # Assert
        sent_chunks = [c[0][0] for c in mock_output.send.call_args_list]
        sent_triples = [c[0][0] for c in mock_triples.send.call_args_list]
        assert len(sent_chunks) > 2
        assert len(sent_triples) == len(sent_chunks)

        for chunk_msg, triples_msg in zip(sent_chunks, sent_triples):
            chunk_text = chunk_msg.chunk.decode("utf-8")
            preds = {t.p.iri: t.o.value for t in triples_msg.triples}
            offset = int(preds[TG_CHAR_OFFSET])
            length = int(preds[TG_CHAR_LENGTH])
            assert offset >= 0
            assert text[offset:offset + length] == chunk_text

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_short_section_non_negative_offsets(self):
        """Test on_message never produces negative char_offset when chunk_length < chunk_overlap"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 100,
            'chunk_overlap': 50,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        text = "Short.\n\n" + "a" * 100

        mock_message = MagicMock()
        mock_text_doc = MagicMock()
        mock_text_doc.metadata = Metadata(
            id="doc-short",
            collection="test-collection",
        )
        mock_text_doc.text = text.encode("utf-8")
        mock_text_doc.document_id = ""
        mock_message.value.return_value = mock_text_doc

        mock_output = AsyncMock()
        mock_triples = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 100,
            "chunk-overlap": 50,
            "output": mock_output,
            "triples": mock_triples,
        }.get(key)
        mock_flow.librarian.save_child_document = AsyncMock()

        # Act
        await processor.on_message(mock_message, MagicMock(), mock_flow)

        # Assert
        sent_chunks = [c[0][0] for c in mock_output.send.call_args_list]
        sent_triples = [c[0][0] for c in mock_triples.send.call_args_list]
        assert len(sent_chunks) == 2
        assert len(sent_triples) == 2

        offsets = []
        for chunk_msg, triples_msg in zip(sent_chunks, sent_triples):
            chunk_text = chunk_msg.chunk.decode("utf-8")
            preds = {t.p.iri: t.o.value for t in triples_msg.triples}
            offset = int(preds[TG_CHAR_OFFSET])
            length = int(preds[TG_CHAR_LENGTH])
            assert offset >= 0
            assert text[offset:offset + length] == chunk_text
            offsets.append(offset)

        assert offsets == [0, 8]

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_overlap_does_not_push_chunk_past_chunk_size(self):
        """Test carried-over overlap is trimmed so chunks stay within chunk_size"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 10,
            'chunk_overlap': 5,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Act
        chunks = processor.split_text("aaaa bbbb ccccccccc", 10, 5)

        # Assert
        assert chunks == ["aaaa bbbb", "ccccccccc"]
        assert all(len(c) <= 10 for c in chunks)


if __name__ == '__main__':
    pytest.main([__file__])