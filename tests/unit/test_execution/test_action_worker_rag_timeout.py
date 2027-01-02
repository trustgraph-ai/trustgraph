"""Exercise the action worker's RAG timeout from CLI to outgoing request."""

import argparse
import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from trustgraph.execution.action_worker.service import Processor
from trustgraph.schema import ActionRequest


def make_worker(**params):
    with patch(
        "trustgraph.execution.action_worker.service.ActionService.__init__",
        return_value=None,
    ), patch.object(Processor, "register_specification"), patch.object(
        Processor, "register_config_handler",
    ):
        return Processor(id="test-rag-worker", **params)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["graph", "document"])
@pytest.mark.parametrize("flags, expected", [
    ([], 300),
    (["--rag-timeout", "725"], 725),
])
async def test_rag_request_timeout(kind, flags, expected):
    parser = argparse.ArgumentParser()
    Processor.add_args(parser)
    args = parser.parse_args(["--idle-timeout", "42", *flags])
    worker = make_worker(rag_timeout=args.rag_timeout, idle_timeout=args.idle_timeout)

    client = AsyncMock()
    client.rag.return_value = "answer"
    output = AsyncMock()
    routes = {f"{kind}-rag-request": client, "response": output}
    msg = Mock()
    msg.properties.return_value = {"id": "message"}
    msg.value.return_value = ActionRequest(
        run_id="run", step_id="step", capability=f"{kind}-rag-query",
        inputs=json.dumps({"query": {"text": "question"}}),
    )

    await worker.on_message(msg, None, routes.__getitem__)

    client.rag.assert_awaited_once()
    assert client.rag.await_args.kwargs["timeout"] == expected
    assert worker._idle_timeout == 42
    assert output.send.await_args.args[0].error is None


@pytest.mark.parametrize("value", [0, -1, False, True, 1.5, "300", None])
def test_invalid_rag_timeout(value):
    with pytest.raises(ValueError, match="rag_timeout"):
        make_worker(rag_timeout=value)
