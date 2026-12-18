"""
Tests for Cassandra triples query service
"""

import asyncio

import pytest
from unittest.mock import MagicMock, patch, AsyncMock

from trustgraph.query.triples.cassandra.service import (
    Processor,
    create_term,
    deserialize_term,
    serialize_triple,
)
from trustgraph.schema import Term, Triple, IRI, LITERAL, TRIPLE, BLANK


class TestCassandraQueryProcessor:
    """Test cases for Cassandra query processor"""

    @pytest.fixture
    def processor(self):
        """Create a processor instance for testing"""
        return Processor(
            taskgroup=MagicMock(),
            id='test-cassandra-query',
            cassandra_host='localhost'
        )

    def test_create_term_with_uri_type(self, processor):
        """Test create_term with explicit URI type"""
        result = create_term("http://example.com/resource", term_type='u')

        assert isinstance(result, Term)
        assert result.iri == "http://example.com/resource"
        assert result.type == IRI

    def test_create_term_with_urn_uri_type(self, processor):
        """Test create_term with URN as URI type"""
        result = create_term("urn:graph:cat", term_type='u')

        assert isinstance(result, Term)
        assert result.iri == "urn:graph:cat"
        assert result.type == IRI

    def test_create_term_with_literal_type(self, processor):
        """Test create_term with explicit literal type"""
        result = create_term("just a literal string", term_type='l')

        assert isinstance(result, Term)
        assert result.value == "just a literal string"
        assert result.type == LITERAL

    def test_create_term_with_literal_datatype(self, processor):
        """Test create_term with literal datatype"""
        result = create_term("42", term_type='l',
                             datatype="http://www.w3.org/2001/XMLSchema#integer")

        assert isinstance(result, Term)
        assert result.value == "42"
        assert result.type == LITERAL
        assert result.datatype == "http://www.w3.org/2001/XMLSchema#integer"

    def test_create_term_with_literal_language(self, processor):
        """Test create_term with literal language tag"""
        result = create_term("chat", term_type='l', language="fr")

        assert isinstance(result, Term)
        assert result.value == "chat"
        assert result.type == LITERAL
        assert result.language == "fr"

    def test_create_term_requires_term_type(self, processor):
        """Test create_term raises when term_type is missing"""
        with pytest.raises(ValueError, match="term_type is required"):
            create_term("http://example.com/resource", term_type=None)

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_spo_query(self, mock_kg_class):
        """Test querying triples with subject, predicate, and object specified"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        # Setup mock TrustGraph via factory function
        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance
        # SPO query returns a list of results (with mock graph attribute)
        mock_result = MagicMock()
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_result.o = 'test_object'
        mock_tg_instance.get_spo = AsyncMock(return_value=[mock_result])

        processor = Processor(
            taskgroup=MagicMock(),
            id='test-cassandra-query',
            cassandra_host='localhost'
        )

        # Create query request with all SPO values
        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=Term(type=LITERAL, value='test_predicate'),
            o=Term(type=LITERAL, value='test_object'),
            limit=100
        )

        result = await processor.query_triples('test_user', query)

        # Verify EntityCentricKnowledgeGraph was created with correct parameters
        mock_kg_class.assert_called_once_with(
            hosts=['localhost'],
            keyspace='test_user'
        )

        # Verify get_spo was called with correct parameters
        mock_tg_instance.get_spo.assert_called_once_with(
            'test_collection', 'test_subject', 'test_predicate', 'test_object', g=None, version=None, limit=100
        )

        # Verify result contains the queried triple
        assert len(result) == 1
        assert result[0].s.iri == 'test_subject'
        assert result[0].p.iri == 'test_predicate'
        assert result[0].o.value == 'test_object'

    def test_processor_initialization_with_defaults(self):
        """Test processor initialization with default parameters"""
        taskgroup_mock = MagicMock()
        
        processor = Processor(taskgroup=taskgroup_mock)
        
        assert processor.cassandra_host == ['cassandra']  # Updated default
        assert processor.cassandra_username is None
        assert processor.cassandra_password is None
        assert processor._connections == {}
        assert isinstance(processor._conn_lock, asyncio.Lock)

    def test_processor_initialization_with_custom_params(self):
        """Test processor initialization with custom parameters"""
        taskgroup_mock = MagicMock()

        processor = Processor(
            taskgroup=taskgroup_mock,
            cassandra_host='cassandra.example.com',
            cassandra_username='queryuser',
            cassandra_password='querypass'
        )

        assert processor.cassandra_host == ['cassandra.example.com']
        assert processor.cassandra_username == 'queryuser'
        assert processor.cassandra_password == 'querypass'
        assert processor._connections == {}
        assert isinstance(processor._conn_lock, asyncio.Lock)

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_sp_pattern(self, mock_kg_class):
        """Test SP query pattern (subject and predicate, no object)"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        # Setup mock TrustGraph via factory function
        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.o = 'result_object'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_sp = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=Term(type=LITERAL, value='test_predicate'),
            o=None,
            limit=50
        )

        result = await processor.query_triples('test_user', query)

        mock_tg_instance.get_sp.assert_called_once_with('test_collection', 'test_subject', 'test_predicate', g=None, version=None, limit=50)
        assert len(result) == 1
        assert result[0].s.iri == 'test_subject'
        assert result[0].p.iri == 'test_predicate'
        assert result[0].o.value == 'result_object'

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_s_pattern(self, mock_kg_class):
        """Test S query pattern (subject only)"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.p = 'result_predicate'
        mock_result.o = 'result_object'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_s = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=None,
            o=None,
            limit=25
        )

        result = await processor.query_triples('test_user', query)

        mock_tg_instance.get_s.assert_called_once_with('test_collection', 'test_subject', g=None, version=None, limit=25)
        assert len(result) == 1
        assert result[0].s.iri == 'test_subject'
        assert result[0].p.iri == 'result_predicate'
        assert result[0].o.value == 'result_object'

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_p_pattern(self, mock_kg_class):
        """Test P query pattern (predicate only)"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.s = 'result_subject'
        mock_result.o = 'result_object'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_p = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=None,
            p=Term(type=LITERAL, value='test_predicate'),
            o=None,
            limit=10
        )

        result = await processor.query_triples('test_user', query)

        mock_tg_instance.get_p.assert_called_once_with('test_collection', 'test_predicate', g=None, version=None, limit=10)
        assert len(result) == 1
        assert result[0].s.iri == 'result_subject'
        assert result[0].p.iri == 'test_predicate'
        assert result[0].o.value == 'result_object'

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_o_pattern(self, mock_kg_class):
        """Test O query pattern (object only)"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.s = 'result_subject'
        mock_result.p = 'result_predicate'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_o = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=None,
            p=None,
            o=Term(type=LITERAL, value='test_object'),
            limit=75
        )

        result = await processor.query_triples('test_user', query)

        mock_tg_instance.get_o.assert_called_once_with('test_collection', 'test_object', g=None, version=None, limit=75)
        assert len(result) == 1
        assert result[0].s.iri == 'result_subject'
        assert result[0].p.iri == 'result_predicate'
        assert result[0].o.value == 'test_object'

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_get_all_pattern(self, mock_kg_class):
        """Test query pattern with no constraints (get all)"""
        from trustgraph.schema import TriplesQueryRequest

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.s = 'all_subject'
        mock_result.p = 'all_predicate'
        mock_result.o = 'all_object'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_all = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=None,
            p=None,
            o=None,
            limit=1000
        )

        result = await processor.query_triples('test_user', query)

        mock_tg_instance.get_all.assert_called_once_with(
            'test_collection', g=None, version=None, limit=1000,
        )
        assert len(result) == 1
        assert result[0].s.iri == 'all_subject'
        assert result[0].p.iri == 'all_predicate'
        assert result[0].o.value == 'all_object'

    def test_add_args_method(self):
        """Test that add_args properly configures argument parser"""
        from argparse import ArgumentParser
        
        parser = ArgumentParser()
        
        # Mock the parent class add_args method
        with patch('trustgraph.query.triples.cassandra.service.TriplesQueryService.add_args') as mock_parent_add_args:
            Processor.add_args(parser)
            
            # Verify parent add_args was called
            mock_parent_add_args.assert_called_once_with(parser)
        
        # Verify our specific arguments were added
        args = parser.parse_args([])
        
        assert hasattr(args, 'cassandra_host')
        assert args.cassandra_host == 'cassandra'  # Updated to new parameter name and default
        assert hasattr(args, 'cassandra_username')
        assert args.cassandra_username is None
        assert hasattr(args, 'cassandra_password')
        assert args.cassandra_password is None

    def test_add_args_with_custom_values(self):
        """Test add_args with custom command line values"""
        from argparse import ArgumentParser
        
        parser = ArgumentParser()
        
        with patch('trustgraph.query.triples.cassandra.service.TriplesQueryService.add_args'):
            Processor.add_args(parser)
        
        # Test parsing with custom values (new cassandra_* arguments)
        args = parser.parse_args([
            '--cassandra-host', 'query.cassandra.com',
            '--cassandra-username', 'queryuser',
            '--cassandra-password', 'querypass'
        ])
        
        assert args.cassandra_host == 'query.cassandra.com'
        assert args.cassandra_username == 'queryuser'
        assert args.cassandra_password == 'querypass'

    def test_add_args_short_form(self):
        """Test add_args with short form arguments"""
        from argparse import ArgumentParser
        
        parser = ArgumentParser()
        
        with patch('trustgraph.query.triples.cassandra.service.TriplesQueryService.add_args'):
            Processor.add_args(parser)
        
        # Test parsing with cassandra arguments (no short form)
        args = parser.parse_args(['--cassandra-host', 'short.query.com'])
        
        assert args.cassandra_host == 'short.query.com'

    @patch('trustgraph.query.triples.cassandra.service.Processor.launch')
    def test_run_function(self, mock_launch):
        """Test the run function calls Processor.launch with correct parameters"""
        from trustgraph.query.triples.cassandra.service import run, default_ident
        
        run()
        
        mock_launch.assert_called_once_with(default_ident, '\nTriples query service.  Input is a (s, p, o, g) quad pattern, some values may be\nnull.  Output is a list of quads.\n')

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_with_authentication(self, mock_kg_class):
        """Test querying with username and password authentication"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance
        # SPO query returns a list of results
        mock_result = MagicMock()
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_result.o = 'test_object'
        mock_tg_instance.get_spo = AsyncMock(return_value=[mock_result])

        processor = Processor(
            taskgroup=MagicMock(),
            cassandra_username='authuser',
            cassandra_password='authpass'
        )

        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=Term(type=LITERAL, value='test_predicate'),
            o=Term(type=LITERAL, value='test_object'),
            limit=100
        )

        await processor.query_triples('test_user', query)

        # Verify EntityCentricKnowledgeGraph was created with authentication
        mock_kg_class.assert_called_once_with(
            hosts=['cassandra'],  # Updated default
            keyspace='test_user',
            username='authuser',
            password='authpass'
        )

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_table_reuse(self, mock_kg_class):
        """Test that TrustGraph is reused for same table"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance
        # SPO query returns a list of results
        mock_result = MagicMock()
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_result.o = 'test_object'
        mock_tg_instance.get_spo = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=Term(type=LITERAL, value='test_predicate'),
            o=Term(type=LITERAL, value='test_object'),
            limit=100
        )

        # First query should create TrustGraph
        await processor.query_triples('test_user', query)
        assert mock_kg_class.call_count == 1

        # Second query with same table should reuse TrustGraph
        await processor.query_triples('test_user', query)
        assert mock_kg_class.call_count == 1  # Should not increase

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_table_switching(self, mock_kg_class):
        """Test table switching creates new TrustGraph"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance1 = MagicMock()
        mock_tg_instance2 = MagicMock()
        mock_kg_class.side_effect = [mock_tg_instance1, mock_tg_instance2]

        # Setup mock results for both instances
        mock_result = MagicMock()
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_result.p = 'p'
        mock_result.o = 'o'
        mock_tg_instance1.get_s = AsyncMock(return_value=[mock_result])
        mock_tg_instance2.get_s = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        # First query
        query1 = TriplesQueryRequest(
            collection='collection1',
            s=Term(type=LITERAL, value='test_subject'),
            p=None,
            o=None,
            limit=100
        )

        await processor.query_triples('user1', query1)

        # Second query with different table
        query2 = TriplesQueryRequest(
            collection='collection2',
            s=Term(type=LITERAL, value='test_subject'),
            p=None,
            o=None,
            limit=100
        )

        await processor.query_triples('user2', query2)

        # Verify TrustGraph was created twice for different workspaces
        assert mock_kg_class.call_count == 2
        mock_kg_class.assert_any_call(hosts=['cassandra'], keyspace='user1')
        mock_kg_class.assert_any_call(hosts=['cassandra'], keyspace='user2')

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_exception_handling(self, mock_kg_class):
        """Test exception handling during query execution"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance
        mock_tg_instance.get_spo = AsyncMock(side_effect=Exception("Query failed"))

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=Term(type=LITERAL, value='test_predicate'),
            o=Term(type=LITERAL, value='test_object'),
            limit=100
        )

        with pytest.raises(Exception, match="Query failed"):
            await processor.query_triples('test_user', query)

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_query_triples_multiple_results(self, mock_kg_class):
        """Test query returning multiple results"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        # Mock multiple results
        mock_result1 = MagicMock()
        mock_result1.o = 'object1'
        mock_result1.g = ''
        mock_result1.otype = 'l'
        mock_result1.dtype = ''
        mock_result1.lang = ''
        mock_result2 = MagicMock()
        mock_result2.o = 'object2'
        mock_result2.g = ''
        mock_result2.otype = 'l'
        mock_result2.dtype = ''
        mock_result2.lang = ''
        mock_tg_instance.get_sp = AsyncMock(return_value=[mock_result1, mock_result2])

        processor = Processor(taskgroup=MagicMock())

        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=Term(type=LITERAL, value='test_predicate'),
            o=None,
            limit=100
        )

        result = await processor.query_triples('test_user', query)

        assert len(result) == 2
        assert result[0].o.value == 'object1'
        assert result[1].o.value == 'object2'


