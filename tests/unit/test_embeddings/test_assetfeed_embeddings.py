"""
Unit tests for the AssetFeed embeddings processor (HTTP is mocked).
"""

import pytest
from unittest.mock import Mock, patch, AsyncMock

from trustgraph.exceptions import TooManyRequests
from trustgraph.embeddings.assetfeed.processor import Processor


def _response(status=200, data=None):
    resp = Mock()
    resp.status_code = status
    resp.text = "error body"
    resp.json.return_value = {"data": data or []}
    return resp


@pytest.fixture
def processor():
    with patch('trustgraph.base.async_processor.AsyncProcessor.__init__',
               return_value=None), \
         patch('trustgraph.base.embeddings_service.EmbeddingsService.__init__',
               return_value=None):
        p = Processor(id="test", concurrency=1, api_key="k",
                      taskgroup=AsyncMock())
    p.client = AsyncMock()
    return p


def test_requires_api_key():
    with patch('trustgraph.embeddings.assetfeed.processor.default_api_key',
               None):
        with pytest.raises(RuntimeError):
            Processor(id="test", taskgroup=AsyncMock())


@pytest.mark.asyncio
async def test_batches_of_64_and_restores_order(processor):
    def post(url, json):
        n = len(json["input"])
        rows = [{"index": i, "embedding": [float(i)]} for i in range(n)]
        return _response(data=list(reversed(rows)))

    processor.client.post.side_effect = post

    result = await processor.on_embeddings([f"t{i}" for i in range(65)])

    sizes = [c.kwargs["json"]["input"] for c in
             processor.client.post.call_args_list]
    assert [len(s) for s in sizes] == [64, 1]
    assert result[:3] == [[0.0], [1.0], [2.0]]
    assert len(result) == 65
    call = processor.client.post.call_args_list[0]
    assert call.args[0] == "https://api.assetfeed.com/api/v1/models/embeddings"
    assert call.kwargs["json"]["model"] == "assetfeed/assetfeed-embed-v1"


@pytest.mark.asyncio
async def test_rate_limit_maps_to_too_many_requests(processor):
    processor.client.post.return_value = _response(status=429)
    with pytest.raises(TooManyRequests):
        await processor.on_embeddings(["x"])


@pytest.mark.asyncio
async def test_empty_input(processor):
    assert await processor.on_embeddings([]) == []
    processor.client.post.assert_not_called()
