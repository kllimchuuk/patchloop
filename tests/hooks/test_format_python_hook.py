"""The formatting hook in `.claude/hooks/format_python.py`."""

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPOSITORY = Path(__file__).resolve().parents[2]
HOOK = REPOSITORY / ".claude" / "hooks" / "format_python.py"
EDITED = REPOSITORY / "src" / "patchloop" / "cli.py"


def load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("format_python", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("path", [EDITED, REPOSITORY / "tests" / "conftest.py", HOOK])
def test_project_python_files_are_formatted(path: Path) -> None:
    assert load_hook().target(str(path)) == path


@pytest.mark.parametrize(
    "path",
    [
        REPOSITORY / "CLAUDE.md",
        REPOSITORY / "docs" / "SPEC.md",
        REPOSITORY / "src" / "patchloop" / "missing_module.py",
        REPOSITORY / "tests" / "fixtures" / "broken.py",
        Path("/tmp/elsewhere.py"),
    ],
)
def test_other_files_are_left_alone(path: Path) -> None:
    assert load_hook().target(str(path)) is None


def run_main_with_ruff(monkeypatch: pytest.MonkeyPatch, returncode: int) -> list[list[str]]:
    hook = load_hook()
    calls: list[list[str]] = []

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        calls.append(command)
        return subprocess.CompletedProcess(command, returncode, "", "cannot parse")

    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(EDITED)}}
    monkeypatch.setattr(hook.subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    hook.main()
    return calls


def test_edited_file_is_passed_to_ruff_format(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = run_main_with_ruff(monkeypatch, returncode=0)

    assert calls == [["uv", "run", "ruff", "format", "-q", str(EDITED)]]


def test_format_failure_is_reported_to_the_agent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_main_with_ruff(monkeypatch, returncode=2)

    assert exit_info.value.code == 2
    assert "cannot parse" in capsys.readouterr().err
