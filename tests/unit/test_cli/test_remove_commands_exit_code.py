"""A command that changes what is loaded must not report a failure as success.

``delete_ontology.py`` and the ten delete commands fixed with it answer a
failure with a message on stderr and exit 1. ``remove-library-document``,
``unload-kg-core`` and ``load-kg-core`` remove a document and start or stop a
knowledge core, and each answered with a message on stdout and exit 0, so a
script could not tell a change that happened from one that did not.

The modules parse their arguments at import time, so each one is loaded the way
``test_delete_commands_exit_code.py`` loads them: everything above the
``__main__`` guard, executed into a fresh module.
"""

import ast
import sys
import types
from pathlib import Path

import pytest

CLI = Path(__file__).parents[3] / "trustgraph-cli" / "trustgraph" / "cli"

CASES = [
    ("remove_library_document", ["--identifier", "doc"]),
    ("unload_kg_core", ["--id", "core"]),
    ("load_kg_core", ["--id", "core"]),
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
def test_a_failed_removal_exits_non_zero(name, argv, monkeypatch, capsys):
    module = _load_module(name)
    monkeypatch.setattr(module, "Api", _Unreachable, raising=False)
    monkeypatch.setattr(sys, "argv", [f"tg-{name.replace('_', '-')}", *argv])

    with pytest.raises(SystemExit) as exit_info:
        module.main()

    assert exit_info.value.code == 1
    assert "connection refused" in capsys.readouterr().err
