
from .. schema import LibrarianRequest, LibrarianResponse
from .. schema import DocumentMetadata, ProcessingMetadata
from .. schema import Error, Triple, Term, IRI, LITERAL
from .. knowledge import hash


def term_to_tuple(term):
    """Convert Term to (value, is_uri) tuple for database storage."""
    if term.type == IRI:
        return (term.iri, True)
    else:  # LITERAL
        return (term.value, False)


def tuple_to_term(value, is_uri):
    """Convert (value, is_uri) tuple from database to Term."""
    if is_uri:
        return Term(type=IRI, iri=value)
    else:
        return Term(type=LITERAL, value=value)
from .. exceptions import RequestError

from cassandra.cluster import Cluster
from cassandra.auth import PlainTextAuthProvider
from cassandra.query import BatchStatement
import ssl

import uuid
import time
import math
import asyncio
import logging

from . cassandra_async import async_execute

logger = logging.getLogger(__name__)

LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS = 4
CHUNK_BODY_REPLICA_IO_TIMEOUT = 1.0
_UNSET = object()


def validate_chunk_body_replica_buckets(value):
    # The largest bucket index must fit Cassandra's signed int.
    if type(value) is not int or not 0 <= value <= 2 ** 31:
        raise ValueError("chunk_body_replica_buckets must be an integer from 0 to 2147483648")
    return value


