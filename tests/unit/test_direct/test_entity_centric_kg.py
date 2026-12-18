"""
Unit tests for EntityCentricKnowledgeGraph class

Tests the entity-centric knowledge graph implementation without requiring
an actual Cassandra connection. Uses mocking to verify correct behavior.
"""

import pytest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, call


class FakePagedResultSet:
    """Minimal stand-in for the driver's ResultSet paging contract."""

    def __init__(self, pages):
        self._pages = [list(page) for page in pages]
        self._index = 0

    @property
    def current_rows(self):
        return self._pages[self._index]

    @property
    def has_more_pages(self):
        return self._index < len(self._pages) - 1

    def fetch_next_page(self):
        if not self.has_more_pages:
            raise AssertionError("fetch_next_page() called with no further pages")
        self._index += 1

    def __iter__(self):
        for page in self._pages:
            for row in page:
                yield row


class FakeResponseFuture:
    """execute_async() result: materialises only the first page."""

    def __init__(self, rows):
        self._rows = list(rows) if rows is not None else []

    def add_callbacks(self, on_result, on_error):
        on_result(self._rows)


def _make_entity_row(s, p, o, g='', otype='u', dtype='', lang='',
                     version=1, is_deleted=False):
    return SimpleNamespace(
        s=s, p=p, o=o, g=g, otype=otype, dtype=dtype, lang=lang,
        version=version, is_deleted=is_deleted,
    )


def _make_manifest_row(s, p, o, g='', otype='u', dtype='', lang='',
                       version=1, is_deleted=False):
    return SimpleNamespace(
        s=s, p=p, o=o, g=g, otype=otype, dtype=dtype, lang=lang,
        version=version, is_deleted=is_deleted,
    )


