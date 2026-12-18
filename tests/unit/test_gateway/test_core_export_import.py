"""
Unit tests for CoreExport and CoreImport workspace queue scoping and
CoreImport error response handling.
"""

import msgpack
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from unittest.mock import AsyncMock, Mock, patch

from trustgraph.gateway.dispatch.core_export import CoreExport
from trustgraph.gateway.dispatch.core_import import CoreImport
from trustgraph.schema import knowledge_request_queue, knowledge_response_queue


def _make_data_reader(payload: bytes):
    chunks = [payload, b""]
    data = Mock()

    async def fake_read(n):
        return chunks.pop(0) if chunks else b""

    data.read = fake_read
    return data


def _sample_triples_payload():
    return msgpack.packb((
        "t",
        {
            "m": {"i": "doc-1", "c": "default"},
            "t": [],
        },
    ))


class TestCoreExportWorkspaceQueues:

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_export.KnowledgeRequestor")
    async def test_uses_query_workspace_for_queues(self, mock_kr_class):
        captured_reqs = []

        async def fake_process(req_dict, responder):
            captured_reqs.append(req_dict)

        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = fake_process
        mock_kr_class.return_value = mock_kr

        response = AsyncMock()
        response.write_eof = AsyncMock()
        ok = AsyncMock(return_value=response)
        error = AsyncMock()

        request = make_mocked_request(
            "GET", "/api/v1/export-core?id=core-1&workspace=team-a"
        )

        exporter = CoreExport(backend=Mock())
        result = await exporter.process(
            data=Mock(), error=error, ok=ok, request=request
        )

        assert result is response
        kwargs = mock_kr_class.call_args.kwargs
        assert kwargs["request_queue"] == f"{knowledge_request_queue}:team-a"
        assert kwargs["response_queue"] == f"{knowledge_response_queue}:team-a"
        assert captured_reqs[0]["workspace"] == "team-a"

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_export.KnowledgeRequestor")
    async def test_defaults_to_default_workspace_for_queues(self, mock_kr_class):
        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = AsyncMock()
        mock_kr_class.return_value = mock_kr

        response = AsyncMock()
        response.write_eof = AsyncMock()
        ok = AsyncMock(return_value=response)
        error = AsyncMock()

        request = make_mocked_request("GET", "/api/v1/export-core?id=core-1")

        exporter = CoreExport(backend=Mock())
        await exporter.process(data=Mock(), error=error, ok=ok, request=request)

        kwargs = mock_kr_class.call_args.kwargs
        assert kwargs["request_queue"] == f"{knowledge_request_queue}:default"
        assert kwargs["response_queue"] == f"{knowledge_response_queue}:default"

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_export.KnowledgeRequestor")
    async def test_prefers_resolved_workspace_over_query(self, mock_kr_class):
        captured_reqs = []

        async def fake_process(req_dict, responder):
            captured_reqs.append(req_dict)

        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = fake_process
        mock_kr_class.return_value = mock_kr

        response = AsyncMock()
        response.write_eof = AsyncMock()
        ok = AsyncMock(return_value=response)
        error = AsyncMock()

        request = make_mocked_request(
            "GET", "/api/v1/export-core?id=core-1&workspace=from-query"
        )
        request["resolved_workspace"] = "from-auth"

        exporter = CoreExport(backend=Mock())
        await exporter.process(data=Mock(), error=error, ok=ok, request=request)

        kwargs = mock_kr_class.call_args.kwargs
        assert kwargs["request_queue"] == f"{knowledge_request_queue}:from-auth"
        assert kwargs["response_queue"] == f"{knowledge_response_queue}:from-auth"
        assert captured_reqs[0]["workspace"] == "from-auth"


