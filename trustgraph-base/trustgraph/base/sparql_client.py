from __future__ import annotations

from . request_response_spec import RequestResponseSpec
from .. schema import SparqlQueryRequest, SparqlQueryResponse


class SparqlClient:

    async def query(self, query, collection="default", limit=10000,
                    timeout=300):
        resp = await self.request(
            SparqlQueryRequest(
                query=query,
                collection=collection,
                limit=limit,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return resp

    async def query_stream(self, query, collection="default",
                           limit=10000, batch_size=20, timeout=300,
                           batch_callback=None):

        async def recipient(resp):
            if resp.error:
                raise RuntimeError(resp.error.message)

            if batch_callback:
                await batch_callback(resp, resp.is_final)

            return resp.is_final

        await self.request(
            SparqlQueryRequest(
                query=query,
                collection=collection,
                limit=limit,
                streaming=True,
                batch_size=batch_size,
            ),
            timeout=timeout,
            recipient=recipient,
        )


class SparqlClientSpec(RequestResponseSpec):
    def __init__(
            self, request_name, response_name, optional=False,
    ):
        super(SparqlClientSpec, self).__init__(
            request_name=request_name,
            request_schema=SparqlQueryRequest,
            response_name=response_name,
            response_schema=SparqlQueryResponse,
            impl=SparqlClient,
            optional=optional,
        )
