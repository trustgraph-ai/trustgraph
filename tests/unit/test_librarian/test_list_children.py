"""
Tests for workspace scoping of LibraryTableStore.list_children and its
callers in Librarian (list_children and remove_document).
"""

import datetime
import re
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from trustgraph.librarian.librarian import Librarian
from trustgraph.tables.library import LibraryTableStore


def _make_librarian():
    """Create a Librarian with mocked blob_store and table_store."""
    lib = Librarian.__new__(Librarian)
    lib.blob_store = MagicMock()
    lib.blob_store.remove = AsyncMock()
    lib.table_store = AsyncMock()
    return lib


class TestLibraryTableStoreListChildren:

    def test_list_children_stmt_scopes_by_workspace(self):
        store = LibraryTableStore.__new__(LibraryTableStore)
        prepared_queries = []

        def fake_prepare(query):
            prepared_queries.append(query)
            return query

        store.cassandra = MagicMock()
        store.cassandra.prepare.side_effect = fake_prepare

        store.prepare_statements()

        normalized = re.sub(r"\s+", " ", store.list_children_stmt).strip()
        assert "FROM document WHERE workspace = ? AND parent_id = ?" in normalized

    @pytest.mark.asyncio
    async def test_list_children_passes_workspace_and_parent_id(self):
        store = LibraryTableStore.__new__(LibraryTableStore)
        store.cassandra = MagicMock()
        store.list_children_stmt = MagicMock()

        sample_row = (
            "child-1",
            "ws_a",
            datetime.datetime(2025, 1, 2, 3, 4, 5),
            "text/plain",
            "Child Title",
            "Child comments",
            [],
            ["tag1"],
            "obj-child-1",
            "doc-1",
            "child",
        )

        with patch(
            "trustgraph.tables.library.async_execute",
            new=AsyncMock(return_value=[sample_row]),
        ) as mock_exec:
            result = await store.list_children("ws_a", "doc-1")

        mock_exec.assert_awaited_once_with(
            store.cassandra,
            store.list_children_stmt,
            ("ws_a", "doc-1"),
        )
        assert len(result) == 1
        assert result[0].id == "child-1"
        assert result[0].parent_id == "doc-1"
        assert result[0].document_type == "child"


class TestLibrarianListChildrenWorkspaceForwarding:

    @pytest.mark.asyncio
    async def test_librarian_list_children_forwards_workspace(self):
        lib = _make_librarian()
        child = MagicMock()
        child.id = "child-1"
        lib.table_store.list_children.return_value = [child]

        req = MagicMock()
        req.document_id = "doc-1"

        resp = await lib.list_children(req, "ws_a")

        lib.table_store.list_children.assert_awaited_once_with("ws_a", "doc-1")
        assert resp.error is None
        assert resp.document_metadatas == [child]

    @pytest.mark.asyncio
    async def test_librarian_remove_document_forwards_workspace_to_list_children(self):
        lib = _make_librarian()
        child = MagicMock()
        child.id = "child-1"
        lib.table_store.document_exists.return_value = True
        lib.table_store.list_children.return_value = [child]
        lib.table_store.get_document_object_id.side_effect = [
            "obj-child-1",
            "obj-parent-1",
        ]

        req = MagicMock()
        req.document_id = "doc-1"

        resp = await lib.remove_document(req, "ws_a")

        lib.table_store.list_children.assert_awaited_once_with("ws_a", "doc-1")
        lib.blob_store.remove.assert_any_await("obj-child-1")
        lib.blob_store.remove.assert_any_await("obj-parent-1")
        lib.table_store.remove_document.assert_any_await("ws_a", "child-1")
        lib.table_store.remove_document.assert_any_await("ws_a", "doc-1")
        assert resp.error is None
