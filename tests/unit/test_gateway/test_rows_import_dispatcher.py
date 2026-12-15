"""
Unit tests for rows import dispatcher.

Tests the business logic of rows import dispatcher
while mocking the async producer and websocket components.
"""

import pytest
import json
import asyncio
from unittest.mock import Mock, AsyncMock, patch, MagicMock
from aiohttp import web

from trustgraph.gateway.dispatch.rows_import import RowsImport
from trustgraph.schema import Metadata, ExtractedObject


@pytest.fixture
def mock_backend():
    """Mock backend with async create_producer."""
    backend = Mock()
    backend.create_producer = AsyncMock()
    return backend


@pytest.fixture
def mock_producer():
    """Mock producer with async methods."""
    producer = AsyncMock()
    return producer


@pytest.fixture
def mock_running():
    """Mock Running state handler."""
    running = Mock()
    running.get.return_value = True
    running.stop = Mock()
    return running


@pytest.fixture
def mock_websocket():
    """Mock WebSocket connection."""
    ws = Mock()
    ws.close = AsyncMock()
    return ws


@pytest.fixture
def sample_objects_message():
    """Sample objects message data."""
    return {
        "metadata": {
            "id": "obj-123",
            "user": "testuser",
            "collection": "testcollection"
        },
        "schema_name": "person",
        "values": [{
            "name": "John Doe",
            "age": "30",
            "city": "New York"
        }],
        "confidence": 0.95,
        "source_span": "John Doe, age 30, lives in New York"
    }


@pytest.fixture
def minimal_objects_message():
    """Minimal required objects message data."""
    return {
        "metadata": {
            "id": "obj-456",
            "user": "testuser",
            "collection": "testcollection"
        },
        "schema_name": "simple_schema",
        "values": [{
            "field1": "value1"
        }]
    }


class TestRowsImportInitialization:
    """Test RowsImport initialization."""

    def test_init_stores_references_correctly(self, mock_backend, mock_websocket, mock_running):
        """Test that RowsImport stores all required references."""
        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-objects-queue"
        )

        assert rows_import.ws is mock_websocket
        assert rows_import.running is mock_running
        assert rows_import.backend is mock_backend
        assert rows_import.queue == "test-objects-queue"
        assert rows_import.producer is None