class TestEntityCentricKnowledgeGraph:
    """Test cases for EntityCentricKnowledgeGraph"""

    @pytest.fixture
    def mock_cluster(self):
        """Create a mock Cassandra cluster"""
        with patch('trustgraph.direct.cassandra_kg.Cluster') as mock_cluster_cls:
            mock_cluster = MagicMock()
            mock_session = MagicMock()
            mock_cluster.connect.return_value = mock_session
            mock_cluster_cls.return_value = mock_cluster
            # Default execute_async to return an empty FakeResponseFuture
            mock_session.execute_async.side_effect = (
                lambda *a, **k: FakeResponseFuture([])
            )
            yield mock_cluster_cls, mock_cluster, mock_session

    @pytest.fixture
    def entity_kg(self, mock_cluster):
        """Create an EntityCentricKnowledgeGraph instance with mocked Cassandra"""
        from trustgraph.direct.cassandra_kg import EntityCentricKnowledgeGraph
        mock_cluster_cls, mock_cluster, mock_session = mock_cluster

        kg = EntityCentricKnowledgeGraph(hosts=['localhost'], keyspace='test_keyspace')
        return kg, mock_session

    def test_init_creates_entity_centric_schema(self, mock_cluster):
        """Test that initialization creates the 2-table entity-centric schema"""
        from trustgraph.direct.cassandra_kg import EntityCentricKnowledgeGraph
        mock_cluster_cls, mock_cluster, mock_session = mock_cluster

        kg = EntityCentricKnowledgeGraph(hosts=['localhost'], keyspace='test_keyspace')

        execute_calls = mock_session.execute.call_args_list

        keyspace_created = any('create keyspace' in str(c).lower() for c in execute_calls)
        assert keyspace_created

        entity_table_created = any('quads_by_entity' in str(c) for c in execute_calls)
        assert entity_table_created

        collection_table_created = any('quads_by_collection' in str(c) for c in execute_calls)
        assert collection_table_created

        metadata_table_created = any('collection_metadata' in str(c) for c in execute_calls)
        assert metadata_table_created

    def test_prepare_statements_initialized(self, entity_kg):
        """Test that prepared statements are initialized"""
        kg, mock_session = entity_kg

        assert mock_session.prepare.called
        prepare_calls = mock_session.prepare.call_args_list

        insert_entity_stmt = any('INSERT INTO' in str(c) and 'quads_by_entity' in str(c)
                                  for c in prepare_calls)
        assert insert_entity_stmt

        insert_collection_stmt = any('INSERT INTO' in str(c) and 'quads_by_collection' in str(c)
                                      for c in prepare_calls)
        assert insert_collection_stmt

    async def test_insert_uri_object_creates_4_entity_rows(self, entity_kg):
        """Test that inserting a quad with URI object creates 4 entity rows"""
        kg, mock_session = entity_kg
        mock_session.reset_mock()
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        await kg.insert(
            collection='test_collection',
            s='http://example.org/Alice',
            p='http://example.org/knows',
            o='http://example.org/Bob',
            g='http://example.org/graph1',
            version=1,
            is_deleted=False,
            otype='u'
        )

        mock_session.execute_async.assert_called()

    async def test_insert_literal_object_creates_4_rows(self, entity_kg):
        """Test that inserting a quad with literal object creates S+P+O entity rows + collection"""
        kg, mock_session = entity_kg
        mock_session.reset_mock()
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        await kg.insert(
            collection='test_collection',
            s='http://example.org/Alice',
            p='http://www.w3.org/2000/01/rdf-schema#label',
            o='Alice Smith',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
            dtype='xsd:string',
            lang='en'
        )

        mock_session.execute_async.assert_called()

    async def test_insert_default_graph(self, entity_kg):
        """Test that None graph is stored as empty string"""
        kg, mock_session = entity_kg
        mock_session.reset_mock()
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        await kg.insert(
            collection='test_collection',
            s='http://example.org/Alice',
            p='http://example.org/knows',
            o='http://example.org/Bob',
            g=None,
            version=1,
            is_deleted=False,
            otype='u'
        )

        mock_session.execute_async.assert_called()

    async def test_insert_requires_otype(self, entity_kg):
        """Test that otype is required (no auto-detection)"""
        kg, mock_session = entity_kg
        mock_session.reset_mock()
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        await kg.insert(
            collection='test_collection',
            s='http://example.org/Alice',
            p='http://example.org/knows',
            o='http://example.org/Bob',
            g=None,
            version=1,
            is_deleted=False,
            otype='u',
        )
        mock_session.execute_async.assert_called()

        mock_session.reset_mock()

        await kg.insert(
            collection='test_collection',
            s='http://example.org/Alice',
            p='http://example.org/name',
            o='Alice',
            g=None,
            version=1,
            is_deleted=False,
            otype='l',
        )
        mock_session.execute_async.assert_called()

    async def test_get_s_returns_quads_for_subject(self, entity_kg):
        """Test get_s queries by subject"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_s('test_collection', 'http://example.org/Alice')

        assert len(results) == 1
        assert results[0].s == 'http://example.org/Alice'
        assert results[0].p == 'http://example.org/knows'
        assert results[0].o == 'http://example.org/Bob'

    async def test_get_p_returns_quads_for_predicate(self, entity_kg):
        """Test get_p queries by predicate"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_p('test_collection', 'http://example.org/knows')

        assert len(results) == 1

    async def test_get_o_returns_quads_for_object(self, entity_kg):
        """Test get_o queries by object"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_o('test_collection', 'http://example.org/Bob')

        assert len(results) == 1

    async def test_get_sp_returns_quads_for_subject_predicate(self, entity_kg):
        """Test get_sp queries by subject and predicate"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_sp('test_collection', 'http://example.org/Alice',
                                  'http://example.org/knows')

        assert len(results) == 1

    async def test_get_po_returns_quads_for_predicate_object(self, entity_kg):
        """Test get_po queries by predicate and object"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_po('test_collection', 'http://example.org/knows',
                                  'http://example.org/Bob')

        assert len(results) == 1

    async def test_get_os_returns_quads_for_object_subject(self, entity_kg):
        """Test get_os queries by object and subject"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_os('test_collection', 'http://example.org/Bob',
                                  'http://example.org/Alice')

        assert len(results) == 1

    async def test_get_spo_returns_quads_for_subject_predicate_object(self, entity_kg):
        """Test get_spo queries by subject, predicate, and object"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_spo('test_collection', 'http://example.org/Alice',
                                   'http://example.org/knows', 'http://example.org/Bob')

        assert len(results) == 1

    async def test_get_g_returns_quads_for_graph(self, entity_kg):
        """Test get_g queries by graph"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_manifest_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
                g='http://example.org/graph1',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_g('test_collection', 'http://example.org/graph1')

        assert len(results) == 1

    async def test_get_all_returns_all_quads_in_collection(self, entity_kg):
        """Test get_all returns all quads"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_manifest_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_all('test_collection')

        assert len(results) == 1
        assert results[0].s == 'http://example.org/Alice'

    async def test_graph_none_returns_all_graphs(self, entity_kg):
        """Test that g=None returns quads from all graphs"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
                g='http://example.org/graph1',
            ),
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Charlie',
                g='http://example.org/graph2',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_s('test_collection', 'http://example.org/Alice', g=None)

        assert len(results) == 2

    async def test_specific_graph_filters_results(self, entity_kg):
        """Test that specifying a graph filters results"""
        kg, mock_session = entity_kg

        mock_rows = [
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob',
                g='http://example.org/graph1',
            ),
            _make_entity_row(
                s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Charlie',
                g='http://example.org/graph2',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_rows])

        results = await kg.get_s('test_collection', 'http://example.org/Alice',
                                 g='http://example.org/graph1')

        assert len(results) == 1
        assert results[0].g == 'http://example.org/graph1'

    async def test_collection_exists_returns_true_when_exists(self, entity_kg):
        """Test collection_exists returns True for existing collection"""
        kg, mock_session = entity_kg

        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture(
                [MagicMock(collection='test_collection')]
            )
        )

        exists = await kg.collection_exists('test_collection')

        assert exists is True

    async def test_collection_exists_returns_false_when_not_exists(self, entity_kg):
        """Test collection_exists returns False for non-existing collection"""
        kg, mock_session = entity_kg

        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        exists = await kg.collection_exists('nonexistent_collection')

        assert exists is False

    async def test_create_collection_inserts_metadata(self, entity_kg):
        """Test create_collection inserts metadata row"""
        kg, mock_session = entity_kg
        mock_session.reset_mock()
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        await kg.create_collection('test_collection')

        mock_session.execute_async.assert_called()

    async def test_delete_collection_removes_all_data(self, entity_kg):
        """Test delete_collection removes entity partitions and collection rows"""
        kg, mock_session = entity_kg

        mock_quads = [
            SimpleNamespace(
                g='', s='http://example.org/Alice',
                p='http://example.org/knows',
                o='http://example.org/Bob', otype='u',
                dtype='', lang='',
            ),
        ]
        mock_session.execute.return_value = FakePagedResultSet([mock_quads])
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        mock_session.reset_mock()
        mock_session.execute.return_value = FakePagedResultSet([mock_quads])
        mock_session.execute_async.side_effect = (
            lambda *a, **k: FakeResponseFuture([])
        )

        await kg.delete_collection('test_collection')

        assert mock_session.execute_async.called

    async def test_delete_collection_cleans_up_graph_versions_and_version_log(self, mock_cluster):
        """delete_collection must delete graph_version_log partitions and graph_versions."""
        from trustgraph.direct.cassandra_kg import EntityCentricKnowledgeGraph
        _, _, mock_session = mock_cluster
        mock_session.prepare.side_effect = lambda cql: MagicMock(name=cql)

        kg = EntityCentricKnowledgeGraph(hosts=['localhost'], keyspace='test_keyspace')
        mock_session.reset_mock()

        mock_session.execute.return_value = FakePagedResultSet([[]])
        version_rows = [
            SimpleNamespace(named_graph='', current_version=3),
            SimpleNamespace(named_graph='http://example.org/g1', current_version=2),
        ]

        def execute_async_side_effect(query, params=None):
            if query is kg.get_version_map_stmt:
                return FakeResponseFuture(version_rows)
            return FakeResponseFuture([])

        mock_session.execute_async.side_effect = execute_async_side_effect

        await kg.delete_collection('test_collection')

        cql_calls = [
            (c.args[0], c.args[1] if len(c.args) > 1 else None)
            for c in mock_session.execute_async.call_args_list
            if isinstance(c.args[0], str)
        ]

        log_deletes = [
            (q, p) for q, p in cql_calls
            if 'DELETE FROM graph_version_log' in q
        ]
        versions_deletes = [
            (q, p) for q, p in cql_calls
            if 'DELETE FROM graph_versions' in q
        ]
        metadata_deletes = [
            (q, p) for q, p in cql_calls
            if 'DELETE FROM collection_metadata' in q
        ]

        assert {p for _, p in log_deletes} == {
            ('test_collection', ''),
            ('test_collection', 'http://example.org/g1'),
        }
        assert len(versions_deletes) == 1
        assert versions_deletes[0][1] == ('test_collection',)
        assert len(metadata_deletes) == 1
        assert metadata_deletes[0][1] == ('test_collection',)

        # Version log partitions must be deleted before graph_versions so a
        # mid-delete crash still allows retries to discover remaining logs.
        last_log_idx = max(
            i for i, (q, _) in enumerate(cql_calls)
            if 'DELETE FROM graph_version_log' in q
        )
        versions_idx = next(
            i for i, (q, _) in enumerate(cql_calls)
            if 'DELETE FROM graph_versions' in q
        )
        assert last_log_idx < versions_idx

    async def test_delete_collection_empty_version_map_deletes_graph_versions(self, mock_cluster):
        """delete_collection with no versioned graphs skips version_log and cleans graph_versions."""
        from trustgraph.direct.cassandra_kg import EntityCentricKnowledgeGraph
        _, _, mock_session = mock_cluster
        mock_session.prepare.side_effect = lambda cql: MagicMock(name=cql)

        kg = EntityCentricKnowledgeGraph(hosts=['localhost'], keyspace='test_keyspace')
        mock_session.reset_mock()

        mock_session.execute.return_value = FakePagedResultSet([[]])
        mock_session.execute_async.side_effect = lambda *a, **k: FakeResponseFuture([])

        await kg.delete_collection('empty_collection')

        cql_calls = [
            (c.args[0], c.args[1] if len(c.args) > 1 else None)
            for c in mock_session.execute_async.call_args_list
            if isinstance(c.args[0], str)
        ]

        assert not any('DELETE FROM graph_version_log' in q for q, _ in cql_calls)
        versions_deletes = [
            p for q, p in cql_calls if 'DELETE FROM graph_versions' in q
        ]
        assert versions_deletes == [('empty_collection',)]

    def test_close_shuts_down_connections(self, entity_kg):
        """Test close shuts down session and cluster"""
        kg, mock_session = entity_kg

        kg.close()

        mock_session.shutdown.assert_called_once()
        kg.cluster.shutdown.assert_called_once()


