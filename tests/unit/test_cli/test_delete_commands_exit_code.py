"""A delete command that failed must not look like one that worked.

Every other CLI in this package answers a failure with a message on stderr and
exit 1 (see ``_iam.run_main`` and ``delete_ontology.py``). The delete commands
below answered with a message on stdout and exit 0, so a script that deleted a
collection, a schema or a policy rule could not tell success from failure.

The modules parse their arguments at import time, so each one is loaded the way
``test_doc_embeds_errors.py`` loads them: everything above the ``__main__``
guard, executed into a fresh module.
"""

import ast
import sys
import types
from pathlib import Path

import pytest

CLI = Path(__file__).parents[3] / "trustgraph-cli" / "trustgraph" / "cli"

CASES = [
    ("delete_capability", ["cap-key"]),
    ("delete_collection", ["my-collection", "--yes"]),
    ("delete_config_item", ["--type", "llm", "--key", "cfg"]),
    ("delete_flow_blueprint", ["--blueprint-name", "bp"]),
    ("delete_kg_core", ["--id", "core"]),
    ("delete_mcp_tool", ["--id", "tool"]),
    ("delete_policy_rule", ["rule-key"]),
    ("delete_remote_action", ["action-key"]),
    ("delete_schema", ["schema-key"]),
    ("delete_tool", ["--id", "tool"]),
]


def _load_module(name):
    """Execute a CLI module without running its entry point."""
    source = (CLI / f"{name}.py").read_text()
    tree = ast.parse(source)
    body = [
        node for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef,
                             ast.FunctionDef, ast.AsyncFunctionDef, ast.Assign))
    ]
    module = types.ModuleType(name)
    exec(compile(ast.Module(body=body, type_ignores=[]), name, "exec"),
         module.__dict__)
    return module


class _Unreachable:
    """An API client that cannot be built, standing in for an unreachable server."""

    def __init__(self, *args, **kwargs):
        raise RuntimeError("connection refused")


@pytest.mark.parametrize(("name", "argv"), CASES)
def test_a_failed_delete_exits_non_zero(name, argv, monkeypatch, capsys):
    module = _load_module(name)
    monkeypatch.setattr(module, "Api", _Unreachable, raising=False)
    monkeypatch.setattr(sys, "argv", [f"tg-{name.replace('_', '-')}", *argv])

    with pytest.raises(SystemExit) as exit_info:
        module.main()

    assert exit_info.value.code == 1
    assert "connection refused" in capsys.readouterr().err