def validate_chunk_body_replica_io_timeout(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(
            "chunk_body_replica_io_timeout must be a positive finite number, "
            f"got {value!r}"
        )
    return float(value)


def object_id_as_uuid(value):
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


class LibraryTableStore:

    def __init__(
            self,
            cassandra_host, cassandra_username, cassandra_password, keyspace,
            replication_factor=1, chunk_body_replica_buckets=0,
            chunk_body_replica_io_timeout=_UNSET,
    ):

        self.keyspace = keyspace
        self.replication_factor = replication_factor
        self.chunk_body_replica_buckets = validate_chunk_body_replica_buckets(
            chunk_body_replica_buckets
        )
        if chunk_body_replica_io_timeout is _UNSET:
            self._chunk_body_replica_io_timeout = None
        else:
            self._chunk_body_replica_io_timeout = validate_chunk_body_replica_io_timeout(
                chunk_body_replica_io_timeout
            )
        self.chunk_body_replica_read_budget = asyncio.Semaphore(
            LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS
        )

        logger.info("Connecting to Cassandra...")

        # Ensure cassandra_host is a list
        if isinstance(cassandra_host, str):
            cassandra_host = [h.strip() for h in cassandra_host.split(',')]

        if cassandra_username and cassandra_password:
            ssl_context = ssl.create_default_context()
            auth_provider = PlainTextAuthProvider(
                username=cassandra_username, password=cassandra_password
            )
            self.cluster = Cluster(
                cassandra_host,
                auth_provider=auth_provider,
                ssl_context=ssl_context
            )
        else:
            self.cluster = Cluster(cassandra_host)

        self.cassandra = self.cluster.connect()

        logger.info("Connected.")

        self.ensure_cassandra_schema()

        self.prepare_statements()

    def ensure_cassandra_schema(self):

        logger.debug("Ensure Cassandra schema...")

        logger.debug("Keyspace...")

        self.cassandra.execute(f"""
            create keyspace if not exists {self.keyspace}
                with replication = {{
                   'class' : 'SimpleStrategy',
                   'replication_factor' : {self.replication_factor}
                }};
        """);

        self.cassandra.set_keyspace(self.keyspace)

        logger.debug("document table...")

        self.cassandra.execute("""
            CREATE TABLE IF NOT EXISTS document (
                id text,
                workspace text,
                time timestamp,
                kind text,
                title text,
                comments text,
                metadata list<tuple<
                    text, boolean, text, boolean, text, boolean
                >>,
                tags list<text>,
                object_id uuid,
                parent_id text,
                document_type text,
                PRIMARY KEY (workspace, id)
            );
        """);

        logger.debug("object index...")

        self.cassandra.execute("""
            CREATE INDEX IF NOT EXISTS document_object
            ON document (object_id)
        """);

        logger.debug("document parent index...")

        self.cassandra.execute("""
            CREATE INDEX IF NOT EXISTS document_parent
            ON document (parent_id)
        """);

        logger.debug("processing table...")

        self.cassandra.execute("""
            CREATE TABLE IF NOT EXISTS processing (
                id text,
                document_id text,
                time timestamp,
                flow text,
                workspace text,
                collection text,
                tags list<text>,
                PRIMARY KEY (workspace, id)
            );
        """);

        logger.debug("upload_session table...")

        self.cassandra.execute("""
            CREATE TABLE IF NOT EXISTS upload_session (
                upload_id text PRIMARY KEY,
                workspace text,
                document_id text,
                document_metadata text,
                s3_upload_id text,
                object_id uuid,
                total_size bigint,
                chunk_size int,
                total_chunks int,
                chunks_received map<int, text>,
                created_at timestamp,
                updated_at timestamp
            ) WITH default_time_to_live = 86400;
        """);

        logger.debug("upload_session workspace index...")

        self.cassandra.execute("""
            CREATE INDEX IF NOT EXISTS upload_session_workspace
            ON upload_session (workspace)
        """);

        if self._chunk_body_replicas_enabled():
            logger.debug("chunk_body_replica table...")

            self.cassandra.execute("""
                CREATE TABLE IF NOT EXISTS chunk_body_replica (
                    workspace text,
                    bucket int,
                    object_id uuid,
                    body blob,
                    PRIMARY KEY ((workspace, bucket), object_id)
                );
            """);

        logger.info("Cassandra schema OK.")

    def prepare_statements(self):

        self.insert_document_stmt = self.cassandra.prepare("""
            INSERT INTO document
            (
                id, workspace, time,
                kind, title, comments,
                metadata, tags, object_id,
                parent_id, document_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """)

        self.update_document_stmt = self.cassandra.prepare("""
            UPDATE document
            SET time = ?, title = ?, comments = ?,
                metadata = ?, tags = ?
            WHERE workspace = ? AND id = ?
        """)

        self.get_document_stmt = self.cassandra.prepare("""
            SELECT time, kind, title, comments, metadata, tags, object_id,
                   parent_id, document_type
            FROM document
            WHERE workspace = ? AND id = ?
        """)

        self.get_document_object_ids_stmt = self.cassandra.prepare("""
            SELECT id, object_id FROM document
            WHERE workspace = ? AND id IN ?
        """)

        self.delete_document_stmt = self.cassandra.prepare("""
            DELETE FROM document
            WHERE workspace = ? AND id = ?
        """)

        self.test_document_exists_stmt = self.cassandra.prepare("""
            SELECT id
            FROM document
            WHERE workspace = ? AND id = ?
            LIMIT 1
        """)

        self.list_document_stmt = self.cassandra.prepare("""
            SELECT
                id, time, kind, title, comments, metadata, tags, object_id,
                parent_id, document_type
            FROM document
            WHERE workspace = ?
        """)

        self.list_document_by_tag_stmt = self.cassandra.prepare("""
            SELECT
                id, time, kind, title, comments, metadata, tags, object_id,
                parent_id, document_type
            FROM document
            WHERE workspace = ? AND tags CONTAINS ?
            ALLOW FILTERING
        """)

        self.insert_processing_stmt = self.cassandra.prepare("""
            INSERT INTO processing
            (
                id, document_id, time,
                flow, workspace, collection,
                tags
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """)

        self.delete_processing_stmt = self.cassandra.prepare("""
            DELETE FROM processing
            WHERE workspace = ? AND id = ?
        """)

        self.test_processing_exists_stmt = self.cassandra.prepare("""
            SELECT id
            FROM processing
            WHERE workspace = ? AND id = ?
            LIMIT 1
        """)

        self.list_processing_stmt = self.cassandra.prepare("""
            SELECT
                id, document_id, time, flow, collection, tags
            FROM processing
            WHERE workspace = ?
        """)

        # Upload session prepared statements
        self.insert_upload_session_stmt = self.cassandra.prepare("""
            INSERT INTO upload_session
            (
                upload_id, workspace, document_id, document_metadata,
                s3_upload_id, object_id, total_size, chunk_size,
                total_chunks, chunks_received, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """)

        self.get_upload_session_stmt = self.cassandra.prepare("""
            SELECT
                upload_id, workspace, document_id, document_metadata,
                s3_upload_id, object_id, total_size, chunk_size,
                total_chunks, chunks_received, created_at, updated_at
            FROM upload_session
            WHERE upload_id = ?
        """)

        self.update_upload_session_chunk_stmt = self.cassandra.prepare("""
            UPDATE upload_session
            SET chunks_received = chunks_received + ?,
                updated_at = ?
            WHERE upload_id = ?
        """)

        self.delete_upload_session_stmt = self.cassandra.prepare("""
            DELETE FROM upload_session
            WHERE upload_id = ?
        """)

        self.list_upload_sessions_stmt = self.cassandra.prepare("""
            SELECT
                upload_id, document_id, document_metadata,
                total_size, chunk_size, total_chunks,
                chunks_received, created_at, updated_at
            FROM upload_session
            WHERE workspace = ?
        """)

        # Child document queries
        self.list_children_stmt = self.cassandra.prepare("""
            SELECT
                id, workspace, time, kind, title, comments, metadata, tags,
                object_id, parent_id, document_type
            FROM document
            WHERE workspace = ? AND parent_id = ?
            ALLOW FILTERING
        """)

        if self._chunk_body_replicas_enabled():
            self.insert_chunk_body_replica_stmt = self.cassandra.prepare("""
                INSERT INTO chunk_body_replica
                (workspace, bucket, object_id, body)
                VALUES (?, ?, ?, ?)
            """)

            self.get_chunk_body_replicas_stmt = self.cassandra.prepare("""
                SELECT object_id, body
                FROM chunk_body_replica
                WHERE workspace = ? AND bucket = ? AND object_id IN ?
            """)

            self.delete_chunk_body_replica_stmt = self.cassandra.prepare("""
                DELETE FROM chunk_body_replica
                WHERE workspace = ? AND bucket = ? AND object_id = ?
            """)

    def _chunk_body_replicas_enabled(self):
        return getattr(self, "chunk_body_replica_buckets", 0) > 0

    def _chunk_body_replica_bucket(self, object_id):
        return object_id.int % self.chunk_body_replica_buckets

    async def document_exists(self, workspace, id):

        rows = await async_execute(
            self.cassandra,
            self.test_document_exists_stmt,
            (workspace, id),
        )

        return bool(rows)

    async def add_document(self, workspace, document, object_id):

        logger.info(f"Adding document {document.id} {object_id}")

        metadata = [
            (
                *term_to_tuple(v.s), *term_to_tuple(v.p), *term_to_tuple(v.o)
            )
            for v in document.metadata
        ]

        # Get parent_id and document_type from document, defaulting if not set
        parent_id = getattr(document, 'parent_id', '') or ''
        document_type = getattr(document, 'document_type', 'source') or 'source'

        try:
            await async_execute(
                self.cassandra,
                self.insert_document_stmt,
                (
                    document.id, workspace, int(document.time * 1000),
                    document.kind, document.title, document.comments,
                    metadata, document.tags, object_id,
                    parent_id, document_type
                ),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Add complete")

    async def update_document(self, workspace, document):

        logger.info(f"Updating document {document.id}")

        metadata = [
            (
                *term_to_tuple(v.s), *term_to_tuple(v.p), *term_to_tuple(v.o)
            )
            for v in document.metadata
        ]

        try:
            await async_execute(
                self.cassandra,
                self.update_document_stmt,
                (
                    int(document.time * 1000), document.title,
                    document.comments, metadata, document.tags,
                    workspace, document.id
                ),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Update complete")

    async def remove_document(self, workspace, document_id):

        logger.info(f"Removing document {document_id}")

        try:
            await async_execute(
                self.cassandra,
                self.delete_document_stmt,
                (workspace, document_id),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Delete complete")

    async def list_documents(self, workspace):

        logger.debug("List documents...")

        try:
            rows = await async_execute(
                self.cassandra,
                self.list_document_stmt,
                (workspace,),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        lst = [
            DocumentMetadata(
                id = row[0],
                time = int(time.mktime(row[1].timetuple())),
                kind = row[2],
                title = row[3],
                comments = row[4],
                metadata = [
                    Triple(
                        s=tuple_to_term(m[0], m[1]),
                        p=tuple_to_term(m[2], m[3]),
                        o=tuple_to_term(m[4], m[5])
                    )
                    for m in (row[5] or [])
                ],
                tags = row[6] if row[6] else [],
                parent_id = row[8] if row[8] else "",
                document_type = row[9] if row[9] else "source",
            )
            for row in rows
        ]

        logger.debug("Done")

        return lst

    async def list_children(self, workspace, parent_id):
        """List all child documents for a given parent document ID in a workspace."""

        logger.debug(f"List children for parent {parent_id} in workspace {workspace}")

        try:
            rows = await async_execute(
                self.cassandra,
                self.list_children_stmt,
                (workspace, parent_id),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        lst = [
            DocumentMetadata(
                id = row[0],
                time = int(time.mktime(row[2].timetuple())),
                kind = row[3],
                title = row[4],
                comments = row[5],
                metadata = [
                    Triple(
                        s=tuple_to_term(m[0], m[1]),
                        p=tuple_to_term(m[2], m[3]),
                        o=tuple_to_term(m[4], m[5])
                    )
                    for m in (row[6] or [])
                ],
                tags = row[7] if row[7] else [],
                parent_id = row[9] if row[9] else "",
                document_type = row[10] if row[10] else "source",
            )
            for row in rows
        ]

        logger.debug("Done")

        return lst

    async def get_document(self, workspace, id):

        logger.debug("Get document")

        try:
            rows = await async_execute(
                self.cassandra,
                self.get_document_stmt,
                (workspace, id),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        for row in rows:
            doc = DocumentMetadata(
                id = id,
                time = int(time.mktime(row[0].timetuple())),
                kind = row[1],
                title = row[2],
                comments = row[3],
                metadata = [
                    Triple(
                        s=tuple_to_term(m[0], m[1]),
                        p=tuple_to_term(m[2], m[3]),
                        o=tuple_to_term(m[4], m[5])
                    )
                    for m in (row[4] or [])
                ],
                tags = row[5] if row[5] else [],
                parent_id = row[7] if row[7] else "",
                document_type = row[8] if row[8] else "source",
            )

            logger.debug("Done")
            return doc

        raise RuntimeError("No such document row?")

    async def get_document_object_id(self, workspace, id):

        logger.debug("Get document obj ID")

        try:
            rows = await async_execute(
                self.cassandra,
                self.get_document_stmt,
                (workspace, id),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        for row in rows:
            logger.debug("Done")
            return row[6]

        raise RuntimeError("No such document row?")

    async def get_document_object_ids(self, workspace, ids):

        unique_ids = list(dict.fromkeys(ids))
        if not unique_ids:
            return {}

        try:
            rows = await async_execute(
                self.cassandra,
                self.get_document_object_ids_stmt,
                (workspace, unique_ids),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        return {row[0]: row[1] for row in rows}

    @property
    def chunk_body_replica_io_timeout(self):
        configured = getattr(self, "_chunk_body_replica_io_timeout", None)
        if configured is None:
            return CHUNK_BODY_REPLICA_IO_TIMEOUT
        return configured

    @chunk_body_replica_io_timeout.setter
    def chunk_body_replica_io_timeout(self, value):
        self._chunk_body_replica_io_timeout = validate_chunk_body_replica_io_timeout(
            value
        )

    async def add_chunk_body_replica(self, workspace, object_id, body):
        if not self._chunk_body_replicas_enabled():
            return False

        object_id = object_id_as_uuid(object_id)
        if object_id is None or not isinstance(
                body, (bytes, bytearray, memoryview)
        ):
            return False

        await asyncio.wait_for(
            async_execute(
                self.cassandra,
                self.insert_chunk_body_replica_stmt,
                (
                    workspace,
                    self._chunk_body_replica_bucket(object_id),
                    object_id,
                    bytes(body),
                ),
            ),
            timeout=self.chunk_body_replica_io_timeout,
        )
        return True

    async def get_chunk_body_replicas(self, workspace, object_ids):
        if not self._chunk_body_replicas_enabled():
            return {}

        buckets = {}
        for value in object_ids:
            object_id = object_id_as_uuid(value)
            if object_id is not None:
                bucket = self._chunk_body_replica_bucket(object_id)
                buckets.setdefault(bucket, set()).add(object_id)

        results = {}
        bucket_iter = iter(buckets.items())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.chunk_body_replica_io_timeout

        async def read_worker():
            for bucket, ids in bucket_iter:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return
                try:
                    rows = await asyncio.wait_for(
                        async_execute(
                            self.cassandra, self.get_chunk_body_replicas_stmt,
                            (workspace, bucket, list(ids)),
                            budget=self.chunk_body_replica_read_budget,
                        ),
                        timeout=remaining,
                    )
                except Exception as e:
                    logger.warning(
                        "Chunk body replica bucket read failed: %s",
                        type(e).__name__,
                    )
                    continue

                for row in rows or ():
                    try:
                        object_id, body = row
                    except (ValueError, TypeError):
                        continue
                    object_id = object_id_as_uuid(object_id)
                    if object_id in ids:
                        results[object_id] = body

        workers = [
            asyncio.create_task(read_worker())
            for _ in range(
                min(
                    LIBRARY_CHUNK_BODY_REPLICA_MAX_IN_FLIGHT_READS,
                    len(buckets),
                )
            )
        ]
        try:
            await asyncio.gather(*(asyncio.shield(worker) for worker in workers))
        except BaseException:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise

        return results

    async def remove_chunk_body_replica(self, workspace, object_id):
        if not self._chunk_body_replicas_enabled():
            return False

        object_id = object_id_as_uuid(object_id)
        if object_id is None:
            return False

        await async_execute(
            self.cassandra, self.delete_chunk_body_replica_stmt,
            (workspace, self._chunk_body_replica_bucket(object_id), object_id),
        )
        return True

    async def processing_exists(self, workspace, id):

        rows = await async_execute(
            self.cassandra,
            self.test_processing_exists_stmt,
            (workspace, id),
        )

        return bool(rows)

    async def add_processing(self, workspace, processing):

        logger.info(f"Adding processing {processing.id}")

        try:
            await async_execute(
                self.cassandra,
                self.insert_processing_stmt,
                (
                    processing.id, processing.document_id,
                    int(processing.time * 1000), processing.flow,
                    workspace, processing.collection,
                    processing.tags
                ),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Add complete")

    async def remove_processing(self, workspace, processing_id):

        logger.info(f"Removing processing {processing_id}")

        try:
            await async_execute(
                self.cassandra,
                self.delete_processing_stmt,
                (workspace, processing_id),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Delete complete")

    async def list_processing(self, workspace):

        logger.debug("List processing objects")

        try:
            rows = await async_execute(
                self.cassandra,
                self.list_processing_stmt,
                (workspace,),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        lst = [
            ProcessingMetadata(
                id = row[0],
                document_id = row[1],
                time = int(time.mktime(row[2].timetuple())),
                flow = row[3],
                collection = row[4],
                tags = row[5] if row[5] else [],
            )
            for row in rows
        ]

        logger.debug("Done")

        return lst

    # Upload session methods

    async def create_upload_session(
        self,
        upload_id,
        workspace,
        document_id,
        document_metadata,
        s3_upload_id,
        object_id,
        total_size,
        chunk_size,
        total_chunks,
    ):
        """Create a new upload session for chunked upload."""

        logger.info(f"Creating upload session {upload_id}")

        now = int(time.time() * 1000)

        try:
            await async_execute(
                self.cassandra,
                self.insert_upload_session_stmt,
                (
                    upload_id, workspace, document_id, document_metadata,
                    s3_upload_id, object_id, total_size, chunk_size,
                    total_chunks, {}, now, now
                ),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Upload session created")

    async def get_upload_session(self, upload_id):
        """Get an upload session by ID."""

        logger.debug(f"Get upload session {upload_id}")

        try:
            rows = await async_execute(
                self.cassandra,
                self.get_upload_session_stmt,
                (upload_id,),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        for row in rows:
            session = {
                "upload_id": row[0],
                "workspace": row[1],
                "document_id": row[2],
                "document_metadata": row[3],
                "s3_upload_id": row[4],
                "object_id": row[5],
                "total_size": row[6],
                "chunk_size": row[7],
                "total_chunks": row[8],
                "chunks_received": row[9] if row[9] else {},
                "created_at": row[10],
                "updated_at": row[11],
            }
            logger.debug("Done")
            return session

        return None

    async def update_upload_session_chunk(self, upload_id, chunk_index, etag):
        """Record a successfully uploaded chunk."""

        logger.debug(f"Update upload session {upload_id} chunk {chunk_index}")

        now = int(time.time() * 1000)

        try:
            await async_execute(
                self.cassandra,
                self.update_upload_session_chunk_stmt,
                (
                    {chunk_index: etag},
                    now,
                    upload_id
                ),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Chunk recorded")

    async def delete_upload_session(self, upload_id):
        """Delete an upload session."""

        logger.info(f"Deleting upload session {upload_id}")

        try:
            await async_execute(
                self.cassandra,
                self.delete_upload_session_stmt,
                (upload_id,),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        logger.debug("Upload session deleted")

    async def list_upload_sessions(self, workspace):
        """List all upload sessions for a workspace."""

        logger.debug(f"List upload sessions for {workspace}")

        try:
            rows = await async_execute(
                self.cassandra,
                self.list_upload_sessions_stmt,
                (workspace,),
            )
        except Exception:
            logger.error("Exception occurred", exc_info=True)
            raise

        sessions = []
        for row in rows:
            chunks_received = row[6] if row[6] else {}
            sessions.append({
                "upload_id": row[0],
                "document_id": row[1],
                "document_metadata": row[2],
                "total_size": row[3],
                "chunk_size": row[4],
                "total_chunks": row[5],
                "chunks_received": len(chunks_received),
                "created_at": row[7],
                "updated_at": row[8],
            })

        logger.debug("Done")
        return sessions