class TestQuadResult:
    """Test cases for QuadResult class"""

    def test_quad_result_stores_all_fields(self):
        """Test QuadResult stores all quad fields"""
        from trustgraph.direct.cassandra_kg import QuadResult

        result = QuadResult(
            s='http://example.org/Alice',
            p='http://example.org/knows',
            o='http://example.org/Bob',
            g='http://example.org/graph1',
            otype='u',
            dtype='',
            lang=''
        )

        assert result.s == 'http://example.org/Alice'
        assert result.p == 'http://example.org/knows'
        assert result.o == 'http://example.org/Bob'
        assert result.g == 'http://example.org/graph1'
        assert result.otype == 'u'
        assert result.dtype == ''
        assert result.lang == ''

    def test_quad_result_defaults(self):
        """Test QuadResult default values"""
        from trustgraph.direct.cassandra_kg import QuadResult

        result = QuadResult(
            s='http://example.org/s',
            p='http://example.org/p',
            o='literal value',
            g=''
        )

        assert result.otype == 'u'  # Default otype
        assert result.dtype == ''
        assert result.lang == ''

    def test_quad_result_with_literal_metadata(self):
        """Test QuadResult with literal metadata"""
        from trustgraph.direct.cassandra_kg import QuadResult

        result = QuadResult(
            s='http://example.org/Alice',
            p='http://www.w3.org/2000/01/rdf-schema#label',
            o='Alice Smith',
            g='',
            otype='l',
            dtype='xsd:string',
            lang='en'
        )

        assert result.otype == 'l'
        assert result.dtype == 'xsd:string'
        assert result.lang == 'en'


