"""
Regression tests verifying that partial user/workspace updates preserve
omitted boolean flags (enabled, must_change_password), while explicit
flags still update and create operations keep their defaults.
"""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from trustgraph.iam.service.iam import IamService
from trustgraph.messaging.translators.iam import IamRequestTranslator
from trustgraph.schema import IamRequest, UserInput, WorkspaceInput


def _make_service():
    svc = object.__new__(IamService)
    svc.table_store = Mock()
    svc.bootstrap_mode = "token"
    svc.bootstrap_token = "tok"
    svc._on_workspace_created = None
    svc._on_workspace_deleted = None
    svc._signing_key = None
    svc._signing_key_lock = asyncio.Lock()
    return svc


class TestTranslatorPartialInputFlags:

    def test_decode_partial_user_leaves_flags_none(self):
        t = IamRequestTranslator()
        req = t.decode({
            "operation": "update-user",
            "user_id": "u1",
            "user": {"name": "Alice Updated"},
        })
        assert req.user is not None
        assert req.user.name == "Alice Updated"
        assert req.user.enabled is None
        assert req.user.must_change_password is None

    def test_encode_omits_unset_user_flags_and_round_trips(self):
        t = IamRequestTranslator()
        req = IamRequest(
            operation="update-user",
            user_id="u1",
            user=UserInput(name="Alice Updated"),
        )
        encoded = t.encode(req)
        assert "enabled" not in encoded["user"]
        assert "must_change_password" not in encoded["user"]

        decoded = t.decode(encoded)
        assert decoded.user.enabled is None
        assert decoded.user.must_change_password is None

    def test_encode_decode_explicit_user_flags(self):
        t = IamRequestTranslator()
        req = IamRequest(
            operation="update-user",
            user_id="u1",
            user=UserInput(
                name="Alice",
                enabled=False,
                must_change_password=True,
            ),
        )
        encoded = t.encode(req)
        assert encoded["user"]["enabled"] is False
        assert encoded["user"]["must_change_password"] is True

        decoded = t.decode(encoded)
        assert decoded.user.enabled is False
        assert decoded.user.must_change_password is True

    def test_decode_partial_workspace_leaves_enabled_none(self):
        t = IamRequestTranslator()
        req = t.decode({
            "operation": "update-workspace",
            "workspace_record": {"id": "ws1", "name": "Renamed"},
        })
        assert req.workspace_record is not None
        assert req.workspace_record.id == "ws1"
        assert req.workspace_record.name == "Renamed"
        assert req.workspace_record.enabled is None

    def test_encode_omits_unset_workspace_enabled_and_round_trips(self):
        t = IamRequestTranslator()
        req = IamRequest(
            operation="update-workspace",
            workspace_record=WorkspaceInput(id="ws1", name="Renamed"),
        )
        encoded = t.encode(req)
        assert "enabled" not in encoded["workspace_record"]

        decoded = t.decode(encoded)
        assert decoded.workspace_record.enabled is None

    def test_encode_decode_explicit_workspace_enabled(self):
        t = IamRequestTranslator()
        req = IamRequest(
            operation="update-workspace",
            workspace_record=WorkspaceInput(
                id="ws1", name="Renamed", enabled=False,
            ),
        )
        encoded = t.encode(req)
        assert encoded["workspace_record"]["enabled"] is False

        decoded = t.decode(encoded)
        assert decoded.workspace_record.enabled is False


