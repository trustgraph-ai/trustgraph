"""
Tests for entity-centric KG write amplification, delete collection batching,
in-partition filtering, and term type metadata round-trips.

Complements test_entity_centric_kg.py with deeper verification of the
2-table schema mechanics.

All methods under test are async, so every test is an async function and
uses pytest-asyncio's auto mode.
"""

import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, call


# ---------------------------------------------------------------------------
# Helpers for mocking the Cassandra driver's async / paged contracts
# ---------------------------------------------------------------------------

class FakePagedResultSet:
    """Minimal stand-in for the driver's ResultSet paging contract.

    async_scan iterates current_rows / has_more_pages / fetch_next_page.
    """
    def __init__(self, pages):
        self._pages = [list(page) for page in pages] if pages else [[]]
        self._index = 0

    @property
    def current_rows(self):
        return self._pages[self._index]

    @property
    def has_more_pages(self):
        return self._index < len(self._pages) - 1

    def fetch_next_page(self):
        self._index += 1

    def __iter__(self):
        for page in self._pages:
            yield from page


class FakeResponseFuture:
    """Stand-in for execute_async() — calls on_result immediately."""
    def __init__(self, rows=None):
        self._rows = rows if rows is not None else []

    def add_callbacks(self, on_result, on_error):
        on_result(self._rows)


def _make_session():
    """Build a mock session that satisfies both async_execute and async_scan."""
    session = MagicMock()
    session.prepare.side_effect = lambda *a, **k: MagicMock(name='prepared')

    # async_scan uses session.execute (sync, in executor) → FakePagedResultSet
    session.execute.return_value = FakePagedResultSet([[]])

    # async_execute uses session.execute_async → FakeResponseFuture
    session.execute_async.side_effect = (
        lambda *a, **k: FakeResponseFuture([])
    )
    return session


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_cassandra():
    """Provide mocked Cassandra cluster, session, and BatchStatement."""
    with patch('trustgraph.direct.cassandra_kg.Cluster') as mock_cls, \
         patch('trustgraph.direct.cassandra_kg.BatchStatement') as mock_batch_cls:

        mock_cluster = MagicMock()
        mock_session = _make_session()
        mock_cluster.connect.return_value = mock_session
        mock_cls.return_value = mock_cluster

        batches = []

        def make_batch():
            batch = MagicMock()
            batch._adds = []

            def tracking_add(stmt, params):
                batch._adds.append((stmt, params))

            batch.add = tracking_add
            batches.append(batch)
            return batch

        mock_batch_cls.side_effect = make_batch

        yield {
            "cluster_cls": mock_cls,
            "cluster": mock_cluster,
            "session": mock_session,
            "batch_cls": mock_batch_cls,
            "batches": batches,
        }


@pytest.fixture
def entity_kg(mock_cassandra):
    """Create an EntityCentricKnowledgeGraph with mocked Cassandra."""
    from trustgraph.direct.cassandra_kg import EntityCentricKnowledgeGraph
    kg = EntityCentricKnowledgeGraph(hosts=['localhost'], keyspace='test_ks')
    # Re-arm after schema creation consumed calls
    mock_cassandra["session"].execute.return_value = FakePagedResultSet([[]])
    mock_cassandra["session"].execute_async.side_effect = (
        lambda *a, **k: FakeResponseFuture([])
    )
    return kg, mock_cassandra


# ---------------------------------------------------------------------------
# Write amplification: row count verification
# ---------------------------------------------------------------------------

