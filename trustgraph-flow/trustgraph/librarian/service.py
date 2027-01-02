
"""
Librarian service, manages documents in collections
"""

from functools import partial
import asyncio
import base64
import json
import logging
import os
from datetime import datetime

from .. base import WorkspaceProcessor, RequestResponseClient
from .. base import ConsumerMetrics, ProducerMetrics
from .. base.async_rabbitmq_backend import AsyncRabbitMQBackend
from .. base.cassandra_config import add_cassandra_args, resolve_cassandra_config

from .. schema import LibrarianRequest, LibrarianResponse, Error
from .. schema import librarian_request_queue, librarian_response_queue
from .. schema import CollectionManagementRequest, CollectionManagementResponse
from .. schema import collection_request_queue, collection_response_queue
from .. schema import ConfigRequest, ConfigResponse
from .. schema import config_request_queue, config_response_queue

from .. schema import Document, Metadata
from .. schema import TextDocument, Metadata
from .. schema import Triples

from .. exceptions import RequestError

from .. provenance import (
    document_uri, document_triples, get_vocabulary_triples,
)

from .. tables.library import (
    CHUNK_BODY_REPLICA_IO_TIMEOUT,
    validate_chunk_body_replica_buckets,
    validate_chunk_body_replica_io_timeout,
)

from . librarian import Librarian
from . collection_manager import CollectionManager

# Module logger
logger = logging.getLogger(__name__)

default_ident = "librarian"

default_librarian_request_queue = librarian_request_queue
default_librarian_response_queue = librarian_response_queue
default_collection_request_queue = collection_request_queue
default_collection_response_queue = collection_response_queue
default_config_request_queue = config_request_queue
default_config_response_queue = config_response_queue

def workspace_queue(base_queue, workspace):
    return f"{base_queue}:{workspace}"

default_object_store_endpoint = "ceph-rgw:7480"
default_object_store_access_key = "object-user"
default_object_store_secret_key = "object-password"
default_object_store_use_ssl = False
default_object_store_region = None

# Environment variables consulted as a fallback when the
# corresponding params field is not set in the processor-group YAML
# or via CLI.  Intended for K8s Secret / env-var injection so
# credentials never have to live in the YAML (and thus in git).
ENV_OBJECT_STORE_ENDPOINT = "OBJECT_STORE_ENDPOINT"
ENV_OBJECT_STORE_ACCESS_KEY = "OBJECT_STORE_ACCESS_KEY"
ENV_OBJECT_STORE_SECRET_KEY = "OBJECT_STORE_SECRET_KEY"
ENV_OBJECT_STORE_USE_SSL = "OBJECT_STORE_USE_SSL"
ENV_OBJECT_STORE_REGION = "OBJECT_STORE_REGION"
default_cassandra_host = "cassandra"
default_min_chunk_size = 1  # No minimum by default (for Garage)

bucket_name = "library"


def parse_replica_buckets(value):
    return validate_chunk_body_replica_buckets(int(value))


def parse_replica_io_timeout(value):
    return validate_chunk_body_replica_io_timeout(float(value))


