"""A command that uploads something must not report a failure as success.

``put-kg-core``, ``put-de-core`` and ``add-library-document`` answer a failure
with a message and exit 0, so a script that uploads a core or a document cannot
tell an upload that happened from one that did not. They now write the message
to stderr and exit 1, like the download and remove commands do.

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
    ("put_kg_core", ["--id", "core", "-i", "core.msgpack"]),
    ("put_de_core", ["--id", "core", "-i", "core.msgpack"]),
    ("add_library_document", ["-k", "application/pdf", "document.pdf"]),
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
def test_a_failed_upload_exits_non_zero(name, argv, monkeypatch, capsys):
    module = _load_module(name)
    monkeypatch.setattr(module, "Api", _Unreachable, raising=False)
    monkeypatch.setattr(sys, "argv", [f"tg-{name.replace('_', '-')}", *argv])

    with pytest.raises(SystemExit) as exit_info:
        module.main()

    assert exit_info.value.code == 1
    assert "connection refused" in capsys.readouterr().err
