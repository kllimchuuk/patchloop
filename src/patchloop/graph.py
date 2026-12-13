"""The repair loop as a LangGraph (SPEC §3, §8, decision 25).

Nodes: prepare, check_original, tester, fix, apply, check, decide, finish. Every decision
(repeat, stop, roll back, accept a generated test) is plain code; the model only proposes. The
rules for comparing attempts and stopping are in `scoring.py`.

The state of every attempt is the original code plus ONE merged patch. Before each attempt the
workspace is reset to the original and the best attempt's patch is applied, so the Programmer
sees the best code so far with its remaining errors, and a worse attempt is simply never used
as a base (rollback). The Reviewer plugs in at the marked place (step 6).

A generated test lives in the state (`repro_test`), not in the project: it is written into the
workspace for the Programmer to read, removed for build and lint, and run on its own after the
project's checks. It never reaches the diff.
"""

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypedDict

from docker import DockerClient
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from patchloop.agents import programmer, tester
from patchloop.agents.programmer import HistoryEntry, propose_patch
from patchloop.agents.prompting import clip
from patchloop.agents.tester import PreviousTry, TesterMode, free_path, propose_test
from patchloop.checks import run_checks, run_test_file
from patchloop.config import Config
from patchloop.context.files import has_tests
from patchloop.llm.client import LLMClient
from patchloop.patching import PatchError, apply_patch, make_diff, patch_hash, restore_files
from patchloop.profiles.base import LanguageProfile, ProfileError, ProjectSetup
from patchloop.profiles.registry import detect_profile
from patchloop.sandbox import ensure_image, make_workspace, remove_workspace
from patchloop.schemas import Attempt, CheckResult, GeneratedTest, Patch, RunResult, StopReason
from patchloop.scoring import (
    LintKey,
    all_failures,
    drop_baseline,
    lint_key,
    passed,
    score,
    stop_reason,
)

SHOWN_LEFT = 10  # failures listed in the explanation of a partial fix
PROBLEM_CHARS = 300  # of one failure message, quoted back to the Tester
NODES_PER_ATTEMPT = 4  # fix, apply, check, decide
NODES_AROUND = 12  # prepare, check_original, tester, finish, with room to spare
REJECTED = {
    "passes": (
        "It passes on the current code, so it does not reproduce the bug. "
        "Make it fail because of the described bug."
    ),
    "broken": (
        "It fails for a reason that is not the bug (an import, syntax or setup error in the "
        "test itself): {detail}. Fix the test."
    ),
}
TesterOutcome = Literal["accepted", "basic_passed", "no_test", "timeout"]


def prompt_version() -> str:
    """Fingerprint of the agents' system prompts and Tester goals, stored with each run
    (SPEC §12). The user-message layout is not in it: change it together with a system prompt."""
    parts = [programmer.SYSTEM_PROMPT, tester.SYSTEM_PROMPT, *sorted(tester.GOALS.values())]
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:12]


class RunState(TypedDict, total=False):
    issue: str | None
    reliability: Literal["normal", "reduced"]
    original: list[CheckResult]
    lint_baseline: list[LintKey]  # lint findings of the original code, never failures
    attempts: list[Attempt]
    notes: list[HistoryEntry]  # one per attempt, same order
    best: int | None  # position in `attempts`; None = the original code is still the best
    best_files: dict[str, str]  # merged patch of the best attempt
    new_patch: Patch | None  # what the Programmer returned in the attempt in flight
    merged_files: dict[str, str]
    touched: list[str]  # every path any attempt wrote
    stop_reason: StopReason
    tester_mode: TesterMode
    tester_outcome: TesterOutcome  # what the tester node ended with, for the progress line
    repro_test: dict[str, str]  # path -> content of the accepted generated test (at most one)
    generated_test: GeneratedTest  # the same test with its output on the original code
    route: str
    result: RunResult


