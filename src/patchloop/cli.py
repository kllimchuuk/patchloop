"""Command line interface (SPEC §10)."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import docker
import typer
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from patchloop import __version__
from patchloop.config import Config, ConfigError, load_config, with_project
from patchloop.environment import check_environment
from patchloop.graph import prompt_version, run_fix
from patchloop.llm.client import LiteLLMClient, LLMClient
from patchloop.runs import (
    ApplyError,
    RunRecord,
    RunRecordError,
    apply_record,
    load_record,
    new_run_id,
    save_record,
)
from patchloop.schemas import CheckResult, RunResult

app = typer.Typer(help="Fix bugs in Python projects with a multi-agent system on a local LLM.")
console = Console()


def _version(value: bool) -> None:
    if value:
        console.print(f"patchloop {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    """Fix bugs in Python projects with a multi-agent system on a local LLM."""


@app.command()
def check(
    config: Annotated[Path | None, typer.Option("--config", help="Path to patchloop.yml.")] = None,
) -> None:
    """Check Python, Docker, Ollama and the configured model."""
    try:
        cfg = load_config(config)
    except ConfigError as exc:
        console.print(Text("FAIL config: ", style="red") + Text(str(exc)))
        raise typer.Exit(1) from exc
    failed = False
    for item in check_environment(cfg):
        mark = Text("OK   ", style="green") if item.ok else Text("FAIL ", style="red")
        console.print(mark + Text(f"{item.name}: {item.detail}"))
        if not item.ok:
            failed = True
            if item.hint:
                console.print(Text(f"     hint: {item.hint}"))
    raise typer.Exit(1 if failed else 0)


EXIT_ERROR = 2  # usage or environment problem (Typer uses 2 for bad arguments too)


def build_clients(config: Config) -> tuple[LLMClient, Any]:
    """The real model client and Docker client; tests replace this function."""
    return LiteLLMClient(config.llm), docker.from_env()


def _fail(message: str) -> typer.Exit:
    console.print(Text("error ", style="red") + Text(message))  # text, never markup
    return typer.Exit(EXIT_ERROR)


def _read_issue(issue: str | None, issue_file: Path | None) -> str | None:
    if issue is not None and issue_file is not None:
        raise _fail("use either --issue or --issue-file, not both")
    text = issue
    if issue_file is not None:
        try:
            text = issue_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise _fail(f"cannot read the issue file {issue_file}: {exc}") from exc
    if text is not None and not text.strip():
        raise _fail("the issue description is empty")
    return text.strip() if text is not None else None


def _is_inside(path: Path, project: Path) -> bool:
    """`path` is the project or lies in it; compared as directories on disk, since a
    case-insensitive filesystem (macOS) accepts another spelling of the same folder."""
    return any(
        candidate.exists() and candidate.samefile(project) for candidate in (path, *path.parents)
    )


def _summary(checks: list[CheckResult], baseline: int = 0) -> str:
    """One phrase per check. A second `tests` result is the generated test: the engine runs it
    after the project's checks."""
    parts = []
    seen_tests = False
    for check in checks:
        name = "generated test" if check.stage == "tests" and seen_tests else check.stage
        seen_tests = seen_tests or check.stage == "tests"
        if check.passed:
            parts.append(f"{name} ok")
        elif check.stage == "tests":
            parts.append(f"{name} {check.failing_tests or len(check.failures)} failing")
        else:
            parts.append(f"{name} failed")
        if check.stage == "lint" and baseline:
            parts[-1] += f" ({baseline} existing findings ignored)"
    return ", ".join(parts)


TESTER_LINES = {
    "basic_passed": "tester: basic generated tests pass",
    "no_test": "tester: no usable test could be generated",
}


def _tester_line(update: dict[str, Any]) -> str | None:
    outcome = update.get("tester_outcome")
    if outcome == "accepted":
        return f"tester: test accepted ({update['generated_test'].path})"
    if outcome == "no_test" and update.get("route") == "fix":
        return "tester: no usable test, going on without one"
    return TESTER_LINES.get(outcome)  # timeout: `finish` says why the run stops


def describe_step(node: str, update: dict[str, Any]) -> str | None:
    """One progress line for a finished graph node; None for nodes that say nothing new."""
    if node == "prepare":
        return "image ready"
    if node == "check_original":
        baseline = len(update.get("lint_baseline", []))
        return f"original code: {_summary(update['original'], baseline)}"
    if node == "tester":
        return _tester_line(update)
    if node == "fix":
        patch = update.get("new_patch")
        if patch is None:
            return "programmer: no usable answer"
        count = len(patch.files)
        return f"programmer: patch with {count} file{'' if count == 1 else 's'}"
    if node == "check":
        attempt = update["attempts"][-1]
        return f"attempt {attempt.index + 1}: {_summary(attempt.checks)}"
    if node == "decide" and "stop_reason" in update:
        return f"stopping: {update['stop_reason']}"
    return None


def _progress(node: str, update: dict[str, Any]) -> None:
    line = describe_step(node, update)
    if line:
        console.print(Text(f"  {line}"))


LABELS = {
    "fixed": "[green]fixed[/green]",
    "partially_fixed": "[yellow]partially fixed[/yellow] (partial: the best attempt, "
    "some checks still fail)",
    "not_fixed": "[red]not fixed[/red]",
    "no_bugs_found": "[green]no bugs found[/green]",
}


DIFF_STYLES = {"+": "green", "-": "red", "@": "cyan"}


