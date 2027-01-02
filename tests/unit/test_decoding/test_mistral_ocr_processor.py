"""
Unit tests for trustgraph.decoding.mistral_ocr.processor
"""

import pytest
import base64
import uuid
from unittest.mock import AsyncMock, MagicMock, patch, Mock
from unittest import IsolatedAsyncioTestCase
from io import BytesIO
from pypdf import PdfWriter

from trustgraph.decoding.mistral_ocr.processor import Processor
from trustgraph.schema import Document, TextDocument, Metadata, Triples


class MockAsyncProcessor:
    def __init__(self, **params):
        self.config_handlers = []
        self.id = params.get('id', 'test-service')
        self.specifications = []
        self.pubsub = MagicMock()
        self.taskgroup = params.get('taskgroup', MagicMock())


class TestMistralOcrProcessor(IsolatedAsyncioTestCase):
    """Test Mistral OCR processor functionality"""

    def test_rejects_non_pdf_before_parsing_or_upload(self):
        processor = Processor.__new__(Processor)
        processor.mistral = MagicMock()
        with patch("trustgraph.decoding.mistral_ocr.processor.PdfReader") as reader:
            for blob in (b"", b'{"message": "not a PDF"}', b"x" * 1024 + b"%PDF-"):
                with self.subTest(size=len(blob)):
                    with self.assertRaisesRegex(ValueError, "missing %PDF- header"):
                        list(processor.decode_pages(blob, "application/pdf"))
            reader.assert_not_called()
        processor.mistral.files.upload.assert_not_called()

    async def test_bad_pdf_does_not_block_next_decode_request(self):
        processor = Processor.__new__(Processor)
        processor.unique_id = "test"
        processor.mistral = MagicMock()
        processor.mistral.ocr.process.return_value.pages = [
            Mock(markdown="page text", images=[]),
        ]

        pdf = PdfWriter()
        pdf.add_blank_page(width=72, height=72)
        buf = BytesIO()
        pdf.write(buf)
        processor._fetch_from_librarian = AsyncMock(side_effect=[
            (b"private document text", "application/pdf"),
            (buf.getvalue(), "application/pdf"),
        ])
        flow = MagicMock()
        flow.librarian.save_child_document = AsyncMock()
        response = flow.return_value.send = AsyncMock()
        msg = MagicMock()
        msg.value.return_value.mode = "page"
        msg.value.return_value.document_id = "bad"
        msg.properties.return_value = {"id": "first"}

        await processor.on_decode_request(msg, None, flow)

        response.assert_awaited_once()
        failure = response.await_args.args[0]
        self.assertTrue(failure.end_of_stream)
        self.assertEqual(failure.error.type, "document-decode-error")
        self.assertIn("missing %PDF- header", failure.error.message)
        self.assertNotIn("private document text", failure.error.message)
        processor.mistral.files.upload.assert_not_called()
        flow.librarian.save_child_document.assert_not_awaited()

        response.reset_mock()
        msg.value.return_value.document_id = "good"
        msg.properties.return_value = {"id": "second"}
        await processor.on_decode_request(msg, None, flow)

        processor.mistral.files.upload.assert_called_once()
        flow.librarian.save_child_document.assert_awaited_once()
        page, end = response.await_args_list
        self.assertEqual(page.args[0].page, 1)
        self.assertEqual(page.kwargs["properties"], {"id": "second"})
        self.assertTrue(end.args[0].end_of_stream)
        self.assertIsNone(end.args[0].error)

    @patch('trustgraph.decoding.mistral_ocr.processor.Mistral')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_processor_initialization_with_api_key(
        self, mock_mistral_class
    ):
        """Test Mistral OCR processor initialization with API key"""
        mock_mistral_class.return_value = MagicMock()

        config = {
            'id': 'test-mistral-ocr',
            'api_key': 'test-api-key',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        mock_mistral_class.assert_called_once_with(api_key='test-api-key')

        # Check specs registered: input consumer, output producer, triples producer
        consumer_specs = [s for s in processor.specifications if hasattr(s, 'handler')]
        assert len(consumer_specs) >= 1
        assert consumer_specs[0].name == "input"
        assert consumer_specs[0].schema == Document

    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_processor_initialization_without_api_key(
        self
    ):
        """Test Mistral OCR processor initialization without API key raises error"""
        config = {
            'id': 'test-mistral-ocr',
            'taskgroup': AsyncMock()
        }

        with pytest.raises(RuntimeError, match="Mistral API key not specified"):
            Processor(**config)

    @patch('trustgraph.decoding.mistral_ocr.processor.Mistral')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_ocr_single_chunk(
        self, mock_mistral_class
    ):
        """Test OCR processing with a single chunk (less than 5 pages)"""
        mock_mistral = MagicMock()
        mock_mistral_class.return_value = mock_mistral

        # Mock file upload
        mock_uploaded_file = MagicMock(id="file-123")
        mock_mistral.files.upload.return_value = mock_uploaded_file

        # Mock signed URL
        mock_signed_url = MagicMock(url="https://example.com/signed-url")
        mock_mistral.files.get_signed_url.return_value = mock_signed_url

        # Mock OCR response with 2 pages
        mock_page1 = MagicMock(
            markdown="# Page 1\nContent ![img1](img1)",
            images=[MagicMock(id="img1", image_base64="data:image/png;base64,abc123")]
        )
        mock_page2 = MagicMock(
            markdown="# Page 2\nMore content",
            images=[]
        )
        mock_ocr_response = MagicMock(pages=[mock_page1, mock_page2])
        mock_mistral.ocr.process.return_value = mock_ocr_response

        # Mock PyPDF
        mock_pdf_reader = MagicMock()
        mock_pdf_reader.pages = [MagicMock(), MagicMock(), MagicMock()]

        config = {
            'id': 'test-mistral-ocr',
            'api_key': 'test-api-key',
            'taskgroup': AsyncMock()
        }

        with patch('trustgraph.decoding.mistral_ocr.processor.PdfReader', return_value=mock_pdf_reader):
            with patch('trustgraph.decoding.mistral_ocr.processor.PdfWriter') as mock_pdf_writer_class:
                mock_pdf_writer = MagicMock()
                mock_pdf_writer_class.return_value = mock_pdf_writer

                processor = Processor(**config)
                result = list(processor.decode_pages(b"%PDF-1.7\nfake pdf content"))

        # Returns list of (markdown, page_num, section_type) tuples
        assert len(result) == 2
        assert result[0] == ("# Page 1\nContent ![img1](data:image/png;base64,abc123)", 1, "text")
        assert result[1] == ("# Page 2\nMore content", 2, "text")

        # Verify PDF writer was used
        assert mock_pdf_writer.add_page.call_count == 3
        mock_pdf_writer.write_stream.assert_called_once()

        # Verify Mistral API calls
        mock_mistral.files.upload.assert_called_once()
        mock_mistral.files.get_signed_url.assert_called_once_with(
            file_id="file-123", expiry=1
        )
        mock_mistral.ocr.process.assert_called_once()
        mock_mistral.files.delete.assert_called_once_with(file_id="file-123")

    @patch('trustgraph.decoding.mistral_ocr.processor.Mistral')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_ocr_deletes_uploaded_file_on_error(
        self, mock_mistral_class
    ):
        """Uploaded temporary file should be deleted even if OCR processing fails"""
        mock_mistral = MagicMock()
        mock_mistral_class.return_value = mock_mistral
        mock_mistral.files.upload.return_value = MagicMock(id="file-err")
        mock_mistral.files.get_signed_url.return_value = MagicMock(
            url="https://example.com/signed-url"
        )
        mock_mistral.ocr.process.side_effect = RuntimeError("OCR API error")

        mock_pdf_reader = MagicMock()
        mock_pdf_reader.pages = [MagicMock()]

        processor = Processor(
            id='test-mistral-ocr',
            api_key='test-api-key',
            taskgroup=AsyncMock(),
        )

        with patch('trustgraph.decoding.mistral_ocr.processor.PdfReader', return_value=mock_pdf_reader):
            with patch('trustgraph.decoding.mistral_ocr.processor.PdfWriter'):
                with pytest.raises(RuntimeError, match="OCR API error"):
                    list(processor.decode_pages(b"%PDF-1.7\nfake pdf content"))

        mock_mistral.files.delete.assert_called_once_with(file_id="file-err")

    @patch('trustgraph.decoding.mistral_ocr.processor.Mistral')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_on_message_success(
        self, mock_mistral_class
    ):
        """Test successful message processing"""
        mock_mistral_class.return_value = MagicMock()

        # Mock message
        pdf_content = b"fake pdf content"
        pdf_base64 = base64.b64encode(pdf_content).decode('utf-8')
        mock_metadata = Metadata(id="test-doc")
        mock_document = Document(metadata=mock_metadata, data=pdf_base64)
        mock_msg = MagicMock()
        mock_msg.value.return_value = mock_document

        # Mock flow
        mock_output_flow = AsyncMock()
        mock_triples_flow = AsyncMock()
        mock_flow = MagicMock(side_effect=lambda name: {
            "output": mock_output_flow,
            "triples": mock_triples_flow,
        }.get(name))
        mock_flow.librarian.save_child_document = AsyncMock(return_value="mock-doc-id")

        config = {
            'id': 'test-mistral-ocr',
            'api_key': 'test-api-key',
            'taskgroup': AsyncMock()
        }

        processor = Processor(**config)

        # Mock decode_pages to return per-page results
        decode_result = [
            ("# Page 1\nContent", 1, "text"),
            ("# Page 2\nMore content", 2, "text"),
        ]

        with patch.object(processor, 'decode_pages', return_value=decode_result):
            await processor.on_message(mock_msg, None, mock_flow)

        # Verify output was sent for each page
        assert mock_output_flow.send.call_count == 2
        # Verify triples were sent for each page
        assert mock_triples_flow.send.call_count == 2

        # Check output uses UUID-based page URNs
        call_args = mock_output_flow.send.call_args_list[0][0][0]
        assert isinstance(call_args, TextDocument)
        assert call_args.document_id.startswith("urn:page:")
        assert call_args.text == b"# Page 1\nContent"

    @patch('trustgraph.decoding.mistral_ocr.processor.Mistral')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_chunks_function(self, mock_mistral_class):
        """Test the chunks utility function"""
        from trustgraph.decoding.mistral_ocr.processor import chunks

        test_list = list(range(12))
        result = list(chunks(test_list, 5))

        assert len(result) == 3
        assert result[0] == [0, 1, 2, 3, 4]
        assert result[1] == [5, 6, 7, 8, 9]
        assert result[2] == [10, 11]

    @patch('trustgraph.decoding.mistral_ocr.processor.Mistral')
    @patch('trustgraph.base.async_processor.AsyncProcessor', MockAsyncProcessor)
    async def test_replace_images_in_markdown(self, mock_mistral_class):
        """Test the replace_images_in_markdown function"""
        from trustgraph.decoding.mistral_ocr.processor import replace_images_in_markdown

        markdown = "# Title\n![image1](image1)\nSome text\n![image2](image2)"
        images_dict = {
            "image1": "data:image/png;base64,abc123",
            "image2": "data:image/png;base64,def456"
        }

        result = replace_images_in_markdown(markdown, images_dict)

        expected = "# Title\n![image1](data:image/png;base64,abc123)\nSome text\n![image2](data:image/png;base64,def456)"
        assert result == expected

    @patch('trustgraph.base.flow_processor.FlowProcessor.add_args')
    def test_add_args(self, mock_parent_add_args):
        """Test add_args adds expected arguments"""
        mock_parser = MagicMock()

        Processor.add_args(mock_parser)

        mock_parent_add_args.assert_called_once_with(mock_parser)
        assert mock_parser.add_argument.call_count == 1
        call_args_list = [c[0] for c in mock_parser.add_argument.call_args_list]
        assert ('-k', '--api-key') in call_args_list

    @patch('trustgraph.decoding.mistral_ocr.processor.Processor.launch')
    def test_run(self, mock_launch):
        """Test run function"""
        from trustgraph.decoding.mistral_ocr.processor import run
        run()

        mock_launch.assert_called_once()
        args = mock_launch.call_args[0]
        assert args[0] == "document-decoder"
        assert "Mistral OCR decoder" in args[1]


if __name__ == '__main__':
    pytest.main([__file__])