def _test_output(check: CheckResult) -> str:
    lines = [f"{f.file or '?'}:{f.line or '?'} {f.message}" for f in check.failures]
    return clip("\n".join(lines), PROBLEM_CHARS)


def _still_failing(checks: list[CheckResult]) -> str:
    lines = [f"- {f.file or '?'}:{f.line or '?'} {f.message}" for f in all_failures(checks)]
    more = len(lines) - SHOWN_LEFT
    lines = lines[:SHOWN_LEFT] + ([f"- ... and {more} more"] if more > 0 else [])
    return "\n\nStill failing:\n" + "\n".join(lines)


def _pending_patch(state: RunState) -> Patch:
    """The patch of the attempt in flight; the routing guarantees there is one."""
    patch = state.get("new_patch")
    if patch is None:
        raise RuntimeError("no patch in flight: the graph routed to apply or check without one")
    return patch


def _remove(path: Path) -> str | None:
    """None when `path` is gone, else what to tell the user."""
    try:
        remove_workspace(path)
    except OSError as exc:
        return f"temporary copy {path} was not removed ({exc}); delete it by hand"
    return None


@dataclass
class Engine:
    project: Path
    config: Config
    llm: LLMClient
    docker: DockerClient | None  # None only in tests, where the check functions are fakes
    profile: LanguageProfile | None = None  # None: detected from the project
    clock: Callable[[], float] = time.monotonic
    checks_fn: Callable[..., list[CheckResult]] = run_checks
    test_file_fn: Callable[..., CheckResult] = run_test_file
    image_fn: Callable[..., str] = ensure_image
    on_step: Callable[[str, RunState], None] | None = None  # (node, its state update), live
    on_leftover: Callable[[str], None] | None = None  # a temporary copy that could not be removed
    lang_profile: LanguageProfile = field(init=False)  # `profile` or the detected one
    # set by run()/prepare
    base: Path = field(init=False)
    work: Path = field(init=False)
    setup: ProjectSetup = field(init=False)
    image: str = field(init=False)
    deadline: float = field(init=False)

    def __post_init__(self) -> None:
        self.lang_profile = self.profile or detect_profile(self.project)

    # ---- nodes -------------------------------------------------------------------------------

    def prepare(self, state: RunState) -> RunState:
        self.setup = self.lang_profile.setup(self.project, self.config)
        sandbox = self.config.sandbox.model_copy(update={"base_image": self.setup.image})
        self.image = self.image_fn(self.docker, sandbox, self.setup.manifests, self.setup.install)
        return {}

    def _run_test_file(self, path: str, content: str) -> CheckResult:
        """Run one test file on the current workspace; the file is removed afterwards."""
        apply_patch(self.work, Patch(files={path: content}, explanation="generated test"))
        try:
            return self.test_file_fn(
                self.docker, self.config, self.lang_profile, self.setup, self.image, self.work, path
            )
        finally:
            restore_files(self.base, self.work, [path])  # never follows a link (decision 23)

    def _run_checks(
        self, repro: dict[str, str] | None = None, baseline: list[LintKey] | None = None
    ) -> list[CheckResult]:
        """The project's checks, then the generated test (only if the build passed)."""
        restore_files(self.base, self.work, list(repro or {}))  # not part of build or lint
        results = self.checks_fn(
            self.docker, self.config, self.lang_profile, self.setup, self.image, self.work
        )
        results = drop_baseline(results, baseline or [])
        if all(r.passed for r in results if r.stage == "build"):
            results += [self._run_test_file(path, text) for path, text in (repro or {}).items()]
        return results

    def check_original(self, state: RunState) -> RunState:
        raw = self._run_checks()
        # only parsed findings: an unparsed failure ("exit code 1") would match any later one
        baseline = [lint_key(f) for r in raw if r.stage == "lint" for f in r.failures if f.symbol]
        results = drop_baseline(raw, baseline)
        missing = self.lang_profile.missing_modules(results, self.work)
        if missing:  # an environment problem: the Programmer would only delete the import
            raise ProfileError(
                f"the project imports {', '.join(missing)}, which the image does not have: "
                "add it to the project's requirements or set `install` in patchloop.yml"
            )
        update: RunState = {"original": results, "lint_baseline": baseline}
        issue = state["issue"]
        if passed(results) and not issue and has_tests(self.work):
            update["result"] = RunResult(
                status="no_bugs_found",
                explanation="The build, the linter and the project's own tests all pass.",
            )
            update["route"] = "finish"
        elif self.clock() >= self.deadline:
            update["stop_reason"] = "timeout"
            update["route"] = "finish"
        elif passed(results):  # nothing fails yet: a generated test may show the bug (SPEC §9)
            update["tester_mode"] = "issue" if issue else "basic"
            update["route"] = "tester"
        else:
            update["route"] = "fix"
        return update

    def tester(self, state: RunState) -> RunState:
        """Get a test that fails on the original code, within `max_test_attempts` tries.

        With a bug description the test must fail (it reproduces the bug); without one the
        project has no tests, and the generated basic tests either pass (nothing found) or fail
        (a candidate bug). Either way the result is less reliable than with the project's tests.
        """
        mode = state["tester_mode"]
        path = free_path(self.work, self.lang_profile.generated_test_path)
        if path is None:  # nowhere safe to put the file
            return self._without_test(mode, basic_passed=False)
        previous: PreviousTry | None = None
        for _ in range(self.config.max_test_attempts):
            if self.clock() >= self.deadline:
                break
            outcome = self._tester_try(state, path, previous)
            if isinstance(outcome, PreviousTry):
                previous = outcome
                continue
            if outcome is None:
                break  # the workspace cannot hold the file (a link or a file in the way)
            check, content = outcome
            verdict = self.lang_profile.classify_test_run(check, path)
            if verdict == "passes" and mode == "basic":
                return self._without_test(mode, basic_passed=True)  # nothing found
            if verdict == "reproduces":
                return self._accepted_test(state, path, content, check)
            detail = clip(check.failures[0].message, PROBLEM_CHARS) if check.failures else ""
            previous = PreviousTry(content, REJECTED[verdict].format(detail=detail))
        return self._without_test(mode, basic_passed=False)

    def _tester_try(
        self, state: RunState, path: str, previous: PreviousTry | None
    ) -> tuple[CheckResult, str] | PreviousTry | None:
        """One Tester answer run on the original code: (its check, its text); a `PreviousTry`
        when the answer was unusable (the next prompt says why); None when it cannot be run."""
        outcome = propose_test(
            self.llm,
            self.work,
            self.config.loop,
            mode=state["tester_mode"],
            path=path,
            framework=self.lang_profile.test_framework,
            issue=state["issue"],
            previous=previous,
            language=self.config.language,
        )
        if outcome.plan is None:  # a spent attempt
            problem = f"It was not a valid test file: {clip(outcome.error or '', PROBLEM_CHARS)}"
            return PreviousTry(previous.content if previous else "", problem)
        content = outcome.plan.content
        try:
            check = self._run_test_file(path, content)
        except PatchError:
            return None
        return check, content

    def _accepted_test(
        self, state: RunState, path: str, content: str, check: CheckResult
    ) -> RunState:
        return {
            "repro_test": {path: content},
            "generated_test": GeneratedTest(path=path, content=content, output=_test_output(check)),
            "original": [*state["original"], check],
            "reliability": "normal" if state["tester_mode"] == "issue" else "reduced",
            "tester_outcome": "accepted",
            "route": "fix",
        }

    def _without_test(self, mode: TesterMode, basic_passed: bool) -> RunState:
        """No reproducing test: stop at the deadline, end a basic run, or fix from the issue."""
        if self.clock() >= self.deadline:
            return {"stop_reason": "timeout", "tester_outcome": "timeout", "route": "finish"}
        if mode == "basic":
            why = (
                "Basic generated tests pass."
                if basic_passed
                else "No usable test could be generated, so only the build and the linter ran."
            )
            result = RunResult(
                status="no_bugs_found",
                explanation=f"{why} The project has no tests of its own: reduced reliability.",
                reliability="reduced",
            )
            outcome: TesterOutcome = "basic_passed" if basic_passed else "no_test"
            return {"result": result, "tester_outcome": outcome, "route": "finish"}
        return {"tester_outcome": "no_test", "route": "fix"}  # on from the description, reduced

    def fix(self, state: RunState) -> RunState:
        attempts, notes = state["attempts"], state["notes"]
        best_files = state["best_files"]
        restore_files(self.base, self.work, state["touched"])
        repro = state["repro_test"]
        if repro:  # the Programmer reads the failing test; its edits are refused
            apply_patch(self.work, Patch(files=repro, explanation="generated test"))
        if best_files:
            apply_patch(self.work, Patch(files=best_files, explanation="best attempt so far"))
        best = state["best"]
        failures = all_failures(attempts[best].checks if best is not None else state["original"])
        # a refused answer stays in the history: the model must see why, or it repeats itself
        history = [
            note
            for note, attempt in zip(notes, attempts, strict=True)
            if attempt.checks or note.refused
        ]
        outcome = propose_patch(
            self.llm,
            self.work,
            failures,
            self.config.loop,
            issue=state["issue"],
            history=history,
            language=self.config.language,
            protected=list(repro),
            original=self.base,
            frozen=self.lang_profile.refuses_change,
        )
        if outcome.patch is None:  # a spent attempt: nothing to apply or check
            attempt = Attempt(index=len(attempts), patch_hash="")
            note = HistoryEntry(outcome.error or "no usable answer", [], refused=True)
            return {
                "attempts": [*attempts, attempt],
                "notes": [*notes, note],
                "new_patch": None,
                "route": "decide",
            }
        merged = {**best_files, **outcome.patch.files}
        return {"new_patch": outcome.patch, "merged_files": merged, "route": "apply"}

    def apply(self, state: RunState) -> RunState:
        patch = _pending_patch(state)
        apply_patch(self.work, patch)
        return {"touched": sorted({*state["touched"], *patch.files})}

    def check(self, state: RunState) -> RunState:
        patch, merged = _pending_patch(state), state["merged_files"]
        results = self._run_checks(state["repro_test"], state["lint_baseline"])
        attempts, notes = state["attempts"], state["notes"]
        attempt = Attempt(
            index=len(attempts),
            patch_hash=patch_hash(Patch(files=merged, explanation="")),
            checks=results,
        )
        note = HistoryEntry(patch.explanation, all_failures(results))
        best = state["best"]
        threshold = score(attempts[best].checks if best is not None else state["original"])
        update: RunState = {"attempts": [*attempts, attempt], "notes": [*notes, note]}
        if passed(results) or score(results) < threshold:
            update["best"] = len(attempts)
            update["best_files"] = merged
        return update

    def decide(self, state: RunState) -> RunState:
        past_deadline = self.clock() >= self.deadline
        reason = stop_reason(state["attempts"], self.config.max_attempts, past_deadline)
        if reason is None:
            return {"route": "fix"}
        return {"stop_reason": reason, "route": "finish"}

    def finish(self, state: RunState) -> RunState:
        if "result" in state:  # no_bugs_found
            return {}
        attempts, best = state["attempts"], state["best"]
        fixed = bool(attempts) and passed(attempts[-1].checks)
        diff, explanation, best_index, still_failing = "", "", None, 0
        if best is not None:
            restore_files(self.base, self.work, state["touched"])
            apply_patch(self.work, Patch(files=state["best_files"], explanation="best attempt"))
            diff = make_diff(self.base, self.work, state["touched"])
            best_index = attempts[best].index
            explanation = state["notes"][best].explanation
            if not fixed:
                still_failing = sum(not check.passed for check in attempts[best].checks)
                explanation += _still_failing(attempts[best].checks)
        status = "fixed" if fixed else "partially_fixed" if best is not None else "not_fixed"
        result = RunResult(
            status=status,
            best_attempt=best_index,
            diff=diff,
            explanation=explanation,
            stop_reason=state.get("stop_reason", "none"),
            reliability=state["reliability"],
            generated_test=state.get("generated_test"),
            still_failing=still_failing,
        )
        return {"result": result}

    # ---- wiring ------------------------------------------------------------------------------

    def build(self) -> CompiledStateGraph:
        graph = StateGraph(RunState)
        names = ("prepare", "check_original", "tester", "fix", "apply", "check", "decide", "finish")
        for name in names:
            graph.add_node(name, getattr(self, name))

        def route(state: RunState) -> str:
            return state["route"]

        graph.add_edge(START, "prepare")
        graph.add_edge("prepare", "check_original")
        graph.add_conditional_edges("check_original", route, ["tester", "fix", "finish"])
        graph.add_conditional_edges("tester", route, ["fix", "finish"])
        graph.add_conditional_edges("fix", route, ["apply", "decide"])
        graph.add_edge("apply", "check")
        graph.add_edge("check", "decide")
        graph.add_conditional_edges("decide", route, ["fix", "finish"])
        graph.add_edge("finish", END)
        return graph.compile()

    def _report(self, node: str, update: RunState) -> None:
        """Tell the caller a node finished. A broken display must not throw away the run."""
        if self.on_step is None:
            return
        try:
            self.on_step(node, update)
        except Exception:  # noqa: BLE001 - the callback is the caller's code (decision 31)
            pass

    def _initial_state(self, issue: str | None) -> RunState:
        return {
            "issue": issue,
            "reliability": "reduced" if issue else "normal",  # until a test reproduces it
            "attempts": [],
            "notes": [],
            "best": None,
            "best_files": {},
            "touched": [],
            "repro_test": {},
            "lint_baseline": [],
        }

    def _run_graph(self, issue: str | None) -> RunResult:
        self.deadline = self.clock() + self.config.loop.total_timeout_s
        state = self._initial_state(issue)
        limit = NODES_AROUND + NODES_PER_ATTEMPT * self.config.max_attempts
        stream = self.build().stream(
            self._initial_state(issue), {"recursion_limit": limit}, stream_mode="updates"
        )
        for chunk in stream:
            for node, update in chunk.items():
                state.update(update or {})
                self._report(node, update or {})
        return state["result"]

    def run(self, issue: str | None = None) -> RunResult:
        """One run. The original project is only read; both copies are removed at the end."""
        copy_env = self.config.sandbox.copy_env
        self.base = make_workspace(self.project, copy_env=copy_env)  # pristine snapshot
        try:
            self.work = make_workspace(self.project, copy_env=copy_env)
        except BaseException:
            remove_workspace(self.base)
            raise
        try:
            return self._run_graph(issue)
        finally:
            self._remove_copies()

    def _remove_copies(self) -> None:
        """Remove both copies. One that cannot be removed is reported to `on_leftover` and does
        not hide the result; without a callback it is an error, after both removals were tried."""
        left = [message for path in (self.work, self.base) if (message := _remove(path))]
        if left and self.on_leftover is None:
            raise RuntimeError("; ".join(left))
        for message in left:
            if self.on_leftover is not None:
                self.on_leftover(message)


def run_fix(
    project: Path,
    config: Config,
    llm: LLMClient,
    docker: DockerClient | None,
    issue: str | None = None,
    **overrides: Any,
) -> RunResult:
    return Engine(project, config, llm, docker, **overrides).run(issue)
