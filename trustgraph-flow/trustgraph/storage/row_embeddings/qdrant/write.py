"""
Row embeddings writer for Qdrant (Stage 2).

Consumes RowEmbeddings messages (which already contain computed vectors)
and writes them to Qdrant.

Collection naming: rows_{workspace}_{collection}_{dimension}

Payload structure:
    - schema_name: The schema this embedding belongs to
    - index_name: The indexed field(s) this embedding represents
    - index_value: The original list of values (for Cassandra lookup)
    - text: The text that was embedded (for debugging/display)
    - plus any generic attributes from the embedding message
"""

import asyncio
import logging
import re
import uuid

from qdrant_client import QdrantClient
from qdrant_client.models import (
    PointStruct, Distance, VectorParams, Filter, FieldCondition, MatchValue,
    PointsSelector, FilterSelector,
)

from .... schema import RowEmbeddings
from .... base import FlowProcessor, ConsumerSpec
from .... base import CollectionConfigHandler
from .... base.qdrant_config import add_qdrant_args, resolve_qdrant_config

# Module logger
logger = logging.getLogger(__name__)

RESERVED_PAYLOAD_KEYS = frozenset({
    "entity", "doc_id", "chunk_id", "rdf_type",
    "index_name", "index_value", "text", "schema_name",
})

default_ident = "row-embeddings-write"