class TestCassandraQueryPerformanceOptimizations:
    """Test cases for multi-table performance optimizations in query service"""

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_get_po_query_optimization(self, mock_kg_class):
        """Test that get_po queries use optimized table (no ALLOW FILTERING)"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.s = 'result_subject'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_po = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        # PO query pattern (predicate + object, find subjects)
        query = TriplesQueryRequest(
            collection='test_collection',
            s=None,
            p=Term(type=LITERAL, value='test_predicate'),
            o=Term(type=LITERAL, value='test_object'),
            limit=50
        )

        result = await processor.query_triples('test_user', query)

        # Verify get_po was called (should use optimized po_table)
        mock_tg_instance.get_po.assert_called_once_with(
            'test_collection', 'test_predicate', 'test_object', g=None, version=None, limit=50
        )

        assert len(result) == 1
        assert result[0].s.iri == 'result_subject'
        assert result[0].p.iri == 'test_predicate'
        assert result[0].o.value == 'test_object'

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_get_os_query_optimization(self, mock_kg_class):
        """Test that get_os queries use optimized table (no ALLOW FILTERING)"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        mock_result = MagicMock()
        mock_result.p = 'result_predicate'
        mock_result.g = ''
        mock_result.otype = 'l'
        mock_result.dtype = ''
        mock_result.lang = ''
        mock_tg_instance.get_os = AsyncMock(return_value=[mock_result])

        processor = Processor(taskgroup=MagicMock())

        # OS query pattern (object + subject, find predicates)
        query = TriplesQueryRequest(
            collection='test_collection',
            s=Term(type=LITERAL, value='test_subject'),
            p=None,
            o=Term(type=LITERAL, value='test_object'),
            limit=25
        )

        result = await processor.query_triples('test_user', query)

        # Verify get_os was called (should use optimized subject_table with clustering)
        mock_tg_instance.get_os.assert_called_once_with(
            'test_collection', 'test_object', 'test_subject', g=None, version=None, limit=25
        )

        assert len(result) == 1
        assert result[0].s.iri == 'test_subject'
        assert result[0].p.iri == 'result_predicate'
        assert result[0].o.value == 'test_object'

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_all_query_patterns_use_correct_tables(self, mock_kg_class):
        """Test that all query patterns route to their optimal tables"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        # Mock empty results for all queries
        mock_tg_instance.get_all = AsyncMock(return_value=[])
        mock_tg_instance.get_s = AsyncMock(return_value=[])
        mock_tg_instance.get_p = AsyncMock(return_value=[])
        mock_tg_instance.get_o = AsyncMock(return_value=[])
        mock_tg_instance.get_sp = AsyncMock(return_value=[])
        mock_tg_instance.get_po = AsyncMock(return_value=[])
        mock_tg_instance.get_os = AsyncMock(return_value=[])
        mock_tg_instance.get_spo = AsyncMock(return_value=[])

        processor = Processor(taskgroup=MagicMock())

        # Test each query pattern
        test_patterns = [
            # (s, p, o, expected_method)
            (None, None, None, 'get_all'),  # All triples
            ('s1', None, None, 'get_s'),    # Subject only
            (None, 'p1', None, 'get_p'),    # Predicate only
            (None, None, 'o1', 'get_o'),    # Object only
            ('s1', 'p1', None, 'get_sp'),   # Subject + Predicate
            (None, 'p1', 'o1', 'get_po'),   # Predicate + Object (CRITICAL OPTIMIZATION)
            ('s1', None, 'o1', 'get_os'),   # Object + Subject
            ('s1', 'p1', 'o1', 'get_spo'),  # All three
        ]

        for s, p, o, expected_method in test_patterns:
            # Reset mock call counts
            mock_tg_instance.reset_mock()

            query = TriplesQueryRequest(
                collection='test_collection',
                s=Term(type=LITERAL, value=s) if s else None,
                p=Term(type=LITERAL, value=p) if p else None,
                o=Term(type=LITERAL, value=o) if o else None,
                limit=10
            )

            await processor.query_triples('test_user', query)

            # Verify the correct method was called
            method = getattr(mock_tg_instance, expected_method)
            assert method.called, f"Expected {expected_method} to be called for pattern s={s}, p={p}, o={o}"

    def test_legacy_vs_optimized_mode_configuration(self):
        """Test that environment variable controls query optimization mode"""
        taskgroup_mock = MagicMock()

        # Test optimized mode (default)
        with patch.dict('os.environ', {}, clear=True):
            processor = Processor(taskgroup=taskgroup_mock)
            # Mode is determined in EntityCentricKnowledgeGraph initialization

        # Test legacy mode
        with patch.dict('os.environ', {'CASSANDRA_USE_LEGACY': 'true'}):
            processor = Processor(taskgroup=taskgroup_mock)
            # Mode is determined in EntityCentricKnowledgeGraph initialization

        # Test explicit optimized mode
        with patch.dict('os.environ', {'CASSANDRA_USE_LEGACY': 'false'}):
            processor = Processor(taskgroup=taskgroup_mock)
            # Mode is determined in EntityCentricKnowledgeGraph initialization

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_performance_critical_po_query_no_filtering(self, mock_kg_class):
        """Test the performance-critical PO query that eliminates ALLOW FILTERING"""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI, LITERAL

        mock_tg_instance = MagicMock()
        mock_kg_class.return_value = mock_tg_instance

        # Mock multiple subjects for the same predicate-object pair
        mock_results = []
        for i in range(5):
            mock_result = MagicMock()
            mock_result.s = f'subject_{i}'
            mock_result.g = ''
            mock_result.otype = 'u'
            mock_result.dtype = ''
            mock_result.lang = ''
            mock_results.append(mock_result)

        mock_tg_instance.get_po = AsyncMock(return_value=mock_results)

        processor = Processor(taskgroup=MagicMock())

        # This is the query pattern that was slow with ALLOW FILTERING
        query = TriplesQueryRequest(
            collection='massive_collection',
            s=None,
            p=Term(type=IRI, iri='http://www.w3.org/1999/02/22-rdf-syntax-ns#type'),
            o=Term(type=IRI, iri='http://example.com/Person'),
            limit=1000
        )

        result = await processor.query_triples('large_dataset_user', query)

        # Verify optimized get_po was used (no ALLOW FILTERING needed!)
        mock_tg_instance.get_po.assert_called_once_with(
            'massive_collection',
            'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',
            'http://example.com/Person',
            g=None,
            version=None,
            limit=1000
        )

        # Verify all results were returned
        assert len(result) == 5
        for i, triple in enumerate(result):
            assert triple.s.iri == f'subject_{i}'  # Mock returns literal values
            assert triple.p.iri == 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'
            assert triple.p.type == IRI
            assert triple.o.iri == 'http://example.com/Person'  # URIs use .iri
            assert triple.o.type == IRI


class TestCassandraHandleDelete:
    """Test cases for handle_delete graph scoping in Cassandra query processor"""

    @staticmethod
    def _make_row(p, o, g):
        row = MagicMock()
        row.p = p
        row.o = o
        row.g = g
        row.otype = 'l'
        row.dtype = ''
        row.lang = ''
        return row

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_pattern_delete_scopes_to_named_graph_when_g_is_none(self, mock_kg_class):
        """Pattern deletion with g=None must scope query_triples to request.named_graph."""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI

        all_rows = [
            self._make_row('http://example.com/p', 'default_val', ''),
            self._make_row('http://example.com/p', 'source_val', 'urn:graph:source'),
            self._make_row('http://example.com/p', 'other_val', 'urn:graph:other'),
        ]

        async def get_s_side_effect(collection, s, g=None, version=None, limit=0):
            if g is None:
                return all_rows
            return [r for r in all_rows if r.g == g]

        mock_tg = MagicMock()
        mock_tg.get_s = AsyncMock(side_effect=get_s_side_effect)
        mock_tg.bootstrap_graph_version = AsyncMock(return_value=1)
        mock_tg.insert = AsyncMock()
        mock_kg_class.return_value = mock_tg

        processor = Processor(taskgroup=MagicMock(), cassandra_host='localhost')
        request = TriplesQueryRequest(
            collection='test_collection',
            operation='delete',
            s=Term(type=IRI, iri='http://example.com/entity'),
            g=None,
            named_graph='urn:graph:source',
            limit=100,
        )

        await processor.handle_delete('test_user', request)

        mock_tg.get_s.assert_called_once_with(
            'test_collection',
            'http://example.com/entity',
            g='urn:graph:source',
            version=None,
            limit=100,
        )
        mock_tg.insert.assert_called_once_with(
            'test_collection',
            'http://example.com/entity',
            'http://example.com/p',
            'source_val',
            'urn:graph:source',
            1,
            True,
            otype='l',
            dtype='',
            lang='',
        )
        assert request.g is None

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_pattern_delete_scopes_to_default_graph_when_named_graph_empty(self, mock_kg_class):
        """Pattern deletion with g=None and named_graph='' only deletes from the default graph."""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI

        all_rows = [
            self._make_row('http://example.com/p', 'default_val', ''),
            self._make_row('http://example.com/p', 'source_val', 'urn:graph:source'),
        ]

        async def get_s_side_effect(collection, s, g=None, version=None, limit=0):
            if g is None:
                return all_rows
            return [r for r in all_rows if r.g == g]

        mock_tg = MagicMock()
        mock_tg.get_s = AsyncMock(side_effect=get_s_side_effect)
        mock_tg.bootstrap_graph_version = AsyncMock(return_value=1)
        mock_tg.insert = AsyncMock()
        mock_kg_class.return_value = mock_tg

        processor = Processor(taskgroup=MagicMock(), cassandra_host='localhost')
        request = TriplesQueryRequest(
            collection='test_collection',
            operation='delete',
            s=Term(type=IRI, iri='http://example.com/entity'),
            g=None,
            named_graph='',
            limit=100,
        )

        await processor.handle_delete('test_user', request)

        mock_tg.get_s.assert_called_once_with(
            'test_collection',
            'http://example.com/entity',
            g='',
            version=None,
            limit=100,
        )
        mock_tg.insert.assert_called_once_with(
            'test_collection',
            'http://example.com/entity',
            'http://example.com/p',
            'default_val',
            '',
            1,
            True,
            otype='l',
            dtype='',
            lang='',
        )
        assert request.g is None

    @pytest.mark.asyncio
    @patch('trustgraph.query.triples.cassandra.service.EntityCentricKnowledgeGraph')
    async def test_pattern_delete_preserves_explicit_g(self, mock_kg_class):
        """Pattern deletion preserves request.g when explicitly specified."""
        from trustgraph.schema import TriplesQueryRequest, Term, IRI

        all_rows = [
            self._make_row('http://example.com/p', 'source_val', 'urn:graph:source'),
            self._make_row('http://example.com/p', 'explicit_val', 'urn:graph:explicit'),
        ]

        async def get_s_side_effect(collection, s, g=None, version=None, limit=0):
            if g is None:
                return all_rows
            return [r for r in all_rows if r.g == g]

        mock_tg = MagicMock()
        mock_tg.get_s = AsyncMock(side_effect=get_s_side_effect)
        mock_tg.bootstrap_graph_version = AsyncMock(return_value=2)
        mock_tg.insert = AsyncMock()
        mock_kg_class.return_value = mock_tg

        processor = Processor(taskgroup=MagicMock(), cassandra_host='localhost')
        request = TriplesQueryRequest(
            collection='test_collection',
            operation='delete',
            s=Term(type=IRI, iri='http://example.com/entity'),
            g='urn:graph:explicit',
            named_graph='urn:graph:source',
            limit=100,
        )

        await processor.handle_delete('test_user', request)

        mock_tg.get_s.assert_called_once_with(
            'test_collection',
            'http://example.com/entity',
            g='urn:graph:explicit',
            version=None,
            limit=100,
        )
        mock_tg.insert.assert_called_once_with(
            'test_collection',
            'http://example.com/entity',
            'http://example.com/p',
            'explicit_val',
            'urn:graph:explicit',
            2,
            True,
            otype='l',
            dtype='',
            lang='',
        )


class TestCassandraTripleDeserialization:
    """Round-trip tests for serialize_triple -> create_term / deserialize_term."""

    def test_round_trip_doubly_nested_rdf_star_triple(self):
        """Doubly-nested RDF-star triples must survive serialize_triple -> create_term."""
        inner = Triple(
            s=Term(type=IRI, iri="http://example.com/alice"),
            p=Term(type=IRI, iri="http://example.com/likes"),
            o=Term(type=LITERAL, value="coffee", language="en"),
        )
        outer = Triple(
            s=Term(type=TRIPLE, triple=inner),
            p=Term(type=IRI, iri="http://example.com/source"),
            o=Term(type=IRI, iri="http://example.com/doc1"),
        )

        serialized = serialize_triple(outer)
        result = create_term(serialized, term_type='t')

        assert result.type == TRIPLE
        assert result.triple is not None
        assert result.triple.p == Term(type=IRI, iri="http://example.com/source")
        assert result.triple.o == Term(type=IRI, iri="http://example.com/doc1")

        nested_term = result.triple.s
        assert nested_term.type == TRIPLE
        assert nested_term.triple is not None
        assert nested_term.triple.s == Term(type=IRI, iri="http://example.com/alice")
        assert nested_term.triple.p == Term(type=IRI, iri="http://example.com/likes")
        assert nested_term.triple.o == Term(type=LITERAL, value="coffee", language="en")

    def test_round_trip_quoted_triple_with_blank_node(self):
        """Blank nodes inside quoted triples must round-trip as BLANK terms."""
        quoted = Triple(
            s=Term(type=BLANK, id="b1"),
            p=Term(type=IRI, iri="http://example.com/knows"),
            o=Term(type=IRI, iri="http://example.com/bob"),
        )

        serialized = serialize_triple(quoted)
        result = create_term(serialized, term_type='t')

        assert result.type == TRIPLE
        assert result.triple is not None
        assert result.triple.s.type == BLANK
        assert result.triple.s.id == "b1"
        assert result.triple.p == Term(type=IRI, iri="http://example.com/knows")
        assert result.triple.o == Term(type=IRI, iri="http://example.com/bob")

    def test_deserialize_term_nested_triple_dict_format(self):
        """deserialize_term still handles pre-parsed dict payloads for nested triples."""
        term_dict = {
            "type": TRIPLE,
            "triple": {
                "s": {"type": BLANK, "id": "b2"},
                "p": {"type": IRI, "iri": "http://example.com/p"},
                "o": {"type": LITERAL, "value": "val"},
            },
        }

        result = deserialize_term(term_dict)

        assert result.type == TRIPLE
        assert result.triple.s == Term(type=BLANK, id="b2")
        assert result.triple.p == Term(type=IRI, iri="http://example.com/p")
        assert result.triple.o == Term(type=LITERAL, value="val")
