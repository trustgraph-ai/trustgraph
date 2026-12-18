
import asyncio
import json
import uuid
import msgpack
import logging
from . knowledge import KnowledgeRequestor
from ... schema import knowledge_request_queue, knowledge_response_queue

# Module logger
logger = logging.getLogger(__name__)

class CoreImport:

    def __init__(self, backend):
        self.backend = backend

    async def process(self, data, error, ok, request):

        id = request.query["id"]
        resolved = request.get("resolved_workspace")
        workspace = (
            resolved if isinstance(resolved, str) and resolved
            else request.query.get("workspace", "default")
        )

        kr = KnowledgeRequestor(
            backend = self.backend,
            consumer = "api-gateway-core-import-" + str(uuid.uuid4()),
            subscriber = "api-gateway-core-import-" + str(uuid.uuid4()),
            request_queue = f"{knowledge_request_queue}:{workspace}",
            response_queue = f"{knowledge_response_queue}:{workspace}",
        )

        await kr.start()

        try:

            unpacker = msgpack.Unpacker()

            while True:
                buf = await data.read(128*1024)
                if not buf: break

                unpacker.feed(buf)

                for unpacked in unpacker:

                    if unpacked[0] == "t":
                        msg = unpacked[1]
                        msg = {
                            "operation": "put-kg-core",
                            "workspace": workspace,
                            "id": id,
                            "triples": {
                                "metadata": {
                                    "id": id,
                                    "collection": "default", # Not used?
                                },
                                "triples": msg["t"],
                            }
                        }

                        await kr.process(msg)

                    elif unpacked[0] == "ge":
                        msg = unpacked[1]
                        msg = {
                            "operation": "put-kg-core",
                            "workspace": workspace,
                            "id": id,
                            "graph-embeddings": {
                                "metadata": {
                                    "id": id,
                                    "collection": "default", # Not used?
                                },
                                "entities": [
                                    {
                                        "entity": ent["e"],
                                        "vector": ent["v"],
                                    }
                                    for ent in msg["e"]
                                ]
                            }
                        }

                        await kr.process(msg)

                    elif unpacked[0] == "lm":
                        msg = unpacked[1]
                        msg = {
                            "operation": "put-kg-core",
                            "workspace": workspace,
                            "id": id,
                            "library-metadata": {
                                "id": msg["i"],
                                "kind": msg.get("k", ""),
                                "title": msg.get("t", ""),
                                "parent-id": msg.get("p", ""),
                                "document-type": msg.get("d", ""),
                                "comments": msg.get("c", ""),
                                "tags": msg.get("g", []),
                            }
                        }

                        await kr.process(msg)

                    elif unpacked[0] == "lb":
                        msg = unpacked[1]
                        msg = {
                            "operation": "put-kg-core",
                            "workspace": workspace,
                            "id": id,
                            "library-blob": {
                                "id": msg["i"],
                                "data": msg.get("d", b""),
                            }
                        }

                        await kr.process(msg)

        except Exception as e:
            logger.error(f"Core import exception: {e}", exc_info=True)
            return await error(str(e))

        finally:

            await kr.stop()

        logger.info("Core import completed")
        response = await ok()
        await response.write_eof()

        return response