class TestRowsImportLifecycle:
    """Test RowsImport lifecycle methods."""

    @pytest.mark.asyncio
    async def test_start_creates_producer(self, mock_backend, mock_websocket, mock_running, mock_producer):
        """Test that start() creates a producer via backend."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        mock_backend.create_producer.assert_called_once_with(
            topic="test-queue",
            schema=ExtractedObject,
        )
        assert rows_import.producer is mock_producer

    @pytest.mark.asyncio
    async def test_destroy_stops_and_closes_properly(self, mock_backend, mock_websocket, mock_running, mock_producer):
        """Test that destroy() properly closes producer and websocket."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()
        await rows_import.destroy()

        # Verify sequence of operations
        mock_running.stop.assert_called_once()
        mock_producer.close.assert_called_once()
        mock_websocket.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_destroy_handles_none_websocket(self, mock_backend, mock_running, mock_producer):
        """Test that destroy() handles None websocket gracefully."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=None,  # None websocket
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        # Should not raise exception
        await rows_import.destroy()

        mock_running.stop.assert_called_once()
        mock_producer.close.assert_called_once()


class TestRowsImportMessageProcessing:
    """Test RowsImport message processing."""

    @pytest.mark.asyncio
    async def test_receive_processes_full_message_correctly(self, mock_backend, mock_websocket, mock_running, mock_producer, sample_objects_message):
        """Test that receive() processes complete message correctly."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        # Create mock message
        mock_msg = Mock()
        mock_msg.json.return_value = sample_objects_message

        await rows_import.receive(mock_msg)

        # Verify producer.send was called
        mock_producer.send.assert_called_once()

        # Check the ExtractedObject that was sent (single arg)
        sent_object = mock_producer.send.call_args[0][0]
        assert isinstance(sent_object, ExtractedObject)
        assert sent_object.schema_name == "person"
        assert sent_object.values[0]["name"] == "John Doe"
        assert sent_object.values[0]["age"] == "30"
        assert sent_object.confidence == 0.95
        assert sent_object.source_span == "John Doe, age 30, lives in New York"

        # Check metadata
        assert sent_object.metadata.id == "obj-123"
        assert sent_object.metadata.collection == "testcollection"

    @pytest.mark.asyncio
    async def test_receive_handles_minimal_message(self, mock_backend, mock_websocket, mock_running, mock_producer, minimal_objects_message):
        """Test that receive() handles message with minimal required fields."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        # Create mock message
        mock_msg = Mock()
        mock_msg.json.return_value = minimal_objects_message

        await rows_import.receive(mock_msg)

        # Verify producer.send was called
        mock_producer.send.assert_called_once()

        # Get the sent object (single arg)
        sent_object = mock_producer.send.call_args[0][0]
        assert isinstance(sent_object, ExtractedObject)
        assert sent_object.schema_name == "simple_schema"
        assert sent_object.values[0]["field1"] == "value1"
        assert sent_object.confidence == 1.0  # Default value
        assert sent_object.source_span == ""  # Default value

    @pytest.mark.asyncio
    async def test_receive_uses_default_values(self, mock_backend, mock_websocket, mock_running, mock_producer):
        """Test that receive() uses appropriate default values for optional fields."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        # Message without optional fields
        message_data = {
            "metadata": {
                "id": "obj-789",
                "user": "testuser",
                "collection": "testcollection"
            },
            "schema_name": "test_schema",
            "values": [{"key": "value"}]
            # No confidence or source_span
        }

        mock_msg = Mock()
        mock_msg.json.return_value = message_data

        await rows_import.receive(mock_msg)

        # Get the sent object and verify defaults (single arg)
        sent_object = mock_producer.send.call_args[0][0]
        assert sent_object.confidence == 1.0
        assert sent_object.source_span == ""


    @pytest.mark.asyncio
    async def test_receive_preserves_root(self, mock_backend, mock_websocket, mock_running, mock_producer):
        """Test that receive() carries metadata.root through to the message."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        mock_msg = Mock()
        mock_msg.json.return_value = {
            "metadata": {
                "id": "obj-1",
                "root": "doc-1",
                "collection": "testcollection",
            },
            "schema_name": "test_schema",
            "values": [{"key": "value"}],
        }

        await rows_import.receive(mock_msg)

        sent_object = mock_producer.send.call_args[0][0]
        assert sent_object.metadata.root == "doc-1"

    @pytest.mark.asyncio
    async def test_receive_without_root_uses_schema_default(self, mock_backend, mock_websocket, mock_running, mock_producer):
        """Test that a message with no root still imports."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        mock_msg = Mock()
        mock_msg.json.return_value = {
            "metadata": {
                "id": "obj-2",
                "collection": "testcollection",
            },
            "schema_name": "test_schema",
            "values": [{"key": "value"}],
        }

        await rows_import.receive(mock_msg)

        sent_object = mock_producer.send.call_args[0][0]
        assert sent_object.metadata.root == ""


