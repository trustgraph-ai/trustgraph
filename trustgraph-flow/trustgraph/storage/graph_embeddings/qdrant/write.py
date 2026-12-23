
"""
Accepts entity/vector pairs and writes them to a Qdrant store.
"""

import asyncio
import uuid
import logging

from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct
from qdrant_client.models import Distance, VectorParams

from .... base import GraphEmbeddingsStoreService, CollectionConfigHandler
from .... base import AsyncProcessor
from .... base import ConsumerMetrics, ProducerMetrics
from .... base.qdrant_config import add_qdrant_args, resolve_qdrant_config
from .... base.vector_id import point_id
from .... schema import IRI, LITERAL

# Module logger
logger = logging.getLogger(__name__)

RESERVED_PAYLOAD_KEYS = frozenset({
    "entity", "doc_id", "chunk_id", "rdf_type",
    "index_name", "index_value", "text", "schema_name",
})


def get_term_value(term):
    """Extract the string value from a Term"""
    if term is None:
        return None
    if term.type == IRI:
        return term.iri
    elif term.type == LITERAL:
        return term.value
    else:
        return term.id or term.value


default_ident = "graph-embeddings-write"

class Processor(CollectionConfigHandler, GraphEmbeddingsStoreService):

    def __init__(self, **params):

        store_uri = params.get("store_uri")
        api_key = params.get("api_key")

        url, api_key, replication_factor, shard_number = resolve_qdrant_config(
            url=store_uri, api_key=api_key,
            replication_factor=params.get("qdrant_replication_factor"),
            shard_number=params.get("qdrant_shard_number"),
        )

        super(Processor, self).__init__(
            **params | {
                "store_uri": url,
                "api_key": api_key,
            }
        )

        self.qdrant = QdrantClient(url=url, api_key=api_key)
        self.replication_factor = replication_factor
        self.shard_number = shard_number
        self._cache_lock = asyncio.Lock()
        self._known_collections: set[str] = set()

        # Register for config push notifications
        self.register_config_handler(self.on_collection_config, types=["collection"])

    async def ensure_collection(self, collection_name, dim):
        async with self._cache_lock:
            if collection_name in self._known_collections:
                return
            exists = await asyncio.to_thread(
                self.qdrant.collection_exists, collection_name
            )
            if not exists:
                logger.info(
                    f"Lazily creating Qdrant collection {collection_name} "
                    f"with dimension {dim}"
                )
                await asyncio.to_thread(
                    self.qdrant.create_collection,
                    collection_name=collection_name,
                    vectors_config=VectorParams(
                        size=dim, distance=Distance.COSINE
                    ),
                    replication_factor=self.replication_factor,
                    shard_number=self.shard_number,
                )
            self._known_collections.add(collection_name)

    async def store_graph_embeddings(self, workspace, message):

        if not self.collection_exists(workspace, message.metadata.collection):
            logger.warning(
                f"Collection {message.metadata.collection} for workspace {workspace} "
                f"does not exist in config (likely deleted while data was in-flight). "
                f"Dropping message."
            )
            return

        for entity in message.entities:
            entity_value = get_term_value(entity.entity)

            if entity_value == "" or entity_value is None:
                continue

            vec = entity.vector
            if not vec:
                continue

            dim = len(vec)
            collection = (
                f"t_{workspace}_{message.metadata.collection}_{dim}"
            )

            await self.ensure_collection(collection, dim)

            payload = {
                "entity": entity_value,
            }
            if entity.chunk_id:
                payload["chunk_id"] = entity.chunk_id
            if entity.rdf_type:
                payload["rdf_type"] = entity.rdf_type

            # Provenance from metadata
            doc_id = ""
            if message.metadata:
                if message.metadata.root:
                    doc_id = message.metadata.root
                    payload["doc_id"] = doc_id
                if message.metadata.id:
                    payload["chunk_id"] = message.metadata.id

            # Merge generic attributes, rejecting reserved keys
            for k, v in (entity.attributes or {}).items():
                if k in RESERVED_PAYLOAD_KEYS:
                    logger.warning(
                        f"Attribute key '{k}' is reserved, skipping"
                    )
                    continue
                payload[k] = v

            # Deterministic ID when embedded context text is present;
            # otherwise fall back to a random ID for legacy producers/imports.
            if entity.context:
                key = (
                    (doc_id, entity.context, entity_value)
                    if doc_id
                    else (entity.context, entity_value)
                )
                pid = point_id(*key)
            else:
                pid = str(uuid.uuid4())

            await asyncio.to_thread(
                self.qdrant.upsert,
                collection_name=collection,
                points=[
                    PointStruct(
                        id=pid,
                        vector=vec,
                        payload=payload,
                    )
                ],
            )

    @staticmethod
    def add_args(parser):

        GraphEmbeddingsStoreService.add_args(parser)
        add_qdrant_args(parser)

    async def create_collection(self, workspace: str, collection: str, metadata: dict):
        """
        Create collection via config push - collections are created lazily on first write
        with the correct dimension determined from the actual embeddings.
        """
        try:
            logger.info(f"Collection create request for {workspace}/{collection} - will be created lazily on first write")

        except Exception as e:
            logger.error(f"Failed to create collection {workspace}/{collection}: {e}", exc_info=True)
            raise

    async def delete_collection(self, workspace: str, collection: str):
        """Delete the collection for graph embeddings via config push"""
        try:
            prefix = f"t_{workspace}_{collection}_"

            all_collections = await asyncio.to_thread(
                lambda: self.qdrant.get_collections().collections
            )
            matching_collections = [
                coll.name for coll in all_collections
                if coll.name.startswith(prefix) and coll.name[len(prefix):].isdecimal()
            ]

            if not matching_collections:
                logger.info(f"No collections found matching prefix {prefix}")
            else:
                for collection_name in matching_collections:
                    await asyncio.to_thread(
                        self.qdrant.delete_collection, collection_name
                    )
                    async with self._cache_lock:
                        self._known_collections.discard(collection_name)
                    logger.info(f"Deleted Qdrant collection: {collection_name}")
                logger.info(f"Deleted {len(matching_collections)} collection(s) for {workspace}/{collection}")

        except Exception as e:
            logger.error(f"Failed to delete collection {workspace}/{collection}: {e}", exc_info=True)
            raise

def run():

    Processor.launch(default_ident, __doc__)

