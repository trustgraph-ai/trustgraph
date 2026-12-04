"""
Tests for ActionRequestTranslator and ActionResponseTranslator —
encode/decode of is_final, port, and inputs_complete fields,
and encode_with_completion fin derivation.
"""

import json
import pytest

from trustgraph.schema import ActionRequest, ActionResponse
from trustgraph.schema.core.primitives import Error
from trustgraph.messaging.translators.action import (
    ActionRequestTranslator,
    ActionResponseTranslator,
)


class TestActionRequestTranslator:

    def setup_method(self):
        self.t = ActionRequestTranslator()

    def test_decode_basic(self):
        data = {
            "run-id": "r1",
            "step-id": "s1",
            "capability": "echo",
            "params": {"q": {"artifact-type": "X", "artifact": {}}},
        }
        req = self.t.decode(data)
        assert req.run_id == "r1"
        assert req.capability == "echo"
        assert req.is_final is False
        assert req.port == ""
        assert req.inputs_complete is False

    def test_decode_with_streaming_fields(self):
        data = {
            "run-id": "r1",
            "step-id": "s1",
            "capability": "echo",
            "params": {},
            "is-final": True,
            "port": "goal",
            "inputs-complete": True,
        }
        req = self.t.decode(data)
        assert req.is_final is True
        assert req.port == "goal"
        assert req.inputs_complete is True

    def test_encode_basic(self):
        req = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            params=json.dumps({"q": "v"}),
        )
        data = self.t.encode(req)
        assert data["run-id"] == "r1"
        assert "is-final" not in data
        assert "port" not in data
        assert "inputs-complete" not in data

    def test_encode_with_streaming_fields(self):
        req = ActionRequest(
            run_id="r1", step_id="s1", capability="echo",
            params=json.dumps({}),
            is_final=True, port="data", inputs_complete=True,
        )
        data = self.t.encode(req)
        assert data["is-final"] is True
        assert data["port"] == "data"
        assert data["inputs-complete"] is True

    def test_roundtrip(self):
        req = ActionRequest(
            run_id="r1", step_id="s1", capability="x",
            params=json.dumps({"k": "v"}),
            is_final=True, port="p", inputs_complete=True,
        )
        data = self.t.encode(req)
        decoded = self.t.decode(data)
        assert decoded.run_id == req.run_id
        assert decoded.is_final == req.is_final
        assert decoded.port == req.port
        assert decoded.inputs_complete == req.inputs_complete


class TestActionResponseTranslator:

    def setup_method(self):
        self.t = ActionResponseTranslator()

    def test_encode_includes_is_final(self):
        resp = ActionResponse(
            run_id="r1", step_id="s1",
            artifacts=json.dumps({"a": {"artifact-type": "X"}}),
            is_final=True,
        )
        data = self.t.encode(resp)
        assert data["is-final"] is True

    def test_encode_is_final_false(self):
        resp = ActionResponse(
            run_id="r1", step_id="s1", artifacts="",
        )
        data = self.t.encode(resp)
        assert data["is-final"] is False

    def test_encode_with_completion_fin_from_is_final(self):
        resp = ActionResponse(
            run_id="r1", step_id="s1", artifacts="",
            is_final=True,
        )
        data, fin = self.t.encode_with_completion(resp)
        assert fin is True

    def test_encode_with_completion_fin_from_error(self):
        resp = ActionResponse(
            run_id="r1", step_id="s1", artifacts="",
            is_final=False,
            error=Error(type="test", message="boom"),
        )
        data, fin = self.t.encode_with_completion(resp)
        assert fin is True

    def test_encode_with_completion_not_fin(self):
        resp = ActionResponse(
            run_id="r1", step_id="s1", artifacts="",
            is_final=False,
        )
        data, fin = self.t.encode_with_completion(resp)
        assert fin is False
