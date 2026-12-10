"""
Unit tests for trustgraph.decoding.pdf.pdf_decoder
"""

import base64
import errno
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch, call
from unittest import IsolatedAsyncioTestCase

import pytest

from trustgraph.decoding.pdf.pdf_decoder import Processor
from trustgraph.schema import Document, TextDocument, Metadata


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get('id', 'test-service')
        self.specifications = []
        self.pubsub = MagicMock()
        self.taskgroup = params.get('taskgroup', MagicMock())


class TestPdfDecoderProcessor(IsolatedAsyncioTestCase):
    """Test PDF decoder processor functionality"""

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_processor_initialization(self):
        """Test PDF decoder processor initialization"""
        config = {
            'id': 'test-pdf-decoder',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Check consumer spec
        consumer_specs = [s for s in processor.specifications if hasattr(s, 'handler')]
        assert len(consumer_specs) >= 1
        assert consumer_specs[0].name == "input"
        assert consumer_specs[0].schema == Document

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_success(self, mock_pdf_reader_class):
        """Test successful PDF processing"""
        # Mock PDF content
        pdf_content = b"%PDF-1.7\nfake pdf content"
        pdf_base64 = base64.b64encode(pdf_content).decode('utf-8')

        # Mock PdfReader
        mock_reader = MagicMock()
        mock_page1 = MagicMock()
        mock_page1.extract_text.return_value = "Page 1 content"
        mock_page2 = MagicMock()
        mock_page2.extract_text.return_value = "Page 2 content"
        mock_reader.pages = [mock_page1, mock_page2]
        mock_pdf_reader_class.return_value = mock_reader

        # Mock message
        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, data=pdf_base64)
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        # Mock flow - separate mocks for output and triples
        mock_output_flow = AsyncMock()
        mock_triples_flow = AsyncMock()
        mock_flow = MagicMock(side_effect=lambda name: {
            "output": mock_output_flow,
            "triples": mock_triples_flow,
        }.get(name))
        mock_flow.librarian.save_child_document = AsyncMock(return_value="mock-doc-id")

        config = {
            'id': 'test-pdf-decoder',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        await processor.on_message(mock_msg, None, mock_flow)

        # Verify output was sent for each page
        assert mock_output_flow.send.call_count == 2
        # Verify triples were sent for each page (provenance)
        assert mock_triples_flow.send.call_count == 2

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_handles_invalid_pdf_gracefully(self, mock_pdf_reader_class):
        """Test that invalid content is handled gracefully with no output"""
        html_content = b"<html><body>Not found</body></html>"
        html_base64 = base64.b64encode(html_content)

        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, document_id="doc-123")
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        mock_output_flow = AsyncMock()
        mock_triples_flow = AsyncMock()
        mock_flow = MagicMock(side_effect=lambda name: {
            "output": mock_output_flow,
            "triples": mock_triples_flow,
        }.get(name))
        mock_flow.librarian.fetch_document_metadata = AsyncMock(
            return_value=MagicMock(kind="application/pdf")
        )
        mock_flow.librarian.fetch_document_content = AsyncMock(
            return_value=html_base64
        )
        mock_flow.librarian.save_child_document = AsyncMock()

        config = {
            'id': 'test-pdf-decoder',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        await processor.on_message(mock_msg, None, mock_flow)

        # Rejected by %PDF- header check before invoking PdfReader
        mock_pdf_reader_class.assert_not_called()
        # No output or triples emitted on failure
        mock_output_flow.send.assert_not_called()
        mock_triples_flow.send.assert_not_called()
        mock_flow.librarian.save_child_document.assert_not_called()

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    def test_decode_pages_rejects_non_pdf_header(self, mock_pdf_reader_class):
        """Test that decode_pages raises ValueError on non-PDF content"""
        processor = Processor(id='test-pdf-decoder', taskgroup=AsyncMock())

        with pytest.raises(ValueError, match="missing %PDF- header"):
            list(processor.decode_pages(b'{"not": "a pdf"}'))

        with pytest.raises(ValueError, match="missing %PDF- header"):
            list(processor.decode_pages(b""))

        mock_pdf_reader_class.assert_not_called()

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_empty_pdf(self, mock_pdf_reader_class):
        """Test handling of empty PDF"""
        pdf_content = b"%PDF-1.7\nfake pdf content"
        pdf_base64 = base64.b64encode(pdf_content).decode('utf-8')

        mock_reader = MagicMock()
        mock_reader.pages = []
        mock_pdf_reader_class.return_value = mock_reader

        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, data=pdf_base64)
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        mock_output_flow = AsyncMock()
        mock_flow = MagicMock(return_value=mock_output_flow)

        config = {
            'id': 'test-pdf-decoder',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        await processor.on_message(mock_msg, None, mock_flow)

        mock_output_flow.send.assert_not_called()

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_unicode_content(self, mock_pdf_reader_class):
        """Test handling of unicode content in PDF"""
        pdf_content = b"%PDF-1.7\nfake pdf content"
        pdf_base64 = base64.b64encode(pdf_content).decode('utf-8')

        mock_reader = MagicMock()
        mock_page = MagicMock()
        mock_page.extract_text.return_value = "Page with unicode: 你好世界 🌍"
        mock_reader.pages = [mock_page]
        mock_pdf_reader_class.return_value = mock_reader

        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, data=pdf_base64)
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        # Mock flow - separate mocks for output and triples
        mock_output_flow = AsyncMock()
        mock_triples_flow = AsyncMock()
        mock_flow = MagicMock(side_effect=lambda name: {
            "output": mock_output_flow,
            "triples": mock_triples_flow,
        }.get(name))
        mock_flow.librarian.save_child_document = AsyncMock(return_value="mock-doc-id")

        config = {
            'id': 'test-pdf-decoder',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        await processor.on_message(mock_msg, None, mock_flow)

        mock_output_flow.send.assert_called_once()
        call_args = mock_output_flow.send.call_args[0][0]
        # PDF decoder now forwards document_id with UUID-based URN
        assert call_args.document_id.startswith("urn:page:")
        assert call_args.text == "Page with unicode: 你好世界 🌍".encode("utf-8")

    @patch('trustgraph.base.async_processor.get_async_pubsub')
    def test_decode_pages_removes_temp_file_when_write_fails(self, _mock_pubsub):
        processor = Processor(id='test-pdf-decoder', taskgroup=AsyncMock())

        with tempfile.TemporaryDirectory() as directory:
            temp_file = tempfile.NamedTemporaryFile(
                dir=directory, suffix='.pdf', delete=False
            )
            temp_path = Path(temp_file.name)
            write_error = OSError(errno.ENOSPC, 'No space left on device')
            with (
                patch('trustgraph.decoding.pdf.pdf_decoder.tempfile.NamedTemporaryFile',
                      return_value=temp_file),
                patch.object(temp_file, 'write', side_effect=write_error),
            ):
                with pytest.raises(OSError) as error:
                    list(processor.decode_pages(b'%PDF-1.7\n'))

            assert error.value is write_error
            assert not temp_path.exists()

    @patch('trustgraph.base.flow_processor.FlowProcessor.add_args')
    def test_add_args(self, mock_parent_add_args):
        """Test add_args calls parent method"""
        mock_parser = MagicMock()
        Processor.add_args(mock_parser)
        mock_parent_add_args.assert_called_once_with(mock_parser)

    @patch('trustgraph.decoding.pdf.pdf_decoder.Processor.launch')
    def test_run(self, mock_launch):
        """Test run function"""
        from trustgraph.decoding.pdf.pdf_decoder import run
        run()
        mock_launch.assert_called_once_with("document-decoder",
            "\nSimple decoder, accepts PDF documents on input, outputs pages from the\nPDF document as text as separate output objects.\n\nSupports both inline document data and fetching from librarian via Pulsar\nfor large documents.\n")

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_handles_fetch_blob_error_gracefully(self, mock_pdf_reader_class):
        """Test that librarian/base64 errors during fetch_blob are handled without raising"""
        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, document_id="doc-missing")
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        mock_output_flow = AsyncMock()
        mock_triples_flow = AsyncMock()
        mock_flow = MagicMock(side_effect=lambda name: {
            "output": mock_output_flow,
            "triples": mock_triples_flow,
        }.get(name))
        mock_flow.librarian.fetch_document_metadata = AsyncMock(
            side_effect=RuntimeError("Document not found")
        )

        processor = Processor(id='test-pdf-decoder', taskgroup=AsyncMock())

        await processor.on_message(mock_msg, None, mock_flow)

        mock_pdf_reader_class.assert_not_called()
        mock_output_flow.send.assert_not_called()
        mock_triples_flow.send.assert_not_called()

    @patch('trustgraph.decoding.pdf.pdf_decoder.PdfReader')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_handles_invalid_base64_gracefully(self, mock_pdf_reader_class):
        """Test that invalid inline base64 data does not escape on_message"""
        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, data="not!valid!base64!!!")
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        mock_output_flow = AsyncMock()
        mock_flow = MagicMock(return_value=mock_output_flow)

        processor = Processor(id='test-pdf-decoder', taskgroup=AsyncMock())

        await processor.on_message(mock_msg, None, mock_flow)

        mock_pdf_reader_class.assert_not_called()
        mock_output_flow.send.assert_not_called()


if __name__ == '__main__':
    pytest.main([__file__])
