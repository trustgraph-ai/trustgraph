"""
Unit tests for trustgraph.chunking.token
Testing parameter override functionality for chunk-size and chunk-overlap
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from unittest import IsolatedAsyncioTestCase

# Import the service under test
from trustgraph.chunking.token.chunker import Processor
from trustgraph.schema import TextDocument, Chunk, Metadata


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get('id', 'test-service')
        self.specifications = []
        self.pubsub = MagicMock()
        self.taskgroup = params.get('taskgroup', MagicMock())


class TestTokenChunkerSimple(IsolatedAsyncioTestCase):
    """Test Token chunker functionality"""

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_processor_initialization_basic(self):
        """Test basic processor initialization"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 300,
            'chunk_overlap': 20,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        # Act
        processor = Processor(**config)

        # Assert
        assert processor.default_chunk_size == 300
        assert processor.default_chunk_overlap == 20
        assert hasattr(processor, 'encoding')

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
            'chunk_size': 250,  # Default chunk size
            'chunk_overlap': 15,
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
            "chunk-size": 400,  # Override chunk size
            "chunk-overlap": None  # Use default chunk overlap
        }.get(key)

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 250, 15
        )

        # Assert
        assert chunk_size == 400  # Should use overridden value
        assert chunk_overlap == 15  # Should use default value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_document_with_chunk_overlap_override(self):
        """Test chunk_document with chunk-overlap parameter override"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 250,
            'chunk_overlap': 15,  # Default chunk overlap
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
            "chunk-overlap": 25  # Override chunk overlap
        }.get(key)

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 250, 15
        )

        # Assert
        assert chunk_size == 250  # Should use default value
        assert chunk_overlap == 25  # Should use overridden value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunk_document_with_both_parameters_override(self):
        """Test chunk_document with both chunk-size and chunk-overlap overrides"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 250,
            'chunk_overlap': 15,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message and flow
        mock_message = MagicMock()
        mock_consumer = MagicMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 350,    # Override chunk size
            "chunk-overlap": 30   # Override chunk overlap
        }.get(key)

        # Act
        chunk_size, chunk_overlap = await processor.chunk_document(
            mock_message, mock_consumer, mock_flow, 250, 15
        )

        # Assert
        assert chunk_size == 350   # Should use overridden value
        assert chunk_overlap == 30 # Should use overridden value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_uses_flow_parameters(self):
        """Test that on_message method uses parameters from flow"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 250,
            'chunk_overlap': 15,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock message with TextDocument
        mock_message = MagicMock()
        mock_text_doc = MagicMock()
        mock_text_doc.metadata = Metadata(
            id="test-doc-456",
            collection="test-collection"
        )
        mock_text_doc.text = b"This is test document content for token chunking"
        mock_text_doc.document_id = ""  # No librarian fetch needed
        mock_message.value.return_value = mock_text_doc

        # Mock consumer and flow with parameter overrides
        mock_consumer = MagicMock()
        mock_producer = AsyncMock()
        mock_triples_producer = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "chunk-size": 400,
            "chunk-overlap": 40,
            "output": mock_producer,
            "triples": mock_triples_producer,
        }.get(key)
        mock_flow.librarian.save_child_document = AsyncMock(return_value="chunk-id")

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
            'chunk_size': 250,
            'chunk_overlap': 15,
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
            mock_message, mock_consumer, mock_flow, 250, 15
        )

        # Assert
        assert chunk_size == 250   # Should use default value
        assert chunk_overlap == 15 # Should use default value

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_token_chunker_uses_different_defaults(self):
        """Test that token chunker has different defaults than recursive chunker"""
        # Arrange & Act
        config = {
            'id': 'test-chunker',
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Assert - Token chunker should have different defaults
        assert processor.default_chunk_size == 250   # Token chunker default
        assert processor.default_chunk_overlap == 15  # Token chunker default

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_chunks_and_offsets_match_source_text(self):
        """Test chunks are slices of the document and char_offset points at them"""
        # Arrange
        config = {
            'id': 'test-chunker',
            'chunk_size': 10,
            'chunk_overlap': 2,
            'concurrency': 1,
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        text = (
            "The café in Zürich serves crème brûlée 🍮 with coffee ☕. "
            "Visitors from 東京 and मुंबई often stop by after the museum closes."
        )

        mock_message = MagicMock()
        mock_text_doc = MagicMock()
        mock_text_doc.metadata = Metadata(
            id="test-doc-789",
            collection="test-collection"
        )
        mock_text_doc.text = text.encode("utf-8")
        mock_text_doc.document_id = ""
        mock_message.value.return_value = mock_text_doc

        mock_producer = AsyncMock()
        mock_triples_producer = AsyncMock()
        mock_flow = MagicMock()
        mock_flow.side_effect = lambda key: {
            "output": mock_producer,
            "triples": mock_triples_producer,
        }.get(key)

        saved = []

        async def save_child_document(doc_id, content, **kwargs):
            saved.append(content.decode("utf-8"))

        mock_flow.librarian.save_child_document = save_child_document

        offsets = []

        def capture_triples(**kwargs):
            offsets.append(kwargs["char_offset"])
            return []

        # Act
        with patch(
            'trustgraph.chunking.token.chunker.derived_entity_triples',
            side_effect=capture_triples,
        ):
            await processor.on_message(mock_message, MagicMock(), mock_flow)

        # Assert
        assert len(saved) > 2
        for offset, chunk in zip(offsets, saved):
            assert "\ufffd" not in chunk
            assert text[offset:offset + len(chunk)] == chunk

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_split_text_allows_special_token_literals(self):
        """Test literal special token strings like <|endoftext|> do not raise ValueError"""
        processor = Processor(
            id='test-chunker', chunk_size=10, chunk_overlap=2,
            concurrency=1, taskgroup=AsyncMock(),
        )
        text = "Header <|endoftext|> body <|endofprompt|> footer"
        chunks = processor.split_text(text, 10, 2)
        assert chunks
        assert "<|endoftext|>" in "".join(chunks)

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_split_by_tokens_skips_empty_multibyte_slices(self):
        """Test multi-token Unicode characters never produce empty chunks"""
        processor = Processor(
            id='test-chunker', chunk_size=2, chunk_overlap=0,
            concurrency=1, taskgroup=AsyncMock(),
        )
        text = "\U0001f600\U0001f389\U0001f680"
        chunks = processor._split_by_tokens(text, 2, 0)
        assert all(chunk != "" for _, chunk in chunks)
        assert "".join(chunk for _, chunk in chunks) == text
        for offset, chunk in chunks:
            assert text[offset:offset + len(chunk)] == chunk

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_split_by_tokens_rejects_invalid_size_or_overlap(self):
        """Test non-positive chunk_size or overlap >= chunk_size raises instead of looping"""
        processor = Processor(
            id='test-chunker', chunk_size=10, chunk_overlap=2,
            concurrency=1, taskgroup=AsyncMock(),
        )
        with pytest.raises(ValueError, match="chunk_size"):
            processor.split_text("hello world", 0, 0)
        with pytest.raises(ValueError, match="chunk_overlap"):
            processor.split_text("hello world", 5, 5)
        with pytest.raises(ValueError, match="chunk_overlap"):
            processor.split_text("hello world", 5, -1)


if __name__ == '__main__':
    pytest.main([__file__])