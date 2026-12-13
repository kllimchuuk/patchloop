"""Working copy of the project: the original is never modified (SPEC §3)."""

import os
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

PREFIX = "patchloop-"
IGNORED = (
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
)
ENV_TEMPLATES = (".env.example", ".env.sample", ".env.template")  # no secrets, copied always
SECRET_FILES = (".envrc", ".netrc", ".pypirc")  # direnv, credentials for hosts and package indexes

_created: set[Path] = set()  # remove_workspace deletes only these


def _ignore(copy_env: bool) -> Callable[[str, list[str]], set[str]]:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        skipped = {name for name in names if name in IGNORED}
        if not copy_env:
            skipped |= {name for name in names if _is_secret(name)}
        return skipped

    return ignore


def _is_secret(name: str) -> bool:
    if name in ENV_TEMPLATES:
        return False
    return name.startswith(".env.") or name.endswith(".env") or name in SECRET_FILES


def make_workspace(project: Path, parent: Path | None = None, copy_env: bool = False) -> Path:
    """Copy `project` into a fresh temp directory and return it; remove it with remove_workspace.

    Symlinks are copied as links, not followed, so nothing outside the project gets into the copy.
    The copy is untrusted after a run: code in the container can add symlinks pointing anywhere,
    so host-side code must not follow links from it (decision 23).
    `.env` files are left out unless `copy_env` is set.
    """
    if not project.is_dir():
        raise FileNotFoundError(f"project directory not found: {project}")
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=parent))
    _created.add(root)
    try:
        _copy(project, root, copy_env)
    except BaseException:
        remove_workspace(root)  # a half-made copy of the project must not stay in /tmp
        raise
    return root


def _copy(project: Path, root: Path, copy_env: bool) -> None:
    shutil.copytree(project, root, symlinks=True, ignore=_ignore(copy_env), dirs_exist_ok=True)


def _make_removable(root: Path) -> None:
    """Give the owner full access to every real directory under `root`, top-down.

    Code in the sandbox runs as the host user and may leave directories read-only or unlistable
    (a test of permission errors, or `chmod -R a-w`); `rmtree` cannot delete their content then.
    Links are skipped, so nothing outside the copy changes mode.
    """
    os.chmod(root, stat.S_IRWXU)
    for directory, subdirs, _files in os.walk(root):
        for name in subdirs:
            path = os.path.join(directory, name)
            if not os.path.islink(path):
                os.chmod(path, stat.S_IRWXU)


def remove_workspace(workspace: Path) -> None:
    """Delete a directory made by make_workspace in this process; refuse anything else."""
    if workspace not in _created:
        raise ValueError(f"not a patchloop workspace: {workspace}")
    _make_removable(workspace)
    shutil.rmtree(workspace)
    _created.discard(workspace)


@contextmanager
def workspace(project: Path, parent: Path | None = None, copy_env: bool = False) -> Iterator[Path]:
    path = make_workspace(project, parent, copy_env)
    try:
        yield path
    finally:
        remove_workspace(path)
