"""Run records on disk until the database exists (decision 29, SPEC §10).

`fix` saves one record per run; `apply` reads it. The record is a file the host wrote earlier, so
it is read as input: the id is checked against its format before it becomes a path, and a record
of another schema version is refused instead of guessed at.
"""

import json
import os
import re
import secrets
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from patchloop.config import Config
from patchloop.schemas import SCHEMA_VERSION, RunResult

RUN_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")  # YYYYMMDD-HHMMSS-<4 hex>; also a branch name
RECORD_FILE = "record.json"
HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


class RunRecordError(RuntimeError):
    """A run record cannot be saved or loaded."""


class ApplyError(RuntimeError):
    """A stored fix cannot be put on a branch; the project is left as it was."""


class RunRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    run_id: str
    project: str  # resolved path of the original project
    model: str  # LiteLLM name of the model that answered (SPEC §12: reproducibility)
    prompt_version: str  # fingerprint of the agents' prompt texts, see `graph.prompt_version`
    issue: str | None = None
    result: RunResult


def new_run_id(now: datetime) -> str:
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def _check_id(run_id: str) -> None:
    if not RUN_ID.fullmatch(run_id):
        raise RunRecordError(f"invalid run id {run_id!r}: expected YYYYMMDD-HHMMSS-xxxx")


def _write_atomically(handle: int, temp: str, target: Path, text: str) -> None:
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(temp, target)  # atomic: `apply` never sees half a record


def save_record(runs_dir: Path, record: RunRecord) -> Path:
    """Write `<runs_dir>/<run_id>/record.json`; an existing run is never overwritten."""
    _check_id(record.run_id)
    folder = runs_dir.expanduser() / record.run_id
    try:
        folder.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise RunRecordError(f"run {record.run_id} already exists") from exc
    target = folder / RECORD_FILE
    handle, temp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        _write_atomically(handle, temp, target, record.model_dump_json(indent=2))
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return target


def _parse_record(path: Path, run_id: str) -> RunRecord:
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        raise RunRecordError(
            f"run {run_id} has schema version {version}, this patchloop reads {SCHEMA_VERSION}"
        )
    record = RunRecord.model_validate(data)
    if record.run_id != run_id:
        raise RunRecordError(f"run id {record.run_id} in the record does not match {run_id}")
    return record


def load_record(runs_dir: Path, run_id: str) -> RunRecord:
    _check_id(run_id)
    path = runs_dir.expanduser() / run_id / RECORD_FILE
    if not path.is_file():
        raise RunRecordError(f"no run {run_id} in {runs_dir}")
    try:
        return _parse_record(path, run_id)
    except RunRecordError:
        raise
    except (OSError, ValueError, AttributeError, ValidationError) as exc:
        raise RunRecordError(f"record of run {run_id} is unreadable: {exc}") from exc


# ---- apply ------------------------------------------------------------------------------------