class TestRowsImportRunMethod:
    """Test RowsImport run method."""

    @patch('trustgraph.gateway.dispatch.rows_import.asyncio.sleep')
    @pytest.mark.asyncio
    async def test_run_loops_while_running(self, mock_sleep, mock_backend, mock_websocket, mock_running):
        """Test that run() loops while running.get() returns True."""
        mock_sleep.return_value = None

        # Set up running state to return True twice, then False
        mock_running.get.side_effect = [True, True, False]

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.run()

        # Verify sleep was called twice (for the two True iterations)
        assert mock_sleep.call_count == 2
        mock_sleep.assert_called_with(0.5)

        # Verify websocket was closed
        mock_websocket.close.assert_called_once()

        # Verify websocket was set to None
        assert rows_import.ws is None

    @patch('trustgraph.gateway.dispatch.rows_import.asyncio.sleep')
    @pytest.mark.asyncio
    async def test_run_handles_none_websocket_gracefully(self, mock_sleep, mock_backend, mock_running):
        """Test that run() handles None websocket gracefully."""
        mock_sleep.return_value = None

        mock_running.get.return_value = False  # Exit immediately

        rows_import = RowsImport(
            ws=None,  # None websocket
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        # Should not raise exception
        await rows_import.run()

        # Verify websocket remains None
        assert rows_import.ws is None


class TestRowsImportBatchProcessing:
    """Test RowsImport batch processing functionality."""

    @pytest.fixture
    def batch_objects_message(self):
        """Sample batch objects message data."""
        return {
            "metadata": {
                "id": "batch-001",
                "metadata": [
                    {
                        "s": {"v": "batch-001", "e": False},
                        "p": {"v": "source", "e": False},
                        "o": {"v": "test", "e": False}
                    }
                ],
                "user": "testuser",
                "collection": "testcollection"
            },
            "schema_name": "person",
            "values": [
                {
                    "name": "John Doe",
                    "age": "30",
                    "city": "New York"
                },
                {
                    "name": "Jane Smith",
                    "age": "25",
                    "city": "Boston"
                },
                {
                    "name": "Bob Johnson",
                    "age": "45",
                    "city": "Chicago"
                }
            ],
            "confidence": 0.85,
            "source_span": "Multiple people found in document"
        }

    @pytest.mark.asyncio
    async def test_receive_processes_batch_message_correctly(self, mock_backend, mock_websocket, mock_running, mock_producer, batch_objects_message):
        """Test that receive() processes batch message correctly."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        # Create mock message
        mock_msg = Mock()
        mock_msg.json.return_value = batch_objects_message

        await rows_import.receive(mock_msg)

        # Verify producer.send was called
        mock_producer.send.assert_called_once()

        # Check the ExtractedObject that was sent (single arg)
        sent_object = mock_producer.send.call_args[0][0]
        assert isinstance(sent_object, ExtractedObject)
        assert sent_object.schema_name == "person"

        # Check that all batch values are present
        assert len(sent_object.values) == 3
        assert sent_object.values[0]["name"] == "John Doe"
        assert sent_object.values[0]["age"] == "30"
        assert sent_object.values[0]["city"] == "New York"

        assert sent_object.values[1]["name"] == "Jane Smith"
        assert sent_object.values[1]["age"] == "25"
        assert sent_object.values[1]["city"] == "Boston"

        assert sent_object.values[2]["name"] == "Bob Johnson"
        assert sent_object.values[2]["age"] == "45"
        assert sent_object.values[2]["city"] == "Chicago"

        assert sent_object.confidence == 0.85
        assert sent_object.source_span == "Multiple people found in document"

    @pytest.mark.asyncio
    async def test_receive_handles_empty_batch(self, mock_backend, mock_websocket, mock_running, mock_producer):
        """Test that receive() handles empty batch correctly."""
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        # Message with empty values array
        empty_batch_message = {
            "metadata": {
                "id": "empty-batch-001",
                "user": "testuser",
                "collection": "testcollection"
            },
            "schema_name": "empty_schema",
            "values": []
        }

        mock_msg = Mock()
        mock_msg.json.return_value = empty_batch_message

        await rows_import.receive(mock_msg)

        # Should still send the message
        mock_producer.send.assert_called_once()
        sent_object = mock_producer.send.call_args[0][0]
        assert len(sent_object.values) == 0


class TestRowsImportErrorHandling:
    """Test error handling in RowsImport."""

    @pytest.mark.asyncio
    async def test_receive_propagates_publisher_errors(self, mock_backend, mock_websocket, mock_running, sample_objects_message):
        """Test that receive() propagates producer send errors."""
        mock_producer = AsyncMock()
        mock_producer.send = AsyncMock(side_effect=Exception("Publisher error"))
        mock_backend.create_producer = AsyncMock(return_value=mock_producer)

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        mock_msg = Mock()
        mock_msg.json.return_value = sample_objects_message

        with pytest.raises(Exception, match="Publisher error"):
            await rows_import.receive(mock_msg)

    @pytest.mark.asyncio
    async def test_receive_handles_malformed_json(self, mock_backend, mock_websocket, mock_running):
        """Test that receive() handles malformed JSON appropriately."""
        mock_backend.create_producer = AsyncMock(return_value=AsyncMock())

        rows_import = RowsImport(
            ws=mock_websocket,
            running=mock_running,
            backend=mock_backend,
            queue="test-queue"
        )

        await rows_import.start()

        mock_msg = Mock()
        mock_msg.json.side_effect = json.JSONDecodeError("Invalid JSON", "", 0)

        with pytest.raises(json.JSONDecodeError):
            await rows_import.receive(mock_msg)