class Processor(CollectionConfigHandler, FlowProcessor):

    def __init__(self, **params):

        id = params.get("id", default_ident)

        store_uri = params.get("store_uri")
        api_key = params.get("api_key")

        url, api_key, replication_factor, shard_number = resolve_qdrant_config(
            url=store_uri, api_key=api_key,
            replication_factor=params.get("qdrant_replication_factor"),
            shard_number=params.get("qdrant_shard_number"),
        )

        super(Processor, self).__init__(
            **params | {
                "id": id,
                "store_uri": url,
                "api_key": api_key,
            }
        )

        self.register_specification(
            ConsumerSpec(
                name="input",
                schema=RowEmbeddings,
                handler=self.on_embeddings
            )
        )

        # Register config handler for collection management
        self.register_config_handler(self.on_collection_config, types=["collection"])

        self.qdrant = QdrantClient(url=url, api_key=api_key)
        self.replication_factor = replication_factor
        self.shard_number = shard_number
        self._cache_lock = asyncio.Lock()
        self._known_collections: set[str] = set()

    def sanitize_name(self, name: str) -> str:
        """Sanitize names for Qdrant collection naming"""
        safe_name = re.sub(r'[^a-zA-Z0-9_]', '_', name)
        if safe_name and not safe_name[0].isalpha():
            safe_name = 'r_' + safe_name
        return safe_name.lower()

    def get_collection_name(
        self, workspace: str, collection: str, dimension: int
    ) -> str:
        """Generate Qdrant collection name"""
        safe_user = self.sanitize_name(workspace)
        safe_collection = self.sanitize_name(collection)
        return f"rows_{safe_user}_{safe_collection}_{dimension}"

    async def ensure_collection(self, collection_name: str, dimension: int):
        """Create Qdrant collection if it doesn't exist"""
        async with self._cache_lock:
            if collection_name in self._known_collections:
                return
            exists = await asyncio.to_thread(
                self.qdrant.collection_exists, collection_name
            )
            if not exists:
                logger.info(
                    f"Creating Qdrant collection {collection_name} "
                    f"with dimension {dimension}"
                )
                await asyncio.to_thread(
                    self.qdrant.create_collection,
                    collection_name=collection_name,
                    vectors_config=VectorParams(
                        size=dimension,
                        distance=Distance.COSINE
                    ),
                    replication_factor=self.replication_factor,
                    shard_number=self.shard_number,
                )
            self._known_collections.add(collection_name)

    async def on_embeddings(self, msg, consumer, flow):
        """Process incoming RowEmbeddings and write to Qdrant"""

        embeddings = msg.value()
        logger.info(
            f"Writing {len(embeddings.embeddings)} embeddings for schema "
            f"{embeddings.schema_name} from {embeddings.metadata.id}"
        )

        workspace = flow.workspace

        # Validate collection exists in config before processing
        if not self.collection_exists(
            workspace, embeddings.metadata.collection
        ):
            logger.warning(
                f"Collection {embeddings.metadata.collection} for workspace "
                f"{workspace} does not exist in config. "
                f"Dropping message."
            )
            return

        collection = embeddings.metadata.collection
        schema_name = embeddings.schema_name

        embeddings_written = 0
        qdrant_collection = None

        for row_emb in embeddings.embeddings:
            vector = row_emb.vector
            if not vector:
                logger.warning(
                    f"No vector for index {row_emb.index_name} - skipping"
                )
                continue

            dimension = len(vector)

            if qdrant_collection is None:
                qdrant_collection = self.get_collection_name(
                    workspace, collection, dimension
                )
                await self.ensure_collection(qdrant_collection, dimension)

            payload = {
                "schema_name": schema_name,
                "index_name": row_emb.index_name,
                "index_value": row_emb.index_value,
                "text": row_emb.text,
            }

            # Provenance from metadata
            if embeddings.metadata:
                if embeddings.metadata.root:
                    payload["doc_id"] = embeddings.metadata.root
                if embeddings.metadata.id:
                    payload["chunk_id"] = embeddings.metadata.id

            # Merge generic attributes, rejecting reserved keys
            for k, v in (row_emb.attributes or {}).items():
                if k in RESERVED_PAYLOAD_KEYS:
                    logger.warning(
                        f"Attribute key '{k}' is reserved, skipping"
                    )
                    continue
                payload[k] = v

            await asyncio.to_thread(
                self.qdrant.upsert,
                collection_name=qdrant_collection,
                points=[
                    PointStruct(
                        id=str(uuid.uuid4()),
                        vector=vector,
                        payload=payload,
                    )
                ],
            )
            embeddings_written += 1

        logger.info(f"Wrote {embeddings_written} embeddings to Qdrant")

    async def create_collection(self, workspace: str, collection: str, metadata: dict):
        """Collection creation via config push - collections created lazily on first write"""
        logger.info(
            f"Row embeddings collection create request for {workspace}/{collection} - "
            f"will be created lazily on first write"
        )

    async def delete_collection(self, workspace: str, collection: str):
        """Delete all Qdrant collections for a given workspace/collection"""
        try:
            prefix = f"rows_{self.sanitize_name(workspace)}_{self.sanitize_name(collection)}_"

            all_collections = await asyncio.to_thread(
                lambda: self.qdrant.get_collections().collections
            )
            matching_collections = [
                coll.name for coll in all_collections
                if coll.name.startswith(prefix) and coll.name[len(prefix):].isdecimal()
            ]

            if not matching_collections:
                logger.info(f"No Qdrant collections found matching prefix {prefix}")
            else:
                for collection_name in matching_collections:
                    await asyncio.to_thread(
                        self.qdrant.delete_collection, collection_name
                    )
                    async with self._cache_lock:
                        self._known_collections.discard(collection_name)
                    logger.info(f"Deleted Qdrant collection: {collection_name}")
                logger.info(
                    f"Deleted {len(matching_collections)} collection(s) "
                    f"for {workspace}/{collection}"
                )

        except Exception as e:
            logger.error(
                f"Failed to delete collection {workspace}/{collection}: {e}",
                exc_info=True
            )
            raise

    async def delete_collection_schema(
        self, workspace: str, collection: str, schema_name: str
    ):
        """Delete points for a specific schema from row embeddings collections"""
        try:
            prefix = (
                f"rows_{self.sanitize_name(workspace)}_"
                f"{self.sanitize_name(collection)}_"
            )

            all_collections = await asyncio.to_thread(
                lambda: self.qdrant.get_collections().collections
            )
            matching_collections = [
                coll.name for coll in all_collections
                if coll.name.startswith(prefix) and coll.name[len(prefix):].isdecimal()
            ]

            if not matching_collections:
                logger.info(f"No Qdrant collections found matching prefix {prefix}")
            else:
                schema_filter = Filter(
                    must=[
                        FieldCondition(
                            key="schema_name",
                            match=MatchValue(value=schema_name),
                        )
                    ]
                )
                for collection_name in matching_collections:
                    await asyncio.to_thread(
                        self.qdrant.delete,
                        collection_name=collection_name,
                        points_selector=FilterSelector(
                            filter=schema_filter,
                        ),
                    )
                    logger.info(
                        f"Deleted points for schema '{schema_name}' "
                        f"from {collection_name}"
                    )

        except Exception as e:
            logger.error(
                f"Failed to delete collection {workspace}/{collection}/{schema_name}: {e}",
                exc_info=True
            )
            raise

    @staticmethod
    def add_args(parser):

        FlowProcessor.add_args(parser)
        add_qdrant_args(parser)


def run():
    """Entry point for row-embeddings-write-qdrant command"""
    Processor.launch(default_ident, __doc__)