def _git(
    project: Path, *args: str, timeout: float, input: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git in `project` without a shell; a missing git or a hang is an `ApplyError`."""
    try:
        return subprocess.run(
            ["git", *args],
            cwd=project,
            input=input,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApplyError(f"git could not be run: {exc}") from exc


def _safe_path(name: str) -> str:
    prefix, _, relative = name.partition("/")
    parts = relative.split("/")
    if prefix not in ("a", "b") or not relative:
        raise ApplyError(f"unexpected path in the diff: {name!r}")
    if "\\" in relative or "\0" in relative or relative.startswith("/"):
        raise ApplyError(f"unsafe path in the diff: {name!r}")
    if {"", ".", ".."} & set(parts) or ".git" in (part.lower() for part in parts):
        raise ApplyError(f"path outside the project in the diff: {name!r}")
    return relative


def _empty_file_path(line: str) -> str:
    """`diff --git a/P b/P` with the same P on both sides, nothing else."""
    rest = line[len("diff --git ") :]
    length = (len(rest) - 5) // 2  # "a/" + P + " b/" + P
    path = rest[2 : 2 + length]
    if length < 1 or rest != f"a/{path} b/{path}":
        raise ApplyError(f"unexpected line in the diff: {line!r}")
    return _safe_path(f"b/{path}")


def diff_paths(diff: str) -> list[str]:
    """Files the diff writes, after checking that it holds nothing but plain unified hunks.

    The record is a file on disk, so the diff is input: only `---`/`+++`/`@@` lines and hunk
    bodies are accepted (no renames, modes or binary patches), and every path must stay inside
    the project. Header lines are told from hunk lines by the line counts in `@@`.
    """
    changed: set[str] = set()
    old = new = 0  # lines still expected in the current hunk
    empty_file = False  # the previous line opened an empty-new-file block
    blocks = False  # an empty-file block was seen: only more such blocks may follow
    lines = diff.split("\n")  # not splitlines: form feed and the like are inside a line
    if lines[-1] == "":
        lines.pop()
    for line in lines:
        if empty_file:  # the one extension we accept: exactly `new file mode 100644`
            if line != "new file mode 100644":
                raise ApplyError(f"unexpected line in the diff: {line!r}")
            empty_file = False
        elif line.startswith("diff --git "):
            if old > 0 or new > 0:
                raise ApplyError(f"unexpected line in the diff: {line!r}")
            changed.add(_empty_file_path(line))
            empty_file = blocks = True
        elif blocks:  # git would read a `---` line here as part of the block's header
            raise ApplyError(f"unexpected line in the diff: {line!r}")
        elif old > 0 or new > 0:
            if line.startswith("\\"):
                continue
            marker = line[:1]
            old -= marker in ("-", " ", "")
            new -= marker in ("+", " ", "")
            if marker not in ("-", "+", " ", ""):
                raise ApplyError(f"malformed hunk in the diff: {line!r}")
        elif line.startswith("--- "):
            if line[4:] != "/dev/null":
                _safe_path(line[4:])
        elif line.startswith("+++ "):
            if line[4:] == "/dev/null":
                raise ApplyError("the diff deletes a file, which a fix never does")
            changed.add(_safe_path(line[4:]))
        elif match := HUNK.fullmatch(line):
            old = int(match[1]) if match[1] is not None else 1
            new = int(match[2]) if match[2] is not None else 1
        elif not line.startswith("\\"):
            raise ApplyError(f"unexpected line in the diff: {line!r}")
    if empty_file:
        raise ApplyError("the diff ends inside an empty-file block")
    return sorted(changed)


GitRun = Callable[..., subprocess.CompletedProcess[str]]  # (project, *args, input=) -> result


def _apply_diff(git: GitRun, project: Path, diff: str) -> None:
    applied = git(project, "apply", "-", input=diff)
    if applied.returncode != 0:
        raise ApplyError(f"git apply failed: {applied.stderr.strip()}")


def _drop_branch(git: GitRun, project: Path, back: list[str], branch: str) -> None:
    git(project, *back)
    git(project, "branch", "-D", branch)


def _check_ready(git: GitRun, project: Path, branch: str, diff: str) -> None:
    """Every refusal of `apply`, before anything in the project changes."""
    if not project.is_dir():
        raise ApplyError(f"the project {project} no longer exists")
    inside = git(project, "rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise ApplyError(f"{project} is not a git work tree; apply needs git")
    if git(project, "rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
        raise ApplyError("the repository has no commits yet")
    status = git(project, "status", "--porcelain")
    if status.returncode != 0 or status.stdout.strip():
        raise ApplyError("the working tree is not clean: commit or stash the changes first")
    if git(project, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
        raise ApplyError(f"branch {branch} already exists")
    checked = git(project, "apply", "--check", "-", input=diff)
    if checked.returncode != 0:
        why = checked.stderr.strip()
        raise ApplyError(f"the diff does not apply to the current project: {why}")


def _apply_on_branch(git: GitRun, project: Path, branch: str, diff: str) -> None:
    """Create `branch` and apply the diff; if applying fails, go back and delete the branch."""
    current = git(project, "branch", "--show-current").stdout.strip()
    head = git(project, "rev-parse", "HEAD").stdout.strip()
    created = git(project, "switch", "-c", branch)
    if created.returncode != 0:
        raise ApplyError(f"cannot create branch {branch}: {created.stderr.strip()}")
    try:
        _apply_diff(git, project, diff)
    except ApplyError as exc:
        back = ["switch", current] if current else ["switch", "--detach", head]
        try:
            _drop_branch(git, project, back, branch)
        except ApplyError as again:  # keep the original error; say what may be left behind
            raise ApplyError(
                f"{exc} (rollback failed: {again}; branch {branch} may be left behind)"
            ) from exc
        raise


def apply_record(record: RunRecord, git_timeout_s: float | None = None) -> list[str]:
    """Put the stored fix on the branch `patchloop/<run_id>` as an unstaged working-tree change.

    No commit, no push, no `git add`. Every refusal happens before anything is changed; if the
    last step fails after the branch exists, the original branch is restored and the new one
    deleted. Only the fix is applied: the generated test is not in the diff.
    """
    limit = git_timeout_s if git_timeout_s is not None else Config().git_timeout_s

    def git(
        project: Path, *args: str, input: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return _git(project, *args, timeout=limit, input=input)

    diff = record.result.diff
    if not diff:
        raise ApplyError(f"run {record.run_id} has no diff to apply ({record.result.status})")
    changed = diff_paths(diff)
    project = Path(record.project)
    branch = f"patchloop/{record.run_id}"
    _check_ready(git, project, branch, diff)
    _apply_on_branch(git, project, branch, diff)
    return changed
