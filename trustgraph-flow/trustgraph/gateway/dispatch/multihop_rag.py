
from ... schema import MultiHopRagQuery, MultiHopRagResponse
from ... messaging import TranslatorRegistry

from . requestor import ServiceRequestor


class MultiHopRagRequestor(ServiceRequestor):
    def __init__(
            self, backend, request_queue, response_queue, timeout,
            consumer, subscriber,
    ):

        super(MultiHopRagRequestor, self).__init__(
            backend=backend,
            request_queue=request_queue,
            response_queue=response_queue,
            request_schema=MultiHopRagQuery,
            response_schema=MultiHopRagResponse,
            subscription=subscriber,
            consumer_name=consumer,
            timeout=timeout,
            service_kind="multihop-rag",
        )

        self.request_translator = TranslatorRegistry.get_request_translator(
            "multihop-rag"
        )
        self.response_translator = TranslatorRegistry.get_response_translator(
            "multihop-rag"
        )

    def to_request(self, body):
        return self.request_translator.decode(body)

    def from_response(self, message):
        return self.response_translator.encode_with_completion(message)
