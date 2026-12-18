"""
Unit tests for Cassandra Rows GraphQL Query Processor (Unified Table Implementation)

Tests the business logic of the GraphQL query processor including:
- Schema configuration handling
- Query execution using unified rows table
- Name sanitization
- GraphQL query execution
- Message processing logic
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
import json

from trustgraph.query.rows.cassandra.service import Processor
from trustgraph.query.graphql import SortDirection
from trustgraph.schema import RowsQueryRequest, RowsQueryResponse, GraphQLError
from trustgraph.schema import RowSchema, Field


class TestRowsGraphQLQueryLogic:
    """Test business logic for unified table query implementation"""

    def test_sanitize_name_cassandra_compatibility(self):
        """Test name sanitization for Cassandra field names"""
        processor = MagicMock()
        processor.sanitize_name = Processor.sanitize_name.__get__(processor, Processor)

        # Test field name sanitization (uses r_ prefix like storage processor)
        assert processor.sanitize_name("simple_field") == "simple_field"
        assert processor.sanitize_name("Field-With-Dashes") == "field_with_dashes"
        assert processor.sanitize_name("field.with.dots") == "field_with_dots"
        assert processor.sanitize_name("123_field") == "r_123_field"
        assert processor.sanitize_name("field with spaces") == "field_with_spaces"
        assert processor.sanitize_name("special!@#chars") == "special___chars"
        assert processor.sanitize_name("UPPERCASE") == "uppercase"
        assert processor.sanitize_name("CamelCase") == "camelcase"

    def test_get_index_names(self):
        """Test extraction of index names from schema"""
        processor = MagicMock()
        processor.get_index_names = Processor.get_index_names.__get__(processor, Processor)

        schema = RowSchema(
            name="test_schema",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="name", type="string"),  # Not indexed
                Field(name="status", type="string", indexed=True)
            ]
        )

        index_names = processor.get_index_names(schema)

        assert "id" in index_names
        assert "category" in index_names
        assert "status" in index_names
        assert "name" not in index_names
        assert len(index_names) == 3

    def test_find_matching_index_exact_match(self):
        """Test finding matching index for exact match query"""
        processor = MagicMock()
        processor.get_index_names = Processor.get_index_names.__get__(processor, Processor)
        processor.find_matching_index = Processor.find_matching_index.__get__(processor, Processor)

        schema = RowSchema(
            name="test_schema",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="name", type="string")  # Not indexed
            ]
        )

        # Filter on indexed field should return match
        filters = {"category": "electronics"}
        result = processor.find_matching_index(schema, filters)
        assert result is not None
        assert result[0] == "category"
        assert result[1] == ["electronics"]

        # Filter on non-indexed field should return None
        filters = {"name": "test"}
        result = processor.find_matching_index(schema, filters)
        assert result is None

    @pytest.mark.asyncio
    async def test_schema_config_parsing(self):
        """Test parsing of schema configuration"""
        import asyncio
        processor = MagicMock()
        processor.schemas = {}
        processor.schema_builders = {}
        processor.graphql_schemas = {}
        processor.config_key = "schema"
        processor.query_cassandra = MagicMock()
        processor._setup_lock = asyncio.Lock()
        processor._apply_schema_config = Processor._apply_schema_config.__get__(processor, Processor)
        processor.on_schema_config = Processor.on_schema_config.__get__(processor, Processor)

        # Create test config
        schema_config = {
            "schema": {
                "customer": json.dumps({
                    "name": "customer",
                    "description": "Customer table",
                    "fields": [
                        {
                            "name": "id",
                            "type": "string",
                            "primary_key": True,
                            "required": True,
                            "description": "Customer ID"
                        },
                        {
                            "name": "email",
                            "type": "string",
                            "indexed": True,
                            "required": True
                        },
                        {
                            "name": "status",
                            "type": "string",
                            "enum": ["active", "inactive"]
                        }
                    ]
                })
            }
        }

        # Process config
        await processor.on_schema_config("default", schema_config, version=1)

        # Verify schema was loaded
        assert "customer" in processor.schemas["default"]
        schema = processor.schemas["default"]["customer"]
        assert schema.name == "customer"
        assert len(schema.fields) == 3

        # Verify fields
        id_field = next(f for f in schema.fields if f.name == "id")
        assert id_field.primary is True

        email_field = next(f for f in schema.fields if f.name == "email")
        assert email_field.indexed is True

        status_field = next(f for f in schema.fields if f.name == "status")
        assert status_field.enum_values == ["active", "inactive"]

        # Verify per-workspace schema builder was created and graphql schema built
        assert "default" in processor.schema_builders
        assert "default" in processor.graphql_schemas

    @pytest.mark.asyncio
    async def test_graphql_context_handling(self):
        """Test GraphQL execution context setup"""
        processor = MagicMock()
        graphql_schema = AsyncMock()
        processor.graphql_schemas = {"default": graphql_schema}
        processor.execute_graphql_query = Processor.execute_graphql_query.__get__(processor, Processor)

        # Mock schema execution
        mock_result = MagicMock()
        mock_result.data = {"customers": [{"id": "1", "name": "Test"}]}
        mock_result.errors = None
        graphql_schema.execute.return_value = mock_result

        result = await processor.execute_graphql_query(
            workspace="default",
            query='{ customers { id name } }',
            variables={},
            operation_name=None,
            collection="test_collection"
        )

        # Verify schema.execute was called with correct context
        graphql_schema.execute.assert_called_once()
        call_args = graphql_schema.execute.call_args

        # Verify context was passed
        context = call_args[1]['context_value']
        assert context["processor"] == processor
        assert context["workspace"] == "default"
        assert context["collection"] == "test_collection"

        # Verify result structure
        assert "data" in result
        assert result["data"] == {"customers": [{"id": "1", "name": "Test"}]}

    @pytest.mark.asyncio
    async def test_error_handling_graphql_errors(self):
        """Test GraphQL error handling and conversion"""
        processor = MagicMock()
        graphql_schema = AsyncMock()
        processor.graphql_schemas = {"default": graphql_schema}
        processor.execute_graphql_query = Processor.execute_graphql_query.__get__(processor, Processor)

        # Create a simple object to simulate GraphQL error
        class MockError:
            def __init__(self, message, path, extensions):
                self.message = message
                self.path = path
                self.extensions = extensions

            def __str__(self):
                return self.message

        mock_error = MockError(
            message="Field 'invalid_field' doesn't exist",
            path=["customers", "0", "invalid_field"],
            extensions={"code": "FIELD_NOT_FOUND"}
        )

        mock_result = MagicMock()
        mock_result.data = None
        mock_result.errors = [mock_error]
        graphql_schema.execute.return_value = mock_result

        result = await processor.execute_graphql_query(
            workspace="default",
            query='{ customers { invalid_field } }',
            variables={},
            operation_name=None,
            collection="test_collection"
        )

        # Verify error handling
        assert "errors" in result
        assert len(result["errors"]) == 1

        error = result["errors"][0]
        assert error["message"] == "Field 'invalid_field' doesn't exist"
        assert error["path"] == ["customers", "0", "invalid_field"]
        assert error["extensions"] == {"code": "FIELD_NOT_FOUND"}

    @pytest.mark.asyncio
    async def test_message_processing_success(self):
        """Test successful message processing flow"""
        processor = MagicMock()
        processor.execute_graphql_query = AsyncMock()
        processor.on_message = Processor.on_message.__get__(processor, Processor)

        # Mock successful query result
        processor.execute_graphql_query.return_value = {
            "data": {"customers": [{"id": "1", "name": "John"}]},
            "errors": [],
            "extensions": {}
        }

        # Create mock message
        mock_msg = MagicMock()
        mock_request = RowsQueryRequest(
            collection="test_collection",
            query='{ customers { id name } }',
            variables={},
            operation_name=None
        )
        mock_msg.value.return_value = mock_request
        mock_msg.properties.return_value = {"id": "test-123"}

        # Mock flow
        mock_flow = MagicMock()
        mock_flow.workspace = "default"
        mock_response_flow = AsyncMock()
        mock_flow.return_value = mock_response_flow

        # Process message
        await processor.on_message(mock_msg, None, mock_flow)

        # Verify query was executed
        processor.execute_graphql_query.assert_called_once_with(
            workspace="default",
            query='{ customers { id name } }',
            variables={},
            operation_name=None,
            collection="test_collection"
        )

        # Verify response was sent
        mock_response_flow.send.assert_called_once()
        response_call = mock_response_flow.send.call_args[0][0]

        # Verify response structure
        assert isinstance(response_call, RowsQueryResponse)
        assert response_call.error is None
        assert '"customers"' in response_call.data  # JSON encoded
        assert len(response_call.errors) == 0

    @pytest.mark.asyncio
    async def test_message_processing_error(self):
        """Test error handling during message processing"""
        processor = MagicMock()
        processor.execute_graphql_query = AsyncMock()
        processor.on_message = Processor.on_message.__get__(processor, Processor)

        # Mock query execution error
        processor.execute_graphql_query.side_effect = RuntimeError("No schema available")

        # Create mock message
        mock_msg = MagicMock()
        mock_request = RowsQueryRequest(
            collection="test_collection",
            query='{ invalid_query }',
            variables={},
            operation_name=None
        )
        mock_msg.value.return_value = mock_request
        mock_msg.properties.return_value = {"id": "test-456"}

        # Mock flow
        mock_flow = MagicMock()
        mock_response_flow = AsyncMock()
        mock_flow.return_value = mock_response_flow

        # Process message
        await processor.on_message(mock_msg, None, mock_flow)

        # Verify error response was sent
        mock_response_flow.send.assert_called_once()
        response_call = mock_response_flow.send.call_args[0][0]

        # Verify error response structure
        assert isinstance(response_call, RowsQueryResponse)
        assert response_call.error is not None
        assert response_call.error.type == "rows-query-error"
        assert "No schema available" in response_call.error.message
        assert response_call.data is None


class TestUnifiedTableQueries:
    """Test queries against the unified rows table"""

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_execute_paged', new_callable=AsyncMock)
    async def test_query_with_index_match(self, mock_async_execute_paged):
        """Test query execution with matching index"""
        processor = MagicMock()
        processor.session = MagicMock()
        processor.connect_cassandra = AsyncMock()
        processor.sanitize_name = Processor.sanitize_name.__get__(processor, Processor)
        processor.get_index_names = Processor.get_index_names.__get__(processor, Processor)
        processor.find_matching_index = Processor.find_matching_index.__get__(processor, Processor)
        processor.query_cassandra = Processor.query_cassandra.__get__(processor, Processor)

        # Mock async_execute_paged to return test data (list of pages)
        mock_row = MagicMock()
        mock_row.data = {"id": "123", "name": "Test Product", "category": "electronics"}
        mock_async_execute_paged.return_value = [[mock_row]]

        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="name", type="string")
            ]
        )

        # Query with filter on indexed field
        results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=10
        )

        # Verify Cassandra was connected and queried
        processor.connect_cassandra.assert_called_once()
        mock_async_execute_paged.assert_called_once()

        # Verify query structure - should query unified rows table
        call_args = mock_async_execute_paged.call_args
        query = call_args[0][1]
        params = call_args[0][2]

        assert "SELECT data, source FROM test_workspace.rows" in query
        assert "collection = %s" in query
        assert "schema_name = %s" in query
        assert "index_name = %s" in query
        assert "index_value = %s" in query

        assert params[0] == "test_collection"
        assert params[1] == "products"
        assert params[2] == "category"
        assert params[3] == ["electronics"]

        # Verify results
        assert len(results) == 1
        assert results[0]["id"] == "123"
        assert results[0]["category"] == "electronics"

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_scan', new_callable=AsyncMock)
    async def test_query_without_index_match(self, mock_async_scan):
        """Test query execution without matching index (scan mode)"""
        processor = MagicMock()
        processor.session = MagicMock()
        processor.connect_cassandra = AsyncMock()
        processor.sanitize_name = Processor.sanitize_name.__get__(processor, Processor)
        processor.get_index_names = Processor.get_index_names.__get__(processor, Processor)
        processor.find_matching_index = Processor.find_matching_index.__get__(processor, Processor)
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)
        processor.query_cassandra = Processor.query_cassandra.__get__(processor, Processor)

        # Mock async_scan to return filtered test data
        mock_row1 = MagicMock()
        mock_row1.data = {"id": "1", "name": "Product A", "price": "100"}
        mock_async_scan.return_value = [mock_row1]

        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="name", type="string"),  # Not indexed
                Field(name="price", type="string")  # Not indexed
            ]
        )

        # Query with filter on non-indexed field
        results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"name": "Product A"},
            limit=10
        )

        # Verify async_scan was called
        mock_async_scan.assert_called_once()

        # Verify query structure
        call_args = mock_async_scan.call_args
        query = call_args[0][1]

        assert "ALLOW FILTERING" in query

        # Should return filtered results
        assert len(results) == 1
        assert results[0]["name"] == "Product A"


class TestFilterMatching:
    """Test filter matching logic"""

    def test_matches_filters_exact_match(self):
        """Test exact match filter"""
        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(name="test", fields=[Field(name="status", type="string")])

        row = {"status": "active", "name": "test"}
        assert processor._matches_filters(row, {"status": "active"}, schema) is True
        assert processor._matches_filters(row, {"status": "inactive"}, schema) is False

    def test_matches_filters_comparison_operators(self):
        """Test comparison operators in filters"""
        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(name="test", fields=[Field(name="price", type="float")])

        row = {"price": "100.0"}

        # Greater than
        assert processor._matches_filters(row, {"price_gt": 50}, schema) is True
        assert processor._matches_filters(row, {"price_gt": 150}, schema) is False

        # Less than
        assert processor._matches_filters(row, {"price_lt": 150}, schema) is True
        assert processor._matches_filters(row, {"price_lt": 50}, schema) is False

        # Greater than or equal
        assert processor._matches_filters(row, {"price_gte": 100}, schema) is True
        assert processor._matches_filters(row, {"price_gte": 101}, schema) is False

        # Less than or equal
        assert processor._matches_filters(row, {"price_lte": 100}, schema) is True
        assert processor._matches_filters(row, {"price_lte": 99}, schema) is False

    def test_matches_filters_contains(self):
        """Test contains filter"""
        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(name="test", fields=[Field(name="description", type="string")])

        row = {"description": "A great product for everyone"}

        assert processor._matches_filters(row, {"description_contains": "great"}, schema) is True
        assert processor._matches_filters(row, {"description_contains": "terrible"}, schema) is False

    def test_matches_filters_in_list(self):
        """Test in-list filter"""
        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(name="test", fields=[Field(name="status", type="string")])

        row = {"status": "active"}

        assert processor._matches_filters(row, {"status_in": ["active", "pending"]}, schema) is True
        assert processor._matches_filters(row, {"status_in": ["inactive", "deleted"]}, schema) is False

    def test_matches_filters_not_in(self):
        """Test not_in filter with simple and multi-underscore field names"""
        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(
            name="test",
            fields=[
                Field(name="status", type="string"),
                Field(name="order_status", type="string"),
            ],
        )

        row = {"status": "active", "order_status": "shipped"}

        assert processor._matches_filters(row, {"status_not_in": ["inactive", "deleted"]}, schema) is True
        assert processor._matches_filters(row, {"status_not_in": ["active", "pending"]}, schema) is False

        assert processor._matches_filters(row, {"order_status_not_in": ["cancelled", "refunded"]}, schema) is True
        assert processor._matches_filters(row, {"order_status_not_in": ["shipped", "delivered"]}, schema) is False

    def test_matches_filters_not_in_from_parse_where_clause(self):
        """Test end-to-end not_in filter from parse_where_clause into _matches_filters"""
        from types import SimpleNamespace
        from trustgraph.query.graphql.filters import parse_where_clause
        from trustgraph.query.graphql.types import StringFilter

        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(
            name="orders",
            fields=[
                Field(name="status", type="string"),
                Field(name="order_status", type="string"),
            ],
        )

        where = SimpleNamespace(
            status=StringFilter(not_in=["inactive", "deleted"]),
            order_status=StringFilter(not_in=["cancelled"]),
        )
        filters = parse_where_clause(where)
        assert filters == {
            "status_not_in": ["inactive", "deleted"],
            "order_status_not_in": ["cancelled"],
        }

        assert processor._matches_filters(
            {"status": "active", "order_status": "shipped"}, filters, schema
        ) is True
        assert processor._matches_filters(
            {"status": "deleted", "order_status": "shipped"}, filters, schema
        ) is False
        assert processor._matches_filters(
            {"status": "active", "order_status": "cancelled"}, filters, schema
        ) is False

    def test_matches_filters_not_and_multi_underscore_operators(self):
        """Test not, startsWith, endsWith, and multi-underscore fields with operators"""
        processor = MagicMock()
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)

        schema = RowSchema(
            name="test",
            fields=[
                Field(name="status", type="string"),
                Field(name="item_price", type="float"),
                Field(name="item_name", type="string"),
            ],
        )

        row = {"status": "active", "item_price": "100.0", "item_name": "pro_widget_v2"}

        # not operator
        assert processor._matches_filters(row, {"status_not": "inactive"}, schema) is True
        assert processor._matches_filters(row, {"status_not": "active"}, schema) is False

        # startsWith / endsWith / contains on multi-underscore field
        assert processor._matches_filters(row, {"item_name_startsWith": "pro_"}, schema) is True
        assert processor._matches_filters(row, {"item_name_startsWith": "basic_"}, schema) is False
        assert processor._matches_filters(row, {"item_name_endsWith": "_v2"}, schema) is True
        assert processor._matches_filters(row, {"item_name_endsWith": "_v1"}, schema) is False
        assert processor._matches_filters(row, {"item_name_contains": "widget"}, schema) is True

        # eq / in / gt / gte on multi-underscore fields
        assert processor._matches_filters(row, {"item_name": "pro_widget_v2"}, schema) is True
        assert processor._matches_filters(row, {"item_name_in": ["pro_widget_v2", "other"]}, schema) is True
        assert processor._matches_filters(row, {"item_price_gt": 50}, schema) is True
        assert processor._matches_filters(row, {"item_price_gte": 100}, schema) is True

        # Bare operator-shaped key with empty prefix falls back to eq
        assert processor._matches_filters({"_not_in": "raw"}, {"_not_in": "raw"}, schema) is True
        assert processor._matches_filters({"_not_in": "raw"}, {"_not_in": "other"}, schema) is False


class TestIndexedFieldFiltering:
    """Test that only indexed or primary key fields can be directly filtered"""

    def test_indexed_field_filtering(self):
        """Test that only indexed or primary key fields can be filtered"""
        schema = RowSchema(
            name="test",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="indexed_field", type="string", indexed=True),
                Field(name="normal_field", type="string", indexed=False),
                Field(name="another_field", type="string")
            ]
        )

        filters = {
            "id": "test123",  # Primary key - should be included
            "indexed_field": "value",  # Indexed - should be included
            "normal_field": "ignored",  # Not indexed - should be ignored
            "another_field": "also_ignored"  # Not indexed - should be ignored
        }

        # Simulate the filtering logic from the processor
        valid_filters = []
        for field_name, value in filters.items():
            if value is not None:
                schema_field = next((f for f in schema.fields if f.name == field_name), None)
                if schema_field and (schema_field.indexed or schema_field.primary):
                    valid_filters.append((field_name, value))

        # Only id and indexed_field should be included
        assert len(valid_filters) == 2
        field_names = [f[0] for f in valid_filters]
        assert "id" in field_names
        assert "indexed_field" in field_names
        assert "normal_field" not in field_names
        assert "another_field" not in field_names


class TestOrderByAndLimit:
    """Regression tests for order_by sorting and limit application."""

    @staticmethod
    def _make_processor():
        processor = MagicMock()
        processor.session = MagicMock()
        processor.connect_cassandra = AsyncMock()
        processor.sanitize_name = Processor.sanitize_name.__get__(processor, Processor)
        processor.get_index_names = Processor.get_index_names.__get__(processor, Processor)
        processor.find_matching_index = Processor.find_matching_index.__get__(processor, Processor)
        processor._matches_filters = Processor._matches_filters.__get__(processor, Processor)
        processor.query_cassandra = Processor.query_cassandra.__get__(processor, Processor)
        return processor

    @staticmethod
    def _make_row(data):
        row = MagicMock()
        row.data = data
        return row

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_execute_paged', new_callable=AsyncMock)
    async def test_indexed_query_order_by_desc_applies_limit_after_sort(self, mock_paged):
        """Indexed path must sort all matching rows numerically before applying limit."""
        processor = self._make_processor()
        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="price", type="integer"),
            ],
        )

        # Page 1 has smaller values; page 2 has larger value and lexicographically
        # tricky "9" ("9" > "50" > "300" lexicographically, but 9 < 50 < 300 numerically)
        mock_paged.return_value = [
            [
                self._make_row({"id": "1", "category": "electronics", "price": "10"}),
                self._make_row({"id": "2", "category": "electronics", "price": "50"}),
            ],
            [
                self._make_row({"id": "3", "category": "electronics", "price": "9"}),
                self._make_row({"id": "4", "category": "electronics", "price": "300"}),
            ],
        ]

        results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=2,
            order_by="price",
            direction=SortDirection.DESC,
        )

        assert [r["price"] for r in results] == ["300", "50"]

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_scan', new_callable=AsyncMock)
    async def test_scan_query_order_by_desc_applies_limit_after_sort(self, mock_scan):
        """Scan path must pass limit=None when order_by is set and slice after sorting."""
        processor = self._make_processor()
        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="name", type="string"),
                Field(name="price", type="float"),
            ],
        )

        all_rows = [
            self._make_row({"id": "1", "name": "item a", "price": "10.5"}),
            self._make_row({"id": "2", "name": "item b", "price": "50.0"}),
            self._make_row({"id": "3", "name": "item c", "price": "9.9"}),
            self._make_row({"id": "4", "name": "item d", "price": "300.25"}),
        ]

        async def fake_scan(session, query, params, row_filter=None, limit=None):
            matched = [r for r in all_rows if row_filter is None or row_filter(r)]
            return matched[:limit] if limit else matched

        mock_scan.side_effect = fake_scan

        results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"name_contains": "item"},
            limit=2,
            order_by="price",
            direction=SortDirection.DESC,
        )

        assert mock_scan.call_args.kwargs["limit"] is None
        assert [r["price"] for r in results] == ["300.25", "50.0"]

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_execute_paged', new_callable=AsyncMock)
    async def test_order_by_asc_numeric_sort(self, mock_paged):
        """ASC sort must order numeric fields numerically (10, 50, 300), not lexicographically."""
        processor = self._make_processor()
        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="price", type="integer"),
            ],
        )

        mock_paged.return_value = [
            [
                self._make_row({"id": "1", "category": "electronics", "price": "300"}),
                self._make_row({"id": "2", "category": "electronics", "price": "50"}),
                self._make_row({"id": "3", "category": "electronics", "price": "10"}),
            ]
        ]

        results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=10,
            order_by="price",
            direction=SortDirection.ASC,
        )

        assert [r["price"] for r in results] == ["10", "50", "300"]

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_execute_paged', new_callable=AsyncMock)
    async def test_order_by_missing_and_invalid_values_sort_consistently(self, mock_paged):
        """Missing or unparseable sort values must not crash and always sort to the end."""
        processor = self._make_processor()
        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="price", type="integer"),
            ],
        )

        mock_paged.return_value = [
            [
                self._make_row({"id": "1", "category": "electronics", "price": "50"}),
                self._make_row({"id": "2", "category": "electronics"}),
                self._make_row({"id": "3", "category": "electronics", "price": "300"}),
                self._make_row({"id": "4", "category": "electronics", "price": "bad"}),
                self._make_row({"id": "5", "category": "electronics", "price": "10"}),
            ]
        ]

        desc_results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=10,
            order_by="price",
            direction=SortDirection.DESC,
        )
        assert [r.get("price") for r in desc_results] == ["300", "50", "10", None, "bad"]

        asc_results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=10,
            order_by="price",
            direction=SortDirection.ASC,
        )
        assert [r.get("price") for r in asc_results] == ["10", "50", "300", None, "bad"]

        top2_desc = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=2,
            order_by="price",
            direction=SortDirection.DESC,
        )
        assert [r.get("price") for r in top2_desc] == ["300", "50"]

    @pytest.mark.asyncio
    @patch('trustgraph.query.rows.cassandra.service.async_scan', new_callable=AsyncMock)
    @patch('trustgraph.query.rows.cassandra.service.async_execute_paged', new_callable=AsyncMock)
    async def test_without_order_by_enforces_limit_early_stop(self, mock_paged, mock_scan):
        """When order_by is None, both indexed and scan paths enforce limit early-stop."""
        processor = self._make_processor()
        schema = RowSchema(
            name="products",
            fields=[
                Field(name="id", type="string", primary=True),
                Field(name="category", type="string", indexed=True),
                Field(name="name", type="string"),
            ],
        )

        # Indexed path: 2 pages of 2 rows each, limit=2 should stop after 2 matches
        mock_paged.return_value = [
            [
                self._make_row({"id": "1", "category": "electronics", "name": "a"}),
                self._make_row({"id": "2", "category": "electronics", "name": "b"}),
            ],
            [
                self._make_row({"id": "3", "category": "electronics", "name": "c"}),
                self._make_row({"id": "4", "category": "electronics", "name": "d"}),
            ],
        ]

        match_calls = []
        orig_matches = processor._matches_filters

        def spy_matches(row_dict, filters, row_schema):
            match_calls.append(row_dict["id"])
            return orig_matches(row_dict, filters, row_schema)

        processor._matches_filters = spy_matches

        indexed_results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"category": "electronics"},
            limit=2,
            order_by=None,
        )

        assert [r["id"] for r in indexed_results] == ["1", "2"]
        assert match_calls == ["1", "2"]

        # Scan path: limit=2 should be forwarded to async_scan
        mock_scan.return_value = [
            self._make_row({"id": "1", "category": "electronics", "name": "a"}),
            self._make_row({"id": "2", "category": "electronics", "name": "b"}),
        ]

        scan_results = await processor.query_cassandra(
            workspace="test_workspace",
            collection="test_collection",
            schema_name="products",
            row_schema=schema,
            filters={"name": "a"},
            limit=2,
            order_by=None,
        )

        assert mock_scan.call_args.kwargs["limit"] == 2
        assert len(scan_results) == 2