class TestCoreImportWorkspaceQueuesAndErrors:

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_import.KnowledgeRequestor")
    async def test_uses_query_workspace_for_queues(self, mock_kr_class):
        captured_reqs = []

        async def fake_process(req_dict):
            captured_reqs.append(req_dict)

        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = fake_process
        mock_kr_class.return_value = mock_kr

        response = AsyncMock()
        response.write_eof = AsyncMock()
        ok = AsyncMock(return_value=response)
        error = AsyncMock()

        request = make_mocked_request(
            "POST", "/api/v1/import-core?id=core-1&workspace=team-b"
        )

        importer = CoreImport(backend=Mock())
        result = await importer.process(
            data=_make_data_reader(_sample_triples_payload()),
            error=error,
            ok=ok,
            request=request,
        )

        assert result is response
        kwargs = mock_kr_class.call_args.kwargs
        assert kwargs["request_queue"] == f"{knowledge_request_queue}:team-b"
        assert kwargs["response_queue"] == f"{knowledge_response_queue}:team-b"
        assert captured_reqs[0]["workspace"] == "team-b"

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_import.KnowledgeRequestor")
    async def test_defaults_to_default_workspace_for_queues(self, mock_kr_class):
        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = AsyncMock()
        mock_kr_class.return_value = mock_kr

        response = AsyncMock()
        response.write_eof = AsyncMock()
        ok = AsyncMock(return_value=response)
        error = AsyncMock()

        request = make_mocked_request("POST", "/api/v1/import-core?id=core-1")

        importer = CoreImport(backend=Mock())
        await importer.process(
            data=_make_data_reader(_sample_triples_payload()),
            error=error,
            ok=ok,
            request=request,
        )

        kwargs = mock_kr_class.call_args.kwargs
        assert kwargs["request_queue"] == f"{knowledge_request_queue}:default"
        assert kwargs["response_queue"] == f"{knowledge_response_queue}:default"

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_import.KnowledgeRequestor")
    async def test_prefers_resolved_workspace_over_query(self, mock_kr_class):
        captured_reqs = []

        async def fake_process(req_dict):
            captured_reqs.append(req_dict)

        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = fake_process
        mock_kr_class.return_value = mock_kr

        response = AsyncMock()
        response.write_eof = AsyncMock()
        ok = AsyncMock(return_value=response)
        error = AsyncMock()

        request = make_mocked_request(
            "POST", "/api/v1/import-core?id=core-1&workspace=from-query"
        )
        request["resolved_workspace"] = "from-auth"

        importer = CoreImport(backend=Mock())
        await importer.process(
            data=_make_data_reader(_sample_triples_payload()),
            error=error,
            ok=ok,
            request=request,
        )

        kwargs = mock_kr_class.call_args.kwargs
        assert kwargs["request_queue"] == f"{knowledge_request_queue}:from-auth"
        assert kwargs["response_queue"] == f"{knowledge_response_queue}:from-auth"
        assert captured_reqs[0]["workspace"] == "from-auth"

    @pytest.mark.asyncio
    @patch("trustgraph.gateway.dispatch.core_import.KnowledgeRequestor")
    async def test_returns_error_response_on_exception(self, mock_kr_class):
        mock_kr = AsyncMock()
        mock_kr.start = AsyncMock()
        mock_kr.stop = AsyncMock()
        mock_kr.process = AsyncMock(side_effect=RuntimeError("backend failure"))
        mock_kr_class.return_value = mock_kr

        err_response = web.HTTPInternalServerError(text="backend failure")
        error = AsyncMock(return_value=err_response)
        ok = AsyncMock()

        request = make_mocked_request(
            "POST", "/api/v1/import-core?id=core-1&workspace=team-b"
        )

        importer = CoreImport(backend=Mock())
        result = await importer.process(
            data=_make_data_reader(_sample_triples_payload()),
            error=error,
            ok=ok,
            request=request,
        )

        assert result is err_response
        error.assert_awaited_once_with("backend failure")
        ok.assert_not_awaited()
        mock_kr.stop.assert_awaited_once()
