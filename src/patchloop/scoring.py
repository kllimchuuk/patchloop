"""Plain rules of the repair loop: how attempts compare and when the loop stops (SPEC §8).

Pure functions over check results; the graph in `graph.py` calls them. Nothing here asks the
model: limits, stagnation and the choice of the best attempt are code (SPEC §12).
"""

from collections import Counter
from typing import Any

from patchloop.schemas import Attempt, CheckResult, Failure, StopReason

Score = tuple[int, int, int]
LintKey = tuple[str | None, str | None, str]  # file, rule, message: not the line, edits move it


def all_failures(checks: list[CheckResult]) -> list[Failure]:
    return [failure for check in checks for failure in check.failures]


def passed(checks: list[CheckResult]) -> bool:
    return bool(checks) and all(check.passed for check in checks)


def score(checks: list[CheckResult]) -> Score:
    """Lower is better. A failed build is worse than any failing tests: later stages never ran."""
    build_failed = any(c.stage == "build" and not c.passed for c in checks)
    return (
        int(build_failed),
        sum(len(c.failures) for c in checks),
        sum(c.failing_tests for c in checks),
    )


def signature(checks: list[CheckResult]) -> frozenset[tuple[Any, ...]]:
    """The set of failures, to tell whether an attempt changed anything that fails."""
    return frozenset((f.kind, f.file, f.line, f.message) for f in all_failures(checks))


def lint_key(failure: Failure) -> LintKey:
    return (failure.file, failure.symbol, failure.message)


def drop_baseline(results: list[CheckResult], baseline: list[LintKey]) -> list[CheckResult]:
    """Lint results without the findings the original code already had (decision 34).

    They are not the bug: a project that never ran ruff would otherwise send the Programmer after
    style findings and skip the Tester. Each known finding cancels one occurrence, so a second
    copy of the same finding added by a patch still counts.
    """
    known = Counter(baseline)
    filtered = []
    for result in results:
        if result.stage != "lint" or not known:
            filtered.append(result)
            continue
        left = []
        for failure in result.failures:
            key = lint_key(failure)
            if known[key] > 0:
                known[key] -= 1
            else:
                left.append(failure)
        filtered.append(result.model_copy(update={"failures": left, "passed": not left}))
    return filtered


def stop_reason(
    attempts: list[Attempt], max_attempts: int, past_deadline: bool
) -> StopReason | None:
    """Why the loop stops after the last attempt, or None to try again.

    Stagnation: the merged patch repeats an earlier one, or the failures are exactly those of the
    attempt before. A refused answer (no checks) counts towards the limit only.
    """
    last = attempts[-1]
    real = [a for a in attempts if a.checks]
    if passed(last.checks):
        return "success"  # the Reviewer (step 6) will approve here or send the run back
    if len(attempts) >= max_attempts:
        return "iteration_limit"
    repeated = len(real) >= 2 and (
        last.patch_hash in {a.patch_hash for a in real[:-1]}
        or signature(real[-1].checks) == signature(real[-2].checks)
    )
    if last.checks and repeated:
        return "stagnation"
    if past_deadline:
        return "timeout"
    return None
