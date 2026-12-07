"""
Unit tests for the AssetFeed reranker processor (HTTP is mocked).
"""

import pytest
from unittest.mock import Mock, patch, AsyncMock

from trustgraph.exceptions import TooManyRequests
from trustgraph.reranker.assetfeed.processor import Processor


def _doc(i):
    return Mock(document_id=f"d{i}", document_text=f"text {i}")


def _query(i=0):
    return Mock(query_id=f"q{i}", query_text=f"query {i}")


def _response(status=200, results=None):
    resp = Mock()
    resp.status_code = status
    resp.text = "error body"
    resp.json.return_value = {"results": results or []}
    return resp


@pytest.fixture
def processor():
    with patch('trustgraph.base.async_processor.AsyncProcessor.__init__',
               return_value=None), \
         patch('trustgraph.base.reranker_service.RerankerService.__init__',
               return_value=None):
        p = Processor(id="test", concurrency=1, api_key="k",
                      taskgroup=AsyncMock())
    p.client = AsyncMock()
    return p


@pytest.mark.asyncio
async def test_maps_indexes_back_to_document_ids(processor):
    processor.client.post.return_value = _response(results=[
        {"index": 2, "relevance_score": 0.9},
        {"index": 0, "relevance_score": 0.4},
    ])

    out = await processor.on_rerank([_query()], [_doc(0), _doc(1), _doc(2)], 2)

    assert [(r.document_id, r.score) for r in out] == [("d2", 0.9), ("d0", 0.4)]
    call = processor.client.post.call_args
    assert call.args[0] == "https://api.assetfeed.com/api/v1/models/rerank"
    assert call.kwargs["json"]["top_n"] == 2
    assert call.kwargs["json"]["documents"] == ["text 0", "text 1", "text 2"]


@pytest.mark.asyncio
async def test_truncates_to_100_documents_and_clamps_top_n(processor):
    processor.client.post.return_value = _response(results=[
        {"index": 0, "relevance_score": 0.5},
    ])

    await processor.on_rerank([_query()], [_doc(i) for i in range(150)], 500)

    body = processor.client.post.call_args.kwargs["json"]
    assert len(body["documents"]) == 100
    assert body["top_n"] == 100


@pytest.mark.asyncio
async def test_best_score_across_queries(processor):
    processor.client.post.side_effect = [
        _response(results=[{"index": 0, "relevance_score": 0.2}]),
        _response(results=[{"index": 0, "relevance_score": 0.8}]),
    ]

    out = await processor.on_rerank(
        [_query(1), _query(2)], [_doc(0)], 5,
    )

    assert [(r.query_id, r.score) for r in out] == [("q2", 0.8)]


@pytest.mark.asyncio
async def test_rate_limit_maps_to_too_many_requests(processor):
    processor.client.post.return_value = _response(status=429)
    with pytest.raises(TooManyRequests):
        await processor.on_rerank([_query()], [_doc(0)], 1)