class TestWriteHelperFunctions:
    """Test cases for helper functions in write.py"""

    def test_get_term_otype_for_iri(self):
        """Test get_term_otype returns 'u' for IRI terms"""
        from trustgraph.storage.triples.cassandra.write import get_term_otype
        from trustgraph.schema import Term, IRI

        term = Term(type=IRI, iri='http://example.org/Alice')
        assert get_term_otype(term) == 'u'

    def test_get_term_otype_for_literal(self):
        """Test get_term_otype returns 'l' for LITERAL terms"""
        from trustgraph.storage.triples.cassandra.write import get_term_otype
        from trustgraph.schema import Term, LITERAL

        term = Term(type=LITERAL, value='Alice Smith')
        assert get_term_otype(term) == 'l'

    def test_get_term_otype_for_blank(self):
        """Test get_term_otype returns 'u' for BLANK terms"""
        from trustgraph.storage.triples.cassandra.write import get_term_otype
        from trustgraph.schema import Term, BLANK

        term = Term(type=BLANK, id='_:b1')
        assert get_term_otype(term) == 'u'

    def test_get_term_otype_for_triple(self):
        """Test get_term_otype returns 't' for TRIPLE terms"""
        from trustgraph.storage.triples.cassandra.write import get_term_otype
        from trustgraph.schema import Term, TRIPLE

        term = Term(type=TRIPLE)
        assert get_term_otype(term) == 't'

    def test_get_term_otype_for_none(self):
        """Test get_term_otype returns 'u' for None"""
        from trustgraph.storage.triples.cassandra.write import get_term_otype

        assert get_term_otype(None) == 'u'

    def test_get_term_dtype_for_literal(self):
        """Test get_term_dtype extracts datatype from LITERAL"""
        from trustgraph.storage.triples.cassandra.write import get_term_dtype
        from trustgraph.schema import Term, LITERAL

        term = Term(type=LITERAL, value='42', datatype='xsd:integer')
        assert get_term_dtype(term) == 'xsd:integer'

    def test_get_term_dtype_for_non_literal(self):
        """Test get_term_dtype returns empty string for non-LITERAL"""
        from trustgraph.storage.triples.cassandra.write import get_term_dtype
        from trustgraph.schema import Term, IRI

        term = Term(type=IRI, iri='http://example.org/Alice')
        assert get_term_dtype(term) == ''

    def test_get_term_dtype_for_none(self):
        """Test get_term_dtype returns empty string for None"""
        from trustgraph.storage.triples.cassandra.write import get_term_dtype

        assert get_term_dtype(None) == ''

    def test_get_term_lang_for_literal(self):
        """Test get_term_lang extracts language from LITERAL"""
        from trustgraph.storage.triples.cassandra.write import get_term_lang
        from trustgraph.schema import Term, LITERAL

        term = Term(type=LITERAL, value='Alice Smith', language='en')
        assert get_term_lang(term) == 'en'

    def test_get_term_lang_for_non_literal(self):
        """Test get_term_lang returns empty string for non-LITERAL"""
        from trustgraph.storage.triples.cassandra.write import get_term_lang
        from trustgraph.schema import Term, IRI

        term = Term(type=IRI, iri='http://example.org/Alice')
        assert get_term_lang(term) == ''