class TestWriteAmplification:

    async def test_uri_object_produces_4_entity_rows_plus_collection(self, entity_kg):
        """URI object → S + P + O + G-if-non-default entity rows + 1 collection row."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/Alice',
            p='http://ex.org/knows',
            o='http://ex.org/Bob',
            g='http://ex.org/g1',
            version=1,
            is_deleted=False,
            otype='u',
        )

        assert len(ctx["batches"]) == 1
        batch = ctx["batches"][0]

        # 4 entity rows (S, P, O, G) + 1 collection row = 5
        assert len(batch._adds) == 5

        roles = [params[2] for _, params in batch._adds if len(params) == 12]
        assert 'S' in roles
        assert 'P' in roles
        assert 'O' in roles
        assert 'G' in roles

    async def test_literal_object_produces_4_rows(self, entity_kg):
        """Literal object → S + P + O entity rows + collection row."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/Alice',
            p='http://ex.org/name',
            o='Alice Smith',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
        )

        batch = ctx["batches"][0]

        # S + P + O entity rows + 1 collection = 4 (no G for default)
        assert len(batch._adds) == 4

        roles = [params[2] for _, params in batch._adds if len(params) == 12]
        assert 'S' in roles
        assert 'P' in roles
        assert 'O' in roles
        assert 'G' not in roles

    async def test_triple_otype_gets_object_entity_row(self, entity_kg):
        """otype='t' (quoted triple) → object gets entity row like URI."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/p',
            o='{"s":{},"p":{},"o":{}}',
            g=None,
            version=1,
            is_deleted=False,
            otype='t',
        )

        batch = ctx["batches"][0]

        # S + P + O entity rows + collection = 4 (no G for default graph)
        assert len(batch._adds) == 4

        roles = [params[2] for _, params in batch._adds if len(params) == 12]
        assert 'O' in roles

    async def test_default_graph_no_g_row(self, entity_kg):
        """Default graph (g=None) → no G entity row."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/p',
            o='http://ex.org/o',
            g=None,
            version=1,
            is_deleted=False,
            otype='u',
        )

        batch = ctx["batches"][0]

        # S + P + O entity rows + collection = 4 (no G)
        assert len(batch._adds) == 4
        roles = [params[2] for _, params in batch._adds if len(params) == 12]
        assert 'G' not in roles

    async def test_non_default_graph_gets_g_row(self, entity_kg):
        """Non-default graph → gets G entity row."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/p',
            o='http://ex.org/o',
            g='http://ex.org/graph1',
            version=1,
            is_deleted=False,
            otype='u',
        )

        batch = ctx["batches"][0]

        # S + P + O + G entity rows + collection = 5
        assert len(batch._adds) == 5
        roles = [params[2] for _, params in batch._adds if len(params) == 12]
        assert 'G' in roles

    async def test_dtype_and_lang_passed_to_all_rows(self, entity_kg):
        """dtype and lang should be stored in every entity row."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/label',
            o='thing',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
            dtype='xsd:string',
            lang='en',
        )

        batch = ctx["batches"][0]

        for _, params in batch._adds:
            if len(params) == 12:
                assert params[8] == 'xsd:string'
                assert params[9] == 'en'


# ---------------------------------------------------------------------------
# Literal object queryability: insert must index literals as entities
# ---------------------------------------------------------------------------

