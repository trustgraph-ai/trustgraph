
"""
Reranker service using the AssetFeed rerank API.
Scores query-document pairs and returns the top results ranked by
relevance.
"""

import logging
import math
import os

import httpx

from ... base import RerankerService
from ... exceptions import TooManyRequests
from ... schema import RerankerResult

logger = logging.getLogger(__name__)

default_ident = "reranker"

default_model = "assetfeed/assetfeed-rerank-v1"
default_url = os.getenv(
    "ASSETFEED_URL", "https://api.assetfeed.com/api/v1/models"
)
default_api_key = os.getenv("ASSETFEED_API_KEY")
default_timeout = 60

# The API scores up to 100 documents per request
max_documents = 100


def _validate_timeout(timeout):
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError(
            f"timeout must be a positive number, got {timeout!r}"
        )
    return timeout

class Processor(RerankerService):

    def __init__(self, **params):

        model = params.get("model", default_model)
        url = params.get("url", default_url)
        api_key = params.get("api_key", default_api_key)
        timeout = _validate_timeout(params.get("timeout", default_timeout))

        if api_key is None:
            raise RuntimeError("AssetFeed API key not specified")

        super(Processor, self).__init__(
            **params | {
                "model": model,
                "url": url,
            }
        )

        self.default_model = model
        self.timeout = timeout
        self.endpoint = url.rstrip("/") + "/rerank"
        self.client = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "trustgraph-assetfeed-reranker",
            },
            timeout=self.timeout,
        )

    async def _rerank(self, query, documents, top_n, model):

        resp = await self.client.post(
            self.endpoint,
            json={
                "model": model,
                "query": query,
                "documents": [d.document_text for d in documents],
                "top_n": top_n,
            },
        )

        if resp.status_code == 429:
            raise TooManyRequests()

        if resp.status_code >= 400:
            raise RuntimeError(
                f"AssetFeed rerank error {resp.status_code}: "
                f"{resp.text[:200]}"
            )

        return resp.json()["results"]

    async def on_rerank(self, queries, documents, limit, model=None):

        if not queries or not documents:
            return []

        use_model = model or self.default_model

        if len(documents) > max_documents:
            logger.warning(
                f"Scoring the first {max_documents} of "
                f"{len(documents)} documents"
            )
            documents = documents[:max_documents]

        top_n = max(1, min(limit, len(documents)))

        best_scores = {}

        for q in queries:

            ranked = await self._rerank(
                q.query_text, documents, top_n, use_model,
            )

            for r in ranked:
                doc_id = documents[r["index"]].document_id
                score = float(r["relevance_score"])
                if doc_id not in best_scores or score > best_scores[doc_id][1]:
                    best_scores[doc_id] = (q.query_id, score)

        results = sorted(
            best_scores.items(),
            key=lambda x: x[1][1],
            reverse=True,
        )[:limit]

        return [
            RerankerResult(
                document_id=doc_id,
                query_id=query_id,
                score=score,
            )
            for doc_id, (query_id, score) in results
        ]

    @staticmethod
    def add_args(parser):

        RerankerService.add_args(parser)

        parser.add_argument(
            '-m', '--model',
            default=default_model,
            help=f'Reranker model (default: {default_model})'
        )

        parser.add_argument(
            '-k', '--api-key',
            default=default_api_key,
            help='AssetFeed API key (default: ASSETFEED_API_KEY)'
        )

        parser.add_argument(
            '-u', '--url',
            default=default_url,
            help=f'AssetFeed models API base URL (default: {default_url})'
        )

        parser.add_argument(
            '--timeout',
            type=float,
            default=default_timeout,
            help=f'HTTP request timeout in seconds (default: {default_timeout})'
        )

def run():

    Processor.launch(default_ident, __doc__)

