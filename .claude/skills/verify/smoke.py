"""Drive the real `patchloop` CLI the way a user does: check, fix, apply.

A throw-away git project with a one-line bug is created in a temporary directory, so nothing of
the user is touched. Needs Docker and a running Ollama with the configured model. Standard
library only.

PASS means the pipeline works. Whether the model fixed the bug is printed as the run status and
is a result to report, not something to tune the prompt for.
"""

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[3]
PROJECT_FILES = {
    "requirements.txt": "",
    "pkg/__init__.py": "",
    "pkg/calc.py": "def add(a, b):\n    return a - b\n",
    "tests/test_calc.py": (
        "from pkg.calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
    ),
}
# With a description the existing test passes, so the Tester has to reproduce the bug itself.
PASSING_TEST = "from pkg.calc import add\n\n\ndef test_add_zero():\n    assert add(0, 0) == 0\n"
RUN_ID = re.compile(r"^Run (\d{8}-\d{6}-[0-9a-f]{4})$", re.MULTILINE)
COMMAND_TIMEOUT_SECONDS = 2400  # above loop.total_timeout_s, which covers the image build too
ENVIRONMENT_ERROR = 2  # patchloop's exit code for a usage or environment problem


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT_SECONDS,
        check=False,
    )
    print(f"$ {' '.join(command)} -> {result.returncode}")
    return result


def require(condition: bool, message: str, output: str = "") -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}\n{output[-3000:]}")


def git(project: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=verify", "-c", "user.email=verify@example.com"]
    result = subprocess.run(
        ["git", *identity, *arguments], cwd=project, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def make_project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", *files)
    git(root, "commit", "-q", "-m", "init")
    return root


def patchloop(*arguments: str) -> subprocess.CompletedProcess[str]:
    return run(["uv", "run", "patchloop", *arguments], REPOSITORY)


def check_fix_and_apply(folder: Path, issue: str | None) -> None:
    files = dict(PROJECT_FILES)
    if issue:
        files["tests/test_calc.py"] = PASSING_TEST
    project = make_project(folder / "project", files)
    config = folder / "patchloop.yml"
    config.write_text(f"runs_dir: {folder / 'runs'}\n", encoding="utf-8")
    head = git(project, "rev-parse", "HEAD")

    environment = patchloop("check", "--config", str(config))
    require(environment.returncode == 0, "environment check failed", environment.stdout)

    extra = ["--issue", issue] if issue else []
    fix = patchloop("fix", str(project), "--config", str(config), *extra)
    print(fix.stdout)
    require(fix.returncode != ENVIRONMENT_ERROR, "fix stopped with an error", fix.stdout)
    require(git(project, "status", "--porcelain") == "", "fix modified the original project")
    found = RUN_ID.search(fix.stdout)
    require(found is not None, "fix printed no run id", fix.stdout + fix.stderr)

    if "patchloop apply" not in fix.stdout:
        print("No diff to apply: `apply` was not exercised.")
        return
    applied = patchloop("apply", found.group(1), "--config", str(config))
    print(applied.stdout)
    require(applied.returncode == 0, "apply failed", applied.stdout + applied.stderr)
    branch = git(project, "branch", "--show-current")
    require(branch == f"patchloop/{found.group(1)}", f"apply left the project on {branch!r}")
    require(git(project, "rev-parse", "HEAD") == head, "apply made a commit")
    require(git(project, "status", "--porcelain") != "", "apply changed no file")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue", help="Bug description; runs the mode with a description.")
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="patchloop-verify-") as folder:
        check_fix_and_apply(Path(folder).resolve(), arguments.issue)
    print("PASS")


if __name__ == "__main__":
    sys.exit(main())