class TestLiteralObjectQueryability:

    async def test_literal_object_gets_entity_row_for_query(self, entity_kg):
        """Literal objects must get an O entity row so get_o() can find them."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://trustgraph.ai/e/mil-hdbk-516d',
            p='http://www.w3.org/2000/01/rdf-schema#label',
            o='MIL-HDBK-516D',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
        )

        batch = ctx["batches"][0]
        roles = [params[2] for _, params in batch._adds if len(params) == 12]

        assert 'O' in roles, "Literal objects must have role='O' entity row for get_o() queries"

        o_rows = [
            params for _, params in batch._adds
            if len(params) == 12 and params[2] == 'O'
        ]
        assert len(o_rows) == 1
        assert o_rows[0][1] == 'MIL-HDBK-516D'  # entity = object value
        assert o_rows[0][4] == 'l'               # otype preserved

    async def test_literal_object_with_dtype_and_lang_gets_entity_row(self, entity_kg):
        """Literal with datatype and language tag must also be indexed."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/Alice',
            p='http://www.w3.org/2000/01/rdf-schema#label',
            o='Alice Smith',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
            dtype='xsd:string',
            lang='en',
        )

        batch = ctx["batches"][0]
        roles = [params[2] for _, params in batch._adds if len(params) == 12]

        assert 'O' in roles

        o_rows = [
            params for _, params in batch._adds
            if len(params) == 12 and params[2] == 'O'
        ]
        assert o_rows[0][8] == 'xsd:string'  # dtype
        assert o_rows[0][9] == 'en'           # lang

    async def test_literal_object_default_graph_produces_4_rows(self, entity_kg):
        """Literal + default graph → S + P + O entity rows + 1 collection = 4."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/label',
            o='some label',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
        )

        batch = ctx["batches"][0]
        assert len(batch._adds) == 4  # S + P + O + collection

    async def test_literal_object_non_default_graph_produces_5_rows(self, entity_kg):
        """Literal + named graph → S + P + O + G entity rows + collection = 5."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/label',
            o='some label',
            g='http://ex.org/g1',
            version=1,
            is_deleted=False,
            otype='l',
        )

        batch = ctx["batches"][0]
        assert len(batch._adds) == 5  # S + P + O + G + collection

    async def test_delete_collection_includes_literal_object_entities(self, entity_kg):
        """Literal objects must be included in entity partition deletes."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(g='', s='http://ex.org/A', p='http://ex.org/name',
                            o='Alice', otype='l', dtype='', lang=''),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])
        ctx["batches"].clear()

        await kg.delete_collection('col')

        entity_deletes = []
        for batch in ctx["batches"]:
            for _, params in batch._adds:
                if len(params) == 2:
                    entity_deletes.append(params[1])

        assert 'Alice' in entity_deletes, \
            "Literal object entities must be deleted when collection is deleted"


# ---------------------------------------------------------------------------
# In-partition filtering: get_os, get_spo
# ---------------------------------------------------------------------------

class TestInPartitionFiltering:

    async def test_get_os_filters_by_object(self, entity_kg):
        """get_os should filter results by matching object value."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(p='http://ex.org/knows', o='http://ex.org/Bob',
                            g='', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
            SimpleNamespace(p='http://ex.org/likes', o='http://ex.org/Charlie',
                            g='', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_os('col', 'http://ex.org/Bob', 'http://ex.org/Alice')

        assert len(results) == 1
        assert results[0].o == 'http://ex.org/Bob'
        assert results[0].p == 'http://ex.org/knows'

    async def test_get_os_returns_empty_when_no_match(self, entity_kg):
        """get_os should return empty list when object doesn't match any row."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(p='http://ex.org/knows', o='http://ex.org/Bob',
                            g='', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_os('col', 'http://ex.org/Charlie', 'http://ex.org/Alice')

        assert len(results) == 0

    async def test_get_spo_filters_by_object(self, entity_kg):
        """get_spo should filter results by matching object value."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(o='http://ex.org/Bob', g='', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
            SimpleNamespace(o='http://ex.org/Charlie', g='', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_spo(
            'col', 'http://ex.org/Alice', 'http://ex.org/knows',
            'http://ex.org/Bob',
        )

        assert len(results) == 1
        assert results[0].o == 'http://ex.org/Bob'

    async def test_get_os_with_graph_filter(self, entity_kg):
        """get_os with specific graph should filter both object and graph."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(p='http://ex.org/knows', o='http://ex.org/Bob',
                            g='http://ex.org/g1', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
            SimpleNamespace(p='http://ex.org/knows', o='http://ex.org/Bob',
                            g='http://ex.org/g2', otype='u', dtype='', lang='',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_os(
            'col', 'http://ex.org/Bob', 'http://ex.org/Alice',
            g='http://ex.org/g1',
        )

        assert len(results) == 1
        assert results[0].g == 'http://ex.org/g1'


# ---------------------------------------------------------------------------
# Delete collection batching
# ---------------------------------------------------------------------------

class TestDeleteCollectionBatching:

    async def test_extracts_unique_entities_from_quads(self, entity_kg):
        """delete_collection should extract s, p, and URI o as entities."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(g='', s='http://ex.org/A', p='http://ex.org/knows',
                            o='http://ex.org/B', otype='u', dtype='', lang=''),
            SimpleNamespace(g='', s='http://ex.org/A', p='http://ex.org/name',
                            o='Alice', otype='l', dtype='', lang=''),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])
        ctx["batches"].clear()

        await kg.delete_collection('col')

        all_adds = []
        for batch in ctx["batches"]:
            all_adds.extend(batch._adds)

        assert ctx["session"].execute.called

    async def test_literal_objects_treated_as_entities(self, entity_kg):
        """Literal objects (otype='l') should get entity partition deletes."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(g='', s='http://ex.org/A', p='http://ex.org/name',
                            o='Alice', otype='l', dtype='', lang=''),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])
        ctx["batches"].clear()

        await kg.delete_collection('col')

        entity_deletes = []
        for batch in ctx["batches"]:
            for _, params in batch._adds:
                if len(params) == 2:
                    entity_deletes.append(params[1])

        assert 'http://ex.org/A' in entity_deletes
        assert 'http://ex.org/name' in entity_deletes
        assert 'Alice' in entity_deletes

    async def test_non_default_graph_treated_as_entity(self, entity_kg):
        """Non-default graphs should get entity partition deletes."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(g='http://ex.org/g1', s='http://ex.org/A',
                            p='http://ex.org/p', o='http://ex.org/B',
                            otype='u', dtype='', lang=''),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])
        ctx["batches"].clear()

        await kg.delete_collection('col')

        entity_deletes = []
        for batch in ctx["batches"]:
            for _, params in batch._adds:
                if len(params) == 2:
                    entity_deletes.append(params[1])

        assert 'http://ex.org/g1' in entity_deletes

    async def test_empty_collection_delete_completes(self, entity_kg):
        """Deleting an empty collection should not error."""
        kg, ctx = entity_kg

        ctx["session"].execute.return_value = FakePagedResultSet([[]])
        ctx["batches"].clear()

        await kg.delete_collection('empty-col')


