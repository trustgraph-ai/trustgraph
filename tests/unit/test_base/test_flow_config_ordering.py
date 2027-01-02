"""
Flows must not start until the rest of the processor's config is applied.

Starting a flow starts its consumers. A storage service drops (and so
acknowledges) messages for collections it doesn't know about, so a flow that
starts before the collection config has been applied loses whatever was waiting
on its queue.
"""

import json

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from trustgraph.base.collection_config_handler import CollectionConfigHandler
from trustgraph.base.flow_processor import FlowProcessor


FLOW_TYPE = "processor:test-store"

CONFIG = {
    FLOW_TYPE: {"default": json.dumps({"topics": {}})},
    "collection": {"docs": json.dumps({"name": "docs"})},
}


class Store(CollectionConfigHandler, FlowProcessor):
    """Registers its collection handler the way the storage services do."""

    def __init__(self, **params):
        super().__init__(**params)
        self.register_config_handler(
            self.on_collection_config, types=["collection"],
        )
        # For each flow started: was the collection known at that moment?
        self.known_at_flow_start = []

    async def create_collection(self, workspace, collection, metadata):
        pass

    async def delete_collection(self, workspace, collection):
        pass

    async def start_flow(self, workspace, flow, defn):
        self.flows[(workspace, flow)] = MagicMock()
        self.known_at_flow_start.append(
            self.collection_exists(workspace, "docs")
        )


@pytest.fixture
def store():
    with patch(
        "trustgraph.base.async_processor.get_async_pubsub",
        return_value=MagicMock(),
    ):
        store = Store(id="test-store", taskgroup=AsyncMock())

    store._create_config_client = AsyncMock(return_value=AsyncMock())

    async def fetch_all(client, config_type):
        return {"default": CONFIG[config_type]}, 1

    async def fetch_one(client, workspace, config_type):
        return CONFIG[config_type]

    store._fetch_type_all_workspaces = fetch_all
    store._fetch_type_workspace = fetch_one

    return store


@pytest.mark.asyncio
async def test_collections_known_before_flows_start_at_startup(store):

    await store.fetch_and_apply_config()

    assert store.known_at_flow_start == [True]


@pytest.mark.asyncio
async def test_collections_known_before_flows_start_on_notify(store):

    msg = MagicMock()
    msg.value.return_value = MagicMock(
        version=2,
        changes={FLOW_TYPE: ["default"], "collection": ["default"]},
        workspace_changes=None,
    )

    await store.on_config_notify(msg, None, None)

    assert store.known_at_flow_start == [True]


def test_other_handlers_keep_registration_order(store):

    extra = AsyncMock()
    store.register_config_handler(extra, types=["schema"])

    assert [e["handler"] for e in store.ordered_config_handlers()] == [
        store.on_collection_config, extra, store.on_configure_flows,
    ]
