#!/usr/bin/env python3
"""PostToolUse hook: run `ruff format` on every Python file the agent edits.

Claude Code passes the tool call as JSON on stdin. Only files under the project's code folders
are touched; test fixtures are captured data and stay byte for byte. Exit code 2 reports a file
the formatter could not parse back to the agent.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
FORMATTED = ("src", "tests", ".claude")
SKIPPED = "fixtures"


def target(file_path: str) -> Path | None:
    """The file to format, or None when it is not a project Python file."""
    path = Path(file_path).resolve()
    if path.suffix != ".py":
        return None
    try:
        relative = path.relative_to(REPOSITORY)
    except ValueError:
        return None
    if relative.parts[0] not in FORMATTED or SKIPPED in relative.parts or not path.is_file():
        return None
    return path


def main() -> None:
    event = json.load(sys.stdin)
    path = target(event.get("tool_input", {}).get("file_path", ""))
    if path is None:
        return
    result = subprocess.run(
        ["uv", "run", "ruff", "format", "-q", str(path)],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"ruff could not format {path}:\n{result.stderr}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
