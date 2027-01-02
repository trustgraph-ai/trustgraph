"""A write that fails must not look like a write that worked.

The ``put-*`` commands answer a failure with a message and exit 0, so a script
that loads a schema, a policy rule or a capability cannot tell a load that
failed from one that landed. They now write the message to stderr and exit 1,
like the download, remove, upload and get commands do.

The modules parse their arguments at import time, so each one is loaded the way
``test_remove_commands_exit_code.py`` loads them: everything above the
``__main__`` guard, executed into a fresh module.
"""

import ast
import sys
import types
from pathlib import Path

import pytest

CLI = Path(__file__).parents[3] / "trustgraph-cli" / "trustgraph" / "cli"

CASES = [
    ("put_capability", ["key", "--action", "action"]),
    ("put_config_item", ["--type", "prompt", "--key", "key", "--value", "value"]),
    ("put_de_core", ["--id", "core", "-i", "core.msgpack"]),
    ("put_flow_blueprint", ["-n", "blueprint", "-c", "{}"]),
    ("put_kg_core", ["--id", "core", "-i", "core.msgpack"]),
    ("put_policy_rule", ["key", "-f", "rule.json"]),
    ("put_remote_action", ["key", "--request-topic", "req",
                           "--response-topic", "res"]),
    ("put_schema", ["key", "-f", "schema.json"]),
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


def _with_input_files(argv, tmp_path):
    """Give the commands that read an input file one that exists."""
    out = []
    for arg in argv:
        if arg.endswith((".json", ".msgpack")):
            path = tmp_path / arg
            path.write_text("{}")
            out.append(str(path))
        else:
            out.append(arg)
    return out


@pytest.mark.parametrize(("name", "argv"), CASES)
def test_a_failed_write_exits_non_zero(name, argv, tmp_path, monkeypatch, capsys):
    module = _load_module(name)
    monkeypatch.setattr(module, "Api", _Unreachable, raising=False)
    monkeypatch.setattr(
        sys, "argv", [f"tg-{name.replace('_', '-')}", *_with_input_files(argv, tmp_path)]
    )

    with pytest.raises(SystemExit) as exit_info:
        module.main()

    assert exit_info.value.code == 1
    assert "connection refused" in capsys.readouterr().err


def test_a_failed_write_keeps_stdout_clean(monkeypatch, capsys):
    module = _load_module("put_config_item")
    monkeypatch.setattr(module, "Api", _Unreachable, raising=False)
    monkeypatch.setattr(
        sys, "argv",
        ["tg-put-config-item", "--type", "prompt", "--key", "key",
         "--value", "value"],
    )

    with pytest.raises(SystemExit):
        module.main()

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Exception: connection refused" in captured.err