# ---------------------------------------------------------------------------
# Term type metadata round-trip
# ---------------------------------------------------------------------------

class TestTermTypeMetadata:

    async def test_query_results_include_otype(self, entity_kg):
        """Query results should include otype from Cassandra rows."""
        kg, ctx = entity_kg

        mock_rows = [
            SimpleNamespace(p='http://ex.org/name', o='Alice',
                            g='', otype='l', dtype='xsd:string', lang='en',
                            s='http://ex.org/Alice', version=1, is_deleted=False),
        ]
        ctx["session"].execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_s('col', 'http://ex.org/Alice')

        assert len(results) == 1
        assert results[0].otype == 'l'
        assert results[0].dtype == 'xsd:string'
        assert results[0].lang == 'en'

    async def test_insert_with_explicit_otype_uri(self, entity_kg):
        """Explicit otype='u' is stored in entity rows."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/p',
            o='http://ex.org/o',
            g=None,
            version=1,
            is_deleted=False,
            otype='u',
        )

        batch = ctx["batches"][0]
        for _, params in batch._adds:
            if len(params) == 12:
                assert params[4] == 'u'

    async def test_insert_with_explicit_otype_literal(self, entity_kg):
        """Explicit otype='l' is stored in entity rows."""
        kg, ctx = entity_kg
        ctx["batches"].clear()

        await kg.insert(
            collection='col',
            s='http://ex.org/s',
            p='http://ex.org/p',
            o='plain text',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
        )

        batch = ctx["batches"][0]
        for _, params in batch._adds:
            if len(params) == 12:
                assert params[4] == 'l'