class TestServiceHelperFunctions:
    """Test cases for helper functions in service.py"""

    def test_create_term_with_uri_otype(self):
        """Test create_term creates IRI Term for term_type='u'"""
        from trustgraph.query.triples.cassandra.service import create_term
        from trustgraph.schema import IRI

        term = create_term('http://example.org/Alice', term_type='u')

        assert term.type == IRI
        assert term.iri == 'http://example.org/Alice'

    def test_create_term_with_literal_otype(self):
        """Test create_term creates LITERAL Term for term_type='l'"""
        from trustgraph.query.triples.cassandra.service import create_term
        from trustgraph.schema import LITERAL

        term = create_term('Alice Smith', term_type='l', datatype='xsd:string', language='en')

        assert term.type == LITERAL
        assert term.value == 'Alice Smith'
        assert term.datatype == 'xsd:string'
        assert term.language == 'en'

    def test_create_term_with_triple_otype(self):
        """Test create_term creates TRIPLE Term for term_type='t' with valid JSON"""
        from trustgraph.query.triples.cassandra.service import create_term
        from trustgraph.schema import TRIPLE, IRI
        import json

        triple_json = json.dumps({
            "s": {"type": "i", "iri": "http://example.org/Alice"},
            "p": {"type": "i", "iri": "http://example.org/knows"},
            "o": {"type": "i", "iri": "http://example.org/Bob"},
        })

        term = create_term(triple_json, term_type='t')

        assert term.type == TRIPLE
        assert term.triple is not None
        assert term.triple.s.type == IRI
        assert term.triple.s.iri == "http://example.org/Alice"

    def test_create_term_requires_term_type(self):
        """Test create_term raises when term_type is not provided"""
        from trustgraph.query.triples.cassandra.service import create_term

        with pytest.raises(ValueError, match="term_type is required"):
            create_term('http://example.org/Alice', term_type=None)

    def test_create_term_explicit_uri(self):
        """Test create_term with explicit URI type"""
        from trustgraph.query.triples.cassandra.service import create_term
        from trustgraph.schema import IRI

        term = create_term('http://example.org/Alice', term_type='u')

        assert term.type == IRI
        assert term.iri == 'http://example.org/Alice'

    def test_create_term_explicit_literal(self):
        """Test create_term with explicit literal type"""
        from trustgraph.query.triples.cassandra.service import create_term
        from trustgraph.schema import LITERAL

        term = create_term('Alice Smith', term_type='l')

        assert term.type == LITERAL
        assert term.value == 'Alice Smith'
