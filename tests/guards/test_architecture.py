"""Architecture invariants that a machine can check (invariants-check P1 and P8)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "patchloop"
# The only modules that may start a host process: git for `apply`, and the environment check.
# Everything of the user's project runs in the sandbox.
HOST_PROCESS_MODULES = {"runs.py", "environment.py"}
HOST_PROCESS_NAMES = {"subprocess", "pty", "multiprocessing"}


def imported_roots(path: Path) -> set[str]:
    roots = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize("path", sorted(SRC.rglob("*.py")), ids=lambda p: str(p.relative_to(SRC)))
def test_only_known_modules_start_host_processes(path: Path) -> None:
    if str(path.relative_to(SRC)) in HOST_PROCESS_MODULES:
        return

    assert imported_roots(path) & HOST_PROCESS_NAMES == set()


def test_every_contract_inherits_the_frozen_base() -> None:
    tree = ast.parse((SRC / "schemas.py").read_text(encoding="utf-8"))
    loose = [
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name != "_Contract"
        and [ast.unparse(base) for base in node.bases] != ["_Contract"]
    ]

    assert loose == []
