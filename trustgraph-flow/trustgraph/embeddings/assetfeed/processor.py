
"""
Embeddings service, applies an embeddings model hosted by AssetFeed.
Input is text, output is embeddings vector.
"""
from ... base import EmbeddingsService
from ... exceptions import TooManyRequests

import httpx
import math
import os
import logging

logger = logging.getLogger(__name__)

default_ident = "embeddings"

default_model = "assetfeed/assetfeed-embed-v1"
default_url = os.getenv(
    "ASSETFEED_URL", "https://api.assetfeed.com/api/v1/models"
)
default_api_key = os.getenv("ASSETFEED_API_KEY")
default_timeout = 60

# The API accepts up to 64 inputs per request
max_batch = 64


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

class Processor(EmbeddingsService):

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
        self.endpoint = url.rstrip("/") + "/embeddings"
        self.client = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {api_key}",
                "User-Agent": "trustgraph-assetfeed-embeddings",
            },
            timeout=self.timeout,
        )

    async def _embed_batch(self, texts, model):

        resp = await self.client.post(
            self.endpoint,
            json={
                "model": model,
                "input": texts,
                "encoding_format": "float",
            },
        )

        if resp.status_code == 429:
            raise TooManyRequests()

        if resp.status_code >= 400:
            raise RuntimeError(
                f"AssetFeed embeddings error {resp.status_code}: "
                f"{resp.text[:200]}"
            )

        # Restore input order from the response indexes
        rows = sorted(resp.json()["data"], key=lambda r: r["index"])

        if len(rows) != len(texts):
            raise RuntimeError(
                f"AssetFeed returned {len(rows)} embeddings "
                f"for {len(texts)} inputs"
            )

        return [r["embedding"] for r in rows]

    async def on_embeddings(self, texts, model=None):

        if not texts:
            return []

        use_model = model or self.default_model

        vectors = []

        for i in range(0, len(texts), max_batch):
            vectors.extend(
                await self._embed_batch(texts[i:i + max_batch], use_model)
            )

        return vectors

    @staticmethod
    def add_args(parser):

        EmbeddingsService.add_args(parser)

        parser.add_argument(
            '-m', '--model',
            default=default_model,
            help=f'Embeddings model (default: {default_model})'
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

