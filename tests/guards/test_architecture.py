"""Architecture invariants that a machine can check (invariants-check P1 and P8)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "patchloop"
# The only modules that may start a host process: git for `apply`, and the environment check.
# Everything of the user's project runs in the sandbox.
HOST_PROCESS_MODULES = {"runs.py", "environment.py"}
HOST_PROCESS_NAMES = {"subprocess", "pty", "multiprocessing"}
# calls that start a process through a module that is otherwise harmless to import
PROCESS_CALLS = {
    "os": ("system", "popen", "exec", "spawn", "posix_spawn", "fork"),
    "asyncio": ("create_subprocess",),
}


def imported_roots(source: str) -> set[str]:
    roots = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def process_attributes(tree: ast.AST) -> list[tuple[str, str]]:
    """(module, name) for every `module.name` and `from module import name` in the tree."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            found.append((node.value.id, node.attr))
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.extend((node.module, alias.name) for alias in node.names)
    return found


def starts_processes(source: str) -> bool:
    if imported_roots(source) & HOST_PROCESS_NAMES:
        return True
    return any(
        name.startswith(PROCESS_CALLS.get(module, ()))
        for module, name in process_attributes(ast.parse(source))
    )


@pytest.mark.parametrize("path", sorted(SRC.rglob("*.py")), ids=lambda p: str(p.relative_to(SRC)))
def test_only_known_modules_start_host_processes(path: Path) -> None:
    if str(path.relative_to(SRC)) in HOST_PROCESS_MODULES:
        return

    assert not starts_processes(path.read_text(encoding="utf-8"))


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


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.system('ls')",
        "import os\nos.popen('ls')",
        "import os\nos.execv('/bin/ls', [])",
        "import os\nos.spawnl(0, '/bin/ls')",
        "import os\nos.posix_spawn('/bin/ls', [], {})",
        "import asyncio\nasyncio.create_subprocess_exec('ls')",
        "from os import system",
        "import subprocess",
    ],
)
def test_every_way_of_starting_a_process_is_seen(source: str) -> None:
    assert starts_processes(source)


def test_ordinary_use_of_os_is_not_a_process() -> None:
    assert not starts_processes("import os\nos.replace('a', 'b')\nos.fdopen(1)")