class Processor(WorkspaceProcessor):

    def __init__(self, **params):

        id = params.get("id")

        chunk_body_replica_buckets = validate_chunk_body_replica_buckets(
            params.get("chunk_body_replica_buckets", 0)
        )
        chunk_body_replica_io_timeout = validate_chunk_body_replica_io_timeout(
            params.get(
                "chunk_body_replica_io_timeout",
                CHUNK_BODY_REPLICA_IO_TIMEOUT,
            )
        )

        self.librarian_request_queue_base = params.get(
            "librarian_request_queue", default_librarian_request_queue
        )

        self.librarian_response_queue_base = params.get(
            "librarian_response_queue", default_librarian_response_queue
        )

        self.collection_request_queue_base = params.get(
            "collection_request_queue", default_collection_request_queue
        )

        self.collection_response_queue_base = params.get(
            "collection_response_queue", default_collection_response_queue
        )

        self.config_request_topic = params.get(
            "config_request_queue", default_config_request_queue
        )

        self.config_response_topic = params.get(
            "config_response_queue", default_config_response_queue
        )

        # Resolve object-store config.  Precedence: explicit params
        # (CLI / processor-group YAML) → environment variable →
        # hardcoded default.  The env-var path lets K8s Secrets feed
        # credentials without them appearing in the YAML.
        object_store_endpoint = (
            params.get("object_store_endpoint")
            or os.environ.get(ENV_OBJECT_STORE_ENDPOINT)
            or default_object_store_endpoint
        )
        object_store_access_key = (
            params.get("object_store_access_key")
            or os.environ.get(ENV_OBJECT_STORE_ACCESS_KEY)
            or default_object_store_access_key
        )
        object_store_secret_key = (
            params.get("object_store_secret_key")
            or os.environ.get(ENV_OBJECT_STORE_SECRET_KEY)
            or default_object_store_secret_key
        )
        object_store_use_ssl = params.get("object_store_use_ssl")
        if object_store_use_ssl is None:
            env_ssl = os.environ.get(ENV_OBJECT_STORE_USE_SSL)
            if env_ssl is not None:
                object_store_use_ssl = env_ssl.lower() in ("true", "1", "yes")
            else:
                object_store_use_ssl = default_object_store_use_ssl
        object_store_region = (
            params.get("object_store_region")
            or os.environ.get(ENV_OBJECT_STORE_REGION)
            or default_object_store_region
        )

        min_chunk_size = params.get(
            "min_chunk_size",
            default_min_chunk_size
        )

        cassandra_host = params.get("cassandra_host")
        cassandra_username = params.get("cassandra_username")
        cassandra_password = params.get("cassandra_password")

        # Resolve configuration with environment variable fallback
        hosts, username, password, keyspace, replication_factor = resolve_cassandra_config(
            host=cassandra_host,
            username=cassandra_username,
            password=cassandra_password,
            default_keyspace="librarian",
            replication_factor=params.get("cassandra_replication_factor"),
        )

        # Store resolved configuration
        self.cassandra_host = hosts
        self.cassandra_username = username
        self.cassandra_password = password

        super(Processor, self).__init__(
            **params | {
                "librarian_request_queue": self.librarian_request_queue_base,
                "librarian_response_queue": self.librarian_response_queue_base,
                "collection_request_queue": self.collection_request_queue_base,
                "collection_response_queue": self.collection_response_queue_base,
                "object_store_endpoint": object_store_endpoint,
                "object_store_access_key": object_store_access_key,
                "cassandra_host": self.cassandra_host,
                "cassandra_username": self.cassandra_username,
                "cassandra_password": self.cassandra_password,
            }
        )

        self.librarian = Librarian(
            cassandra_host = self.cassandra_host,
            cassandra_username = self.cassandra_username,
            cassandra_password = self.cassandra_password,
            object_store_endpoint = object_store_endpoint,
            object_store_access_key = object_store_access_key,
            object_store_secret_key = object_store_secret_key,
            bucket_name = bucket_name,
            keyspace = keyspace,
            replication_factor = replication_factor,
            load_document = self.load_document,
            object_store_use_ssl = object_store_use_ssl,
            object_store_region = object_store_region,
            min_chunk_size = min_chunk_size,
            chunk_body_replica_buckets = chunk_body_replica_buckets,
            chunk_body_replica_io_timeout = chunk_body_replica_io_timeout,
        )

        # CollectionManager and config client are created in start()
        self.collection_manager = None
        self.config_client = None

        self.register_config_handler(
            self.on_librarian_config,
            types=["flow"],
        )

        self.flows = {}

        # Per-workspace consumers, keyed by workspace id
        self.workspace_consumers = {}

        logger.info("Librarian service initialized")

    async def on_workspace_created(self, workspace):

        if workspace in self.workspace_consumers:
            return

        lib_req_queue = workspace_queue(
            self.librarian_request_queue_base, workspace,
        )
        lib_resp_queue = workspace_queue(
            self.librarian_response_queue_base, workspace,
        )
        col_req_queue = workspace_queue(
            self.collection_request_queue_base, workspace,
        )
        col_resp_queue = workspace_queue(
            self.collection_response_queue_base, workspace,
        )

        await self.async_backend.ensure_topic(lib_req_queue)
        await self.async_backend.ensure_topic(lib_resp_queue)
        await self.async_backend.ensure_topic(col_req_queue)
        await self.async_backend.ensure_topic(col_resp_queue)

        lib_response_handle = await self.sender_pool.add_producer(
            topic=lib_resp_queue,
            schema=LibrarianResponse,
        )

        col_response_handle = await self.sender_pool.add_producer(
            topic=col_resp_queue,
            schema=CollectionManagementResponse,
        )

        async def lib_handler(message):
            await self.on_librarian_request(
                message, None, None, workspace=workspace,
            )

        lib_consumer_options = {}
        if (
            self.receiver_pool.concurrency > 1
            and isinstance(self.async_backend, AsyncRabbitMQBackend)
        ):
            def can_overlap(message):
                request = message.value()
                return (
                    request.operation == "stream-document"
                    and bool(request.document_id)
                    and bool(message.properties().get("id"))
                )

            lib_consumer_options = dict(
                prefetch_count=self.receiver_pool.concurrency,
                overlap_predicate=can_overlap,
            )

        lib_consumer_reg = await self.receiver_pool.add_consumer(
            topic=lib_req_queue,
            subscription=self.id,
            schema=LibrarianRequest,
            handler=lib_handler,
            **lib_consumer_options,
        )

        async def col_handler(message):
            await self.on_collection_request(
                message, None, None, workspace=workspace,
            )

        col_consumer_reg = await self.receiver_pool.add_consumer(
            topic=col_req_queue,
            subscription=self.id,
            schema=CollectionManagementRequest,
            handler=col_handler,
        )

        self.workspace_consumers[workspace] = {
            "librarian": lib_consumer_reg,
            "librarian-response": lib_response_handle,
            "collection": col_consumer_reg,
            "collection-response": col_response_handle,
        }

        logger.info(f"Subscribed to workspace queues: {workspace}")

    async def on_workspace_deleted(self, workspace):

        clients = self.workspace_consumers.pop(workspace, None)
        if clients:
            await clients["librarian"].unregister()
            await clients["collection"].unregister()
            await clients["librarian-response"].unregister()
            await clients["collection-response"].unregister()
            logger.info(f"Unsubscribed from workspace queues: {workspace}")

    async def start(self):

        await super(Processor, self).start()

        # Create config client for collection management
        self.config_client = await RequestResponseClient.create(
            backend=self.async_backend,
            request_topic=self.config_request_topic,
            response_topic=self.config_response_topic,
            request_schema=ConfigRequest,
            response_schema=ConfigResponse,
            subscription=f"{self.id}-config",
        )

        self.collection_manager = CollectionManager(
            config_client=self.config_client,
            config_timeout=self.config_timeout,
        )

    async def stop(self):

        if self.config_client:
            await self.config_client.close()

        await super(Processor, self).stop()

    async def on_librarian_config(self, workspace, config, version):

        logger.info(
            f"Configuration version: {version} workspace: {workspace}"
        )

        if "flow" in config:

            self.flows[workspace] = {
                k: json.loads(v)
                for k, v in config["flow"].items()
            }
        else:
            self.flows[workspace] = {}

        logger.debug(f"Flows for {workspace}: {self.flows[workspace]}")

    def __del__(self):

        pass

    # Threshold for sending document_id instead of inline content (2MB)

    async def emit_document_provenance(self, document, processing, triples_queue):
        """
        Emit document provenance metadata to the knowledge graph.

        This emits:
        1. Vocabulary bootstrap triples (idempotent, safe to re-emit)
        2. Document metadata as PROV-O triples
        """
        logger.debug(f"Emitting document provenance for {document.id}")

        # Build document URI and provenance triples
        doc_uri = document_uri(document.id)

        # Get page count for PDFs (if available from document metadata)
        page_count = None
        if document.kind == "application/pdf":
            # Page count might be in document metadata triples
            # For now, we don't have it at this point - it gets determined during extraction
            pass

        # Build document metadata triples
        prov_triples = document_triples(
            doc_uri=doc_uri,
            title=document.title if document.title else None,
            mime_type=document.kind,
        )

        # Include any existing metadata triples from the document
        if document.metadata:
            prov_triples.extend(document.metadata)

        # Get vocabulary bootstrap triples (idempotent)
        vocab_triples = get_vocabulary_triples()

        # Combine all triples
        all_triples = vocab_triples + prov_triples

        # Create producer handle and emit
        triples_handle = await self.sender_pool.add_producer(
            topic=triples_queue, schema=Triples,
        )

        try:
            triples_msg = Triples(
                metadata=Metadata(
                    id=doc_uri,
                    root=document.id,
                    collection=processing.collection,
                ),
                triples=all_triples,
            )

            await triples_handle.send(triples_msg)
            logger.debug(f"Emitted {len(all_triples)} provenance triples for {document.id}")

        finally:
            await triples_handle.unregister()

    async def load_document(self, document, processing, content, workspace):

        logger.debug("Ready for document processing...")

        logger.debug(f"Document: {document}, processing: {processing}, content length: {len(content)}")

        ws_flows = self.flows.get(workspace, {})
        if processing.flow not in ws_flows:
            raise RuntimeError(
                f"Invalid flow ID {processing.flow} for workspace "
                f"{workspace}"
            )

        flow = ws_flows[processing.flow]

        if document.kind == "text/plain":
            kind = "text-load"
        else:
            kind = "document-load"

        q = flow["interfaces"][kind]["flow"]

        # Emit document provenance to knowledge graph
        if "triples-store" in flow["interfaces"]:
            await self.emit_document_provenance(
                document, processing, flow["interfaces"]["triples-store"]["flow"]
            )

        if kind == "text-load":
            doc = TextDocument(
                metadata = Metadata(
                    id = document.id,
                    root = document.id,
                    collection = processing.collection
                ),
                document_id = document.id,
                text = b"",
            )
            schema = TextDocument
        else:
            doc = Document(
                metadata = Metadata(
                    id = document.id,
                    root = document.id,
                    collection = processing.collection
                ),
                document_id = document.id,
                data = b"",
            )
            schema = Document

        logger.debug(f"Submitting to queue {q}...")

        handle = await self.sender_pool.add_producer(
            topic=q, schema=schema,
        )

        try:
            await handle.send(doc)
        finally:
            await handle.unregister()

        logger.debug("Document submitted")

    async def add_processing_with_collection(self, request, workspace):
        if hasattr(request, 'processing_metadata') and request.processing_metadata:
            collection = request.processing_metadata.collection
            await self.collection_manager.ensure_collection_exists(workspace, collection)

        return await self.librarian.add_processing(request, workspace)

    async def process_request(self, v, workspace):

        if v.operation is None:
            raise RequestError("Null operation")

        logger.debug(f"Librarian request: {v.operation}")

        impls = {
            "add-document": self.librarian.add_document,
            "remove-document": self.librarian.remove_document,
            "update-document": self.librarian.update_document,
            "get-document-metadata": self.librarian.get_document_metadata,
            "get-document-content": self.librarian.get_document_content,
            "get-document-batch": self.librarian.get_document_batch,
            "add-processing": self.add_processing_with_collection,
            "remove-processing": self.librarian.remove_processing,
            "list-documents": self.librarian.list_documents,
            "list-processing": self.librarian.list_processing,
            # Chunked upload operations
            "begin-upload": self.librarian.begin_upload,
            "upload-chunk": self.librarian.upload_chunk,
            "complete-upload": self.librarian.complete_upload,
            "abort-upload": self.librarian.abort_upload,
            "get-upload-status": self.librarian.get_upload_status,
            "list-uploads": self.librarian.list_uploads,
            # Child document and streaming operations
            "add-child-document": self.librarian.add_child_document,
            "list-children": self.librarian.list_children,
            "stream-document": self.librarian.stream_document,
        }

        if v.operation not in impls:
            raise RequestError(f"Invalid operation: {v.operation}")

        return await impls[v.operation](v, workspace)

    async def on_librarian_request(self, msg, consumer, flow, *, workspace):

        v = msg.value()

        # Sender-produced ID

        id = msg.properties()["id"]

        logger.info(f"Handling librarian input {id}...")

        producer = self.workspace_consumers[workspace]["librarian-response"]

        try:

            # Handle streaming operations specially
            if v.operation == "stream-document":
                async for resp in self.librarian.stream_document(v, workspace):
                    await producer.send(
                        resp, properties={"id": id}
                    )
                return

            # Non-streaming operations
            resp = await self.process_request(v, workspace)

            await producer.send(
                resp, properties={"id": id}
            )

            return

        except RequestError as e:
            resp = LibrarianResponse(
                error = Error(
                    type = "request-error",
                    message = str(e),
                ),
            )

            await producer.send(
                resp, properties={"id": id}
            )

            return
        except Exception as e:
            resp = LibrarianResponse(
                error = Error(
                    type = "unexpected-error",
                    message = str(e),
                ),
            )

            await producer.send(
                resp, properties={"id": id}
            )

            return

        logger.debug("Librarian input processing complete")

    async def process_collection_request(self, v, workspace):
        if v.operation is None:
            raise RequestError("Null operation")

        logger.debug(f"Collection request: {v.operation}")

        impls = {
            "list-collections": self.collection_manager.list_collections,
            "update-collection": self.collection_manager.update_collection,
            "delete-collection": self.collection_manager.delete_collection,
        }

        if v.operation not in impls:
            raise RequestError(f"Invalid collection operation: {v.operation}")

        return await impls[v.operation](v, workspace)

    async def on_collection_request(self, msg, consumer, flow, *, workspace):
        v = msg.value()
        id = msg.properties().get("id", "unknown")

        logger.info(f"Handling collection request {id}...")

        producer = self.workspace_consumers[workspace]["collection-response"]

        try:
            resp = await self.process_collection_request(v, workspace)
            await producer.send(
                resp, properties={"id": id}
            )
        except RequestError as e:
            resp = CollectionManagementResponse(
                error=Error(
                    type="request-error",
                    message=str(e),
                ),
                timestamp=datetime.now().isoformat()
            )
            await producer.send(
                resp, properties={"id": id}
            )
        except Exception as e:
            resp = CollectionManagementResponse(
                error=Error(
                    type="unexpected-error",
                    message=str(e),
                ),
                timestamp=datetime.now().isoformat()
            )
            await producer.send(
                resp, properties={"id": id}
            )

        logger.debug("Collection request processing complete")

    @staticmethod
    def add_args(parser):

        WorkspaceProcessor.add_args(parser)

        parser.add_argument(
            '--librarian-request-queue',
            default=default_librarian_request_queue,
            help=f'Config request queue (default: {default_librarian_request_queue})'
        )

        parser.add_argument(
            '--librarian-response-queue',
            default=default_librarian_response_queue,
            help=f'Config response queue {default_librarian_response_queue}',
        )

        parser.add_argument(
            '--collection-request-queue',
            default=default_collection_request_queue,
            help=f'Collection request queue (default: {default_collection_request_queue})'
        )

        parser.add_argument(
            '--collection-response-queue',
            default=default_collection_response_queue,
            help=f'Collection response queue (default: {default_collection_response_queue})'
        )

        parser.add_argument(
            '--object-store-endpoint',
            default=default_object_store_endpoint,
            help=f'Object storage endpoint (default: {default_object_store_endpoint})',
        )

        parser.add_argument(
            '--object-store-access-key',
            default=default_object_store_access_key,
            help='Object storage access key / username '
            f'(default: {default_object_store_access_key})',
        )

        parser.add_argument(
            '--object-store-secret-key',
            default=default_object_store_secret_key,
            help='Object storage secret key / password '
            f'(default: {default_object_store_secret_key})',
        )

        parser.add_argument(
            '--object-store-use-ssl',
            action='store_true',
            default=default_object_store_use_ssl,
            help=f'Use SSL/TLS for object storage connection (default: {default_object_store_use_ssl})',
        )

        parser.add_argument(
            '--object-store-region',
            default=default_object_store_region,
            help='Object storage region (optional)',
        )

        parser.add_argument(
            '--min-chunk-size',
            type=int,
            default=default_min_chunk_size,
            help=f'Minimum chunk size in bytes for uploads/downloads '
            f'(default: {default_min_chunk_size})',
        )

        parser.add_argument(
            '--chunk-body-replica-buckets',
            type=parse_replica_buckets,
            default=0,
            help='Store new chunks up to 16 KiB in Cassandra as well as S3. '
            'Use a consistent bucket count across instances. '
            '0 disables replicas (default). Copies are plaintext. '
            'Failed or skipped deletes, disabling replicas or changing '
            'the bucket count may require manual cleanup.',
        )

        parser.add_argument(
            '--chunk-body-replica-io-timeout',
            type=parse_replica_io_timeout,
            default=CHUNK_BODY_REPLICA_IO_TIMEOUT,
            help=(
                'Cassandra chunk body replica I/O timeout in seconds '
                f'(default: {CHUNK_BODY_REPLICA_IO_TIMEOUT})'
            ),
        )

        add_cassandra_args(parser)

def run():

    Processor.launch(default_ident, __doc__)
