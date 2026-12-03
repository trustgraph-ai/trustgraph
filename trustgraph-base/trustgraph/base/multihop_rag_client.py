
from . request_response_spec import RequestResponseSpec
from .. schema import MultiHopRagQuery, MultiHopRagResponse


def _validate_non_negative_int(name: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def _validate_collection(value) -> str:
    if value is None:
        return "default"
    if not isinstance(value, str):
        raise ValueError("collection must be a string")
    return value.strip() or "default"


class MultiHopRagClient:
    async def rag(
        self,
        query: str,
        collection: str = "default",
        doc_limit: int = 0,
        fetch_limit: int = 0,
        max_hops: int = 0,
        total_doc_limit: int = 0,
        timeout: int = 600,
    ) -> str:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        collection = _validate_collection(collection)
        doc_limit = _validate_non_negative_int("doc_limit", doc_limit)
        fetch_limit = _validate_non_negative_int("fetch_limit", fetch_limit)
        max_hops = _validate_non_negative_int("max_hops", max_hops)
        if max_hops > 1:
            raise ValueError(
                f"max_hops={max_hops} is not supported yet: Part 1 implements "
                "single-hop retrieval only (max_hops must be 0 or 1)"
            )
        total_doc_limit = _validate_non_negative_int(
            "total_doc_limit", total_doc_limit,
        )

        accumulated_response: list[str] = []

        async def recipient(resp: MultiHopRagResponse) -> bool:
            if resp.error:
                raise RuntimeError(
                    resp.error.message or resp.error.type or "MultiHop RAG error"
                )

            if resp.message_type in ("chunk", "") and resp.response:
                accumulated_response.append(resp.response)

            if resp.end_of_session:
                return True

            return False

        await self.request(
            MultiHopRagQuery(
                query=query,
                collection=collection,
                doc_limit=doc_limit,
                fetch_limit=fetch_limit,
                max_hops=max_hops,
                total_doc_limit=total_doc_limit,
            ),
            timeout=timeout,
            recipient=recipient,
        )

        return "".join(accumulated_response)


class MultiHopRagClientSpec(RequestResponseSpec):
    def __init__(
        self, request_name: str, response_name: str, optional: bool = False,
    ) -> None:
        super(MultiHopRagClientSpec, self).__init__(
            request_name=request_name,
            request_schema=MultiHopRagQuery,
            response_name=response_name,
            response_schema=MultiHopRagResponse,
            impl=MultiHopRagClient,
            optional=optional,
        )
