
import asyncio
import uuid
import msgpack
import logging
from . knowledge import KnowledgeRequestor
from ... schema import knowledge_request_queue, knowledge_response_queue

# Module logger
logger = logging.getLogger(__name__)

class CoreExport:

    def __init__(self, backend):
        self.backend = backend

    async def process(self, data, error, ok, request):

        id = request.query["id"]
        resolved = request.get("resolved_workspace")
        workspace = (
            resolved if isinstance(resolved, str) and resolved
            else request.query.get("workspace", "default")
        )

        response = await ok()

        kr = KnowledgeRequestor(
            backend = self.backend,
            consumer = "api-gateway-core-export-" + str(uuid.uuid4()),
            subscriber = "api-gateway-core-export-" + str(uuid.uuid4()),
            request_queue = f"{knowledge_request_queue}:{workspace}",
            response_queue = f"{knowledge_response_queue}:{workspace}",
        )

        try:

            await kr.start()

            async def responder(resp, fin):

                if "graph-embeddings" in resp:

                    data = resp["graph-embeddings"]

                    msg = (
                        "ge",
                        {
                            "m": {
                                "i": data["metadata"]["id"],
                                "c": data["metadata"]["collection"],
                            },
                            "e": [
                                {
                                    "e": ent["entity"],
                                    "v": ent["vector"],
                                }
                                for ent in data["entities"]
                            ]
                        }
                    )

                    enc = msgpack.packb(msg)
                    await response.write(enc)

                if "triples" in resp:

                    data = resp["triples"]
                    msg = (
                        "t",
                        {
                            "m": {
                                "i": data["metadata"]["id"],
                                "c": data["metadata"]["collection"],
                            },
                            "t": data["triples"],
                        }
                    )

                    enc = msgpack.packb(msg)
                    await response.write(enc)

                if "library-metadata" in resp:

                    data = resp["library-metadata"]
                    msg = (
                        "lm",
                        {
                            "i": data["id"],
                            "k": data.get("kind", ""),
                            "t": data.get("title", ""),
                            "p": data.get("parent-id", ""),
                            "d": data.get("document-type", ""),
                            "c": data.get("comments", ""),
                            "g": data.get("tags", []),
                        }
                    )

                    enc = msgpack.packb(msg)
                    await response.write(enc)

                if "library-blob" in resp:

                    data = resp["library-blob"]
                    msg = (
                        "lb",
                        {
                            "i": data["id"],
                            "d": data.get("data", b""),
                        }
                    )

                    enc = msgpack.packb(msg, use_bin_type=True)
                    await response.write(enc)

            await kr.process(
                {
                    "operation": "get-kg-core",
                    "workspace": workspace,
                    "id": id,
                },
                responder
            )

        except Exception as e:

            logger.error(f"Core export exception: {e}", exc_info=True)

        finally:

            await kr.stop()

        await response.write_eof()

        return response