class TestServicePartialUpdatePreservesFlags:

    @pytest.mark.asyncio
    async def test_partial_user_update_preserves_disabled_and_mcp(self):
        svc = _make_service()
        existing = (
            "u1", "default", "alice", "Alice", "alice@example.com",
            "hash", ["reader"], False, True, None,
        )
        updated = (
            "u1", "default", "alice", "Alice New", "alice@example.com",
            "hash", ["reader"], False, True, None,
        )
        svc.table_store.get_user = AsyncMock(side_effect=[existing, updated])
        svc.table_store.update_user_profile = AsyncMock()

        req = IamRequestTranslator().decode({
            "operation": "update-user",
            "user_id": "u1",
            "user": {"name": "Alice New"},
        })
        resp = await svc.handle_update_user(req)

        assert resp.error is None
        svc.table_store.update_user_profile.assert_awaited_once_with(
            id="u1",
            name="Alice New",
            email="alice@example.com",
            roles=["reader"],
            enabled=False,
            must_change_password=True,
        )

    @pytest.mark.asyncio
    async def test_explicit_user_flags_still_update(self):
        svc = _make_service()
        existing = (
            "u1", "default", "alice", "Alice", "alice@example.com",
            "hash", ["reader"], False, True, None,
        )
        updated = (
            "u1", "default", "alice", "Alice", "alice@example.com",
            "hash", ["reader"], True, False, None,
        )
        svc.table_store.get_user = AsyncMock(side_effect=[existing, updated])
        svc.table_store.update_user_profile = AsyncMock()

        req = IamRequest(
            operation="update-user",
            user_id="u1",
            user=UserInput(enabled=True, must_change_password=False),
        )
        resp = await svc.handle_update_user(req)

        assert resp.error is None
        svc.table_store.update_user_profile.assert_awaited_once_with(
            id="u1",
            name="Alice",
            email="alice@example.com",
            roles=["reader"],
            enabled=True,
            must_change_password=False,
        )

    @pytest.mark.asyncio
    async def test_partial_workspace_update_preserves_disabled(self):
        svc = _make_service()
        existing = ("ws1", "Old Name", False, None)
        updated = ("ws1", "New Name", False, None)
        svc.table_store.get_workspace = AsyncMock(
            side_effect=[existing, updated],
        )
        svc.table_store.update_workspace = AsyncMock()

        req = IamRequestTranslator().decode({
            "operation": "update-workspace",
            "workspace_record": {"id": "ws1", "name": "New Name"},
        })
        resp = await svc.handle_update_workspace(req)

        assert resp.error is None
        svc.table_store.update_workspace.assert_awaited_once_with(
            id="ws1",
            name="New Name",
            enabled=False,
        )

    @pytest.mark.asyncio
    async def test_explicit_workspace_enabled_still_updates(self):
        svc = _make_service()
        existing = ("ws1", "Workspace 1", False, None)
        updated = ("ws1", "Workspace 1", True, None)
        svc.table_store.get_workspace = AsyncMock(
            side_effect=[existing, updated],
        )
        svc.table_store.update_workspace = AsyncMock()

        req = IamRequest(
            operation="update-workspace",
            workspace_record=WorkspaceInput(id="ws1", enabled=True),
        )
        resp = await svc.handle_update_workspace(req)

        assert resp.error is None
        svc.table_store.update_workspace.assert_awaited_once_with(
            id="ws1",
            name="Workspace 1",
            enabled=True,
        )


class TestServiceCreateDefaults:

    @pytest.mark.asyncio
    async def test_create_user_defaults_enabled_true_and_mcp_false(self):
        svc = _make_service()
        svc.table_store.get_workspace = AsyncMock(
            return_value=("default", "Default", True, None),
        )
        svc.table_store.get_user_id_by_username = AsyncMock(return_value=None)
        svc.table_store.put_user = AsyncMock()
        svc.table_store.get_user = AsyncMock(
            return_value=(
                "u-new", "default", "bob", "Bob", "", "hash",
                ["reader"], True, False, None,
            ),
        )

        req = IamRequest(
            operation="create-user",
            workspace="default",
            user=UserInput(
                username="bob",
                name="Bob",
                password="secret-password",
                roles=["reader"],
            ),
        )
        resp = await svc.handle_create_user(req)

        assert resp.error is None
        kwargs = svc.table_store.put_user.call_args.kwargs
        assert kwargs["enabled"] is True
        assert kwargs["must_change_password"] is False

    @pytest.mark.asyncio
    async def test_create_user_respects_explicit_flags(self):
        svc = _make_service()
        svc.table_store.get_workspace = AsyncMock(
            return_value=("default", "Default", True, None),
        )
        svc.table_store.get_user_id_by_username = AsyncMock(return_value=None)
        svc.table_store.put_user = AsyncMock()
        svc.table_store.get_user = AsyncMock(
            return_value=(
                "u-new", "default", "bob", "Bob", "", "hash",
                ["reader"], False, True, None,
            ),
        )

        req = IamRequest(
            operation="create-user",
            workspace="default",
            user=UserInput(
                username="bob",
                name="Bob",
                password="secret-password",
                roles=["reader"],
                enabled=False,
                must_change_password=True,
            ),
        )
        resp = await svc.handle_create_user(req)

        assert resp.error is None
        kwargs = svc.table_store.put_user.call_args.kwargs
        assert kwargs["enabled"] is False
        assert kwargs["must_change_password"] is True

    @pytest.mark.asyncio
    async def test_create_workspace_defaults_enabled_true(self):
        svc = _make_service()
        created = ("ws-new", "New WS", True, None)
        svc.table_store.get_workspace = AsyncMock(side_effect=[None, created])
        svc.table_store.put_workspace = AsyncMock()

        req = IamRequest(
            operation="create-workspace",
            workspace_record=WorkspaceInput(id="ws-new", name="New WS"),
        )
        resp = await svc.handle_create_workspace(req)

        assert resp.error is None
        kwargs = svc.table_store.put_workspace.call_args.kwargs
        assert kwargs["enabled"] is True

    @pytest.mark.asyncio
    async def test_create_workspace_respects_explicit_disabled(self):
        svc = _make_service()
        created = ("ws-new", "New WS", False, None)
        svc.table_store.get_workspace = AsyncMock(side_effect=[None, created])
        svc.table_store.put_workspace = AsyncMock()

        req = IamRequest(
            operation="create-workspace",
            workspace_record=WorkspaceInput(
                id="ws-new", name="New WS", enabled=False,
            ),
        )
        resp = await svc.handle_create_workspace(req)

        assert resp.error is None
        kwargs = svc.table_store.put_workspace.call_args.kwargs
        assert kwargs["enabled"] is False
