"""A workspace that is removed when the `with` block ends, for tests that need a copy."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from patchloop.sandbox import make_workspace, remove_workspace


@contextmanager
def workspace(project: Path, parent: Path | None = None, copy_env: bool = False) -> Iterator[Path]:
    path = make_workspace(project, parent, copy_env)
    try:
        yield path
    finally:
        remove_workspace(path)
