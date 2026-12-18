"""
delete_collection must only drop the vector collections of the named
workspace/collection, not those of another collection whose name merely
starts with it (collection "my" vs "my_collection").
"""

import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from trustgraph.storage.doc_embeddings.qdrant.write import Processor as DocQdrant
from trustgraph.storage.graph_embeddings.qdrant.write import Processor as GraphQdrant
from trustgraph.storage.row_embeddings.qdrant.write import Processor as RowQdrant
from trustgraph.direct.milvus_doc_embeddings import (
    DocVectors,
    make_safe_collection_name,
)
from trustgraph.direct.milvus_graph_embeddings import EntityVectors


@pytest.mark.asyncio
@pytest.mark.parametrize("cls,mod,letter", [
    (DocQdrant, "trustgraph.storage.doc_embeddings.qdrant.write", "d"),
    (GraphQdrant, "trustgraph.storage.graph_embeddings.qdrant.write", "t"),
    (RowQdrant, "trustgraph.storage.row_embeddings.qdrant.write", "rows"),
])
async def test_qdrant_delete_collection_keeps_longer_names(cls, mod, letter):
    with patch(f"{mod}.QdrantClient") as qc:
        client = qc.return_value
        proc = cls(taskgroup=AsyncMock(), id="test")
    names = [
        f"{letter}_ws_my_384", f"{letter}_ws_my_768",
        f"{letter}_ws_my_collection_384",
    ]
    client.get_collections.return_value = SimpleNamespace(
        collections=[SimpleNamespace(name=n) for n in names]
    )

    await proc.delete_collection("ws", "my")

    dropped = sorted(c.args[0] for c in client.delete_collection.call_args_list)
    assert dropped == [f"{letter}_ws_my_384", f"{letter}_ws_my_768"]


@pytest.mark.asyncio
async def test_qdrant_row_delete_collection_schema_keeps_longer_names():
    with patch("trustgraph.storage.row_embeddings.qdrant.write.QdrantClient") as qc:
        client = qc.return_value
        proc = RowQdrant(taskgroup=AsyncMock(), id="test")
    names = [
        "rows_ws_my_384", "rows_ws_my_768",
        "rows_ws_my_collection_384",
    ]
    client.get_collections.return_value = SimpleNamespace(
        collections=[SimpleNamespace(name=n) for n in names]
    )

    await proc.delete_collection_schema("ws", "my", "orders")

    touched = sorted(
        c.kwargs["collection_name"] for c in client.delete.call_args_list
    )
    assert touched == ["rows_ws_my_384", "rows_ws_my_768"]


@pytest.mark.parametrize("cls,mod,prefix", [
    (DocVectors, "trustgraph.direct.milvus_doc_embeddings", "doc"),
    (EntityVectors, "trustgraph.direct.milvus_graph_embeddings", "entity"),
])
def test_milvus_delete_and_exists_ignore_longer_names(cls, mod, prefix):
    with patch(f"{mod}.MilvusClient") as mc:
        client = mc.return_value
        vecs = cls(uri="http://test:19530", prefix=prefix)

    my_coll = f"{make_safe_collection_name('ws', 'my', prefix)}_384"
    longer_coll = f"{make_safe_collection_name('ws', 'my_collection', prefix)}_384"

    client.list_collections.return_value = [my_coll, longer_coll]
    vecs.delete_collection("ws", "my")
    dropped = [c.args[0] for c in client.drop_collection.call_args_list]
    assert dropped == [my_coll]

    client.list_collections.return_value = [longer_coll]
    assert vecs.collection_exists("ws", "my") is False
    assert vecs.collection_exists("ws", "my_collection") is True