def _diff_text(diff: str) -> Text:
    """The diff as plain coloured lines: no padding, so a copy from the terminal still applies."""
    text = Text()
    for line in diff.splitlines(keepends=True):
        header = line.startswith(("+++", "---", "diff --git"))
        text.append(line, style="bold" if header else DIFF_STYLES.get(line[:1], ""))
    return text


def _show(result: RunResult, run_id: str | None) -> None:
    console.print(f"\nStatus: {LABELS[result.status]}")
    console.print(Text(f"Stop reason: {result.stop_reason}, reliability: {result.reliability}"))
    if result.diff:
        console.print(_diff_text(result.diff), soft_wrap=True)
    if result.explanation:
        console.print(Panel(Text(result.explanation), title="Explanation"))
    test = result.generated_test
    if test is not None:
        body = Text(f"{test.content}\nFails on the original code with:\n{test.output}")
        console.print(Panel(body, title=f"Generated test {test.path} (not part of the fix)"))
    if run_id:
        console.print(f"Run {run_id}", soft_wrap=True)
    if run_id and result.diff:
        console.print("To put the fix on a branch (no commit):", soft_wrap=True)
        console.print(Text(f"  patchloop apply {run_id}"), soft_wrap=True)


def _run_with_clients(project: Path, config: Config, issue: str | None) -> RunResult:
    llm, docker_client = build_clients(config)
    console.print(Text(f"Fixing {project}"), soft_wrap=True)
    return run_fix(project, config, llm, docker_client, issue, on_step=_progress, on_leftover=_warn)


def _warn(message: str) -> None:
    console.print(Text("warning ", style="yellow") + Text(message))


def _fix_config(config: Path | None, project: Path) -> Config:
    """The user's config with the project's own keys; a record must never land in the project."""
    try:
        cfg = with_project(load_config(config), project)
    except ConfigError as exc:
        raise _fail(f"config: {exc}") from exc
    runs_dir = cfg.runs_dir.expanduser().resolve()
    if _is_inside(runs_dir, project):
        raise _fail(f"runs_dir {runs_dir} is inside the project: the project must stay untouched")
    return cfg


def _require_environment(cfg: Config) -> None:
    problems = [item for item in check_environment(cfg) if not item.ok]
    for item in problems:
        console.print(Text(f"FAIL {item.name}: {item.detail}"), style="red")
        if item.hint:
            console.print(Text(f"     hint: {item.hint}"))
    if problems:
        raise typer.Exit(EXIT_ERROR)


def _save(cfg: Config, project: Path, issue: str | None, result: RunResult) -> str:
    """Save the run record and return its id; on failure show the result first, then fail."""
    record = RunRecord(
        run_id=new_run_id(datetime.now()),
        project=str(project),
        model=cfg.llm.model,
        prompt_version=prompt_version(),
        issue=issue,
        result=result,
    )
    try:
        save_record(cfg.runs_dir, record)
    except RunRecordError as exc:
        _show(result, None)
        raise _fail(f"the run record was not saved: {exc}") from exc
    return record.run_id


@app.command()
def fix(
    project: Annotated[
        Path,
        typer.Argument(exists=True, file_okay=False, resolve_path=True, help="Project directory."),
    ],
    issue: Annotated[str | None, typer.Option("--issue", help="Bug description.")] = None,
    issue_file: Annotated[
        Path | None, typer.Option("--issue-file", help="File with the bug description.")
    ] = None,
    config: Annotated[Path | None, typer.Option("--config", help="Path to patchloop.yml.")] = None,
) -> None:
    """Find and fix a bug in PROJECT. The project itself is never modified."""
    text = _read_issue(issue, issue_file)
    cfg = _fix_config(config, project)
    _require_environment(cfg)
    try:
        result = _run_with_clients(project, cfg, text)
    except (RuntimeError, OSError, docker.errors.DockerException) as exc:
        raise _fail(str(exc)) from exc
    run_id = _save(cfg, project, text, result)
    _show(result, run_id)
    raise typer.Exit(0 if result.status in ("fixed", "no_bugs_found") else 1)


def _apply_stored(cfg: Config, run_id: str) -> tuple[RunRecord, list[str]]:
    record = load_record(cfg.runs_dir, run_id)
    return record, apply_record(record, cfg.git_timeout_s)


@app.command("apply")
def apply_run(
    run_id: Annotated[str, typer.Argument(help="Run id printed by `patchloop fix`.")],
    config: Annotated[Path | None, typer.Option("--config", help="Path to patchloop.yml.")] = None,
) -> None:
    """Put the stored fix of RUN_ID on the git branch patchloop/RUN_ID (no commit, no push)."""
    try:
        cfg = load_config(config)
    except ConfigError as exc:
        raise _fail(f"config: {exc}") from exc
    try:
        record, files = _apply_stored(cfg, run_id)
    except (RunRecordError, ApplyError) as exc:
        raise _fail(str(exc)) from exc
    if record.result.status == "partially_fixed":
        count = record.result.still_failing
        checks = "1 check still fails" if count == 1 else f"{count} checks still fail"
        console.print(Text("Warning", style="yellow") + Text(f": partial fix, {checks}."))
    console.print(Text(f"Branch patchloop/{run_id} has the fix, uncommitted:"), soft_wrap=True)
    for name in files:
        console.print(Text(f"  {name}"), soft_wrap=True)
    console.print("Review it with: git diff")


def main() -> None:
    app()
