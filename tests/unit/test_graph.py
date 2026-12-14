import pytest
from support.fake_completion import ScriptedCompletion
from support.fake_llm import FakeLLMClient
from support.projects import BUGGY_CALC, write_files

from patchloop.config import Config, LlmConfig
from patchloop.graph import Engine
from patchloop.llm.client import LiteLLMClient, LLMError
from patchloop.profiles.base import ProfileError
from patchloop.schemas import CheckResult, Failure, Patch, TestPlan

SOURCE = "pkg/calc.py"


def checks(n: int, tag: str = "x", build: bool = True) -> list[CheckResult]:
    """What the checks report for `n` failing tests; `tag` makes the failures distinguishable."""
    fails = [
        Failure(kind="test", file="tests/test_calc.py", line=i + 1, message=f"{tag}{i}")
        for i in range(n)
    ]
    return [
        CheckResult(stage="build", passed=build),
        CheckResult(stage="lint", passed=True),
        CheckResult(stage="tests", passed=n == 0, failures=fails, failing_tests=n),
    ]


class Harness:
    """A project whose check results depend only on the content of pkg/calc.py."""

    def __init__(
        self,
        tmp_path,
        rules,
        config=None,
        issue=None,
        answers=(),
        llm=None,
        test_file=None,
        with_tests=True,
    ):
        files = {"requirements.txt": "", SOURCE: "bug"}
        if with_tests:
            files["tests/test_calc.py"] = BUGGY_CALC["tests/test_calc.py"]
        self.project = write_files(tmp_path / "proj", files)
        self.rules, self.issue, self.time = rules, issue, 0.0
        self.test_file, self.seen_tests = test_file, []  # test_file(calc, test) -> CheckResult
        self.llm = llm or FakeLLMClient([self._patch(a) for a in answers])
        self.config = config or Config()
        self.engine = Engine(
            self.project,
            self.config,
            self.llm,
            docker=None,
            clock=lambda: self.time,
            checks_fn=self._checks,
            test_file_fn=self._run_test_file,
            image_fn=lambda *args: "img:1",
        )

    @staticmethod
    def _patch(content):
        if isinstance(content, TestPlan | Patch):
            return content
        return Patch(files={SOURCE: content}, explanation=f"wrote {content}")

    def _checks(self, docker, config, profile, setup, image, work):
        self.time += 60  # every check run takes a minute of fake time
        return self.rules[(work / SOURCE).read_text(encoding="utf-8")]

    def _run_test_file(self, docker, config, profile, setup, image, work, path):
        self.time += 60
        test = (work / path).read_text(encoding="utf-8")
        self.seen_tests.append((path, test))
        return self.test_file((work / SOURCE).read_text(encoding="utf-8"), test)

    def run(self):
        result = self.engine.run(self.issue)
        assert (self.project / SOURCE).read_text() == "bug"  # the original is never modified
        assert not self.engine.work.exists() and not self.engine.base.exists()
        return result


def test_fixed_on_the_first_attempt(tmp_path):
    h = Harness(tmp_path, {"bug": checks(2), "ok": checks(0)}, answers=["ok"])
    result = h.run()
    assert (result.status, result.stop_reason, result.best_attempt) == ("fixed", "success", 0)
    assert result.reliability == "normal"
    assert "-bug" in result.diff and "+ok" in result.diff
    assert result.explanation == "wrote ok"


def test_fixed_on_the_third_attempt_through_progress(tmp_path):
    rules = {"bug": checks(3), "v1": checks(2, "a"), "v2": checks(1, "b"), "ok": checks(0)}
    result = Harness(tmp_path, rules, answers=["v1", "v2", "ok"]).run()
    assert (result.status, result.best_attempt, result.stop_reason) == ("fixed", 2, "success")


def test_iteration_limit_returns_the_best_attempt_not_the_last(tmp_path):
    rules = {"bug": checks(3), "v1": checks(1, "a"), "v2": checks(5, "b")}
    h = Harness(tmp_path, rules, Config(max_attempts=2), answers=["v1", "v2"])
    result = h.run()
    assert (result.status, result.stop_reason) == ("partially_fixed", "iteration_limit")
    assert result.best_attempt == 0 and "+v1" in result.diff and "v2" not in result.diff
    assert "Still failing:\n- tests/test_calc.py:1 a0" in result.explanation


def test_next_attempt_builds_on_the_best_one_after_a_worse_attempt(tmp_path):
    rules = {"bug": checks(3), "v1": checks(1, "a"), "v2": checks(5, "b"), "ok": checks(0)}
    h = Harness(tmp_path, rules, answers=["v1", "v2", "ok"])
    result = h.run()
    assert (result.status, result.best_attempt) == ("fixed", 2)
    third = h.llm.calls[2][1]["content"]
    assert "### FILE pkg/calc.py (full)\nv1\n" in third  # rolled back to the best attempt's code
    assert "a0" in third and "b0" not in third.split("## Earlier attempts")[0]
    assert "wrote v2" in third  # but the failed attempt stays in the history


def test_a_worse_first_attempt_is_not_a_base_for_the_next(tmp_path):
    rules = {"bug": checks(1), "v1": checks(4, "a"), "ok": checks(0)}
    h = Harness(tmp_path, rules, answers=["v1", "ok"])
    assert h.run().status == "fixed"
    second = h.llm.calls[1][1]["content"]
    assert "### FILE pkg/calc.py (full)\nbug\n" in second  # original code, not v1


def test_stagnation_by_an_identical_patch(tmp_path):
    rules = {"bug": checks(1), "v1": checks(4, "a")}  # worse than the original, so never a base
    result = Harness(tmp_path, rules, answers=["v1", "v1"]).run()
    assert (result.status, result.stop_reason) == ("not_fixed", "stagnation")
    assert result.best_attempt is None and result.diff == ""


def test_stagnation_by_the_same_failures_again(tmp_path):
    rules = {"bug": checks(3), "v1": checks(2, "a"), "v2": checks(2, "a")}
    h = Harness(tmp_path, rules, answers=["v1", "v2", "never used"])
    result = h.run()
    assert (result.status, result.stop_reason, result.best_attempt) == (
        "partially_fixed",
        "stagnation",
        0,
    )
    assert len(h.llm.calls) == 2


def test_timeout_after_an_attempt(tmp_path):
    rules = {"bug": checks(3), "v1": checks(2, "a"), "v2": checks(1, "b")}
    config = Config(loop={"total_timeout_s": 100})
    result = Harness(tmp_path, rules, config, answers=["v1", "v2"]).run()
    assert (result.status, result.stop_reason) == ("partially_fixed", "timeout")
    assert result.best_attempt == 0


def test_no_bugs_found_without_calling_the_model(tmp_path):
    h = Harness(tmp_path, {"bug": checks(0)})
    result = h.run()
    assert (result.status, result.stop_reason) == ("no_bugs_found", "none")
    assert result.best_attempt is None
    assert h.llm.calls == []


def test_an_issue_with_passing_checks_and_no_reproducing_test_is_a_reduced_reliability_fix(
    tmp_path,
):
    rules = {"bug": checks(0), "ok": checks(0)}
    plan = TestPlan(content="def test_x(): pass\n", explanation="x")
    h = Harness(
        tmp_path,
        rules,
        Config(max_test_attempts=2),
        issue="add() is wrong",
        answers=[plan, plan, "ok"],
        test_file=lambda calc, test: checks(0)[2],  # the test passes on the original: no repro
    )
    result = h.run()
    assert (result.status, result.best_attempt, result.reliability) == ("fixed", 0, "reduced")
    prompt = h.llm.calls[2][1]["content"]
    assert "add() is wrong" in prompt and "### FILE pkg/calc.py (full)" in prompt


def _garbage_client():
    return LiteLLMClient(LlmConfig(), None, lambda **kwargs: "not json")


def test_unusable_answers_spend_attempts_without_crashing(tmp_path):
    h = Harness(tmp_path, {"bug": checks(2)}, Config(max_attempts=2), llm=_garbage_client())
    result = h.run()
    assert (result.status, result.stop_reason, result.best_attempt) == (
        "not_fixed",
        "iteration_limit",
        None,
    )


def test_a_patch_that_changes_nothing_is_a_spent_attempt(tmp_path):
    rules = {"bug": checks(2), "ok": checks(0)}
    h = Harness(tmp_path, rules, answers=["bug", "ok"])  # the first answer repeats the buggy code
    result = h.run()
    assert (result.status, result.best_attempt) == ("fixed", 1)


def test_an_unreachable_model_stops_the_run_and_cleans_up(tmp_path):
    def down(**kwargs):
        raise ConnectionError("down")

    h = Harness(tmp_path, {"bug": checks(2)}, llm=LiteLLMClient(LlmConfig(), None, down))
    with pytest.raises(LLMError):
        h.engine.run(None)
    assert not h.engine.work.exists() and not h.engine.base.exists()
    assert (h.project / SOURCE).read_text() == "bug"


def test_the_largest_attempt_limit_does_not_hit_the_graph_recursion_limit(tmp_path):
    rules = {"bug": checks(20)} | {f"v{i}": checks(20 - i, f"t{i}") for i in range(1, 11)}
    answers = [f"v{i}" for i in range(1, 11)]
    result = Harness(tmp_path, rules, Config(max_attempts=10), answers=answers).run()
    assert (result.status, result.stop_reason, result.best_attempt) == (
        "partially_fixed",
        "iteration_limit",
        9,
    )


def test_on_step_reports_every_node_with_its_state_update_in_order(tmp_path):
    h = Harness(tmp_path, {"bug": checks(2), "ok": checks(0)}, answers=["ok"])
    events = []
    h.engine.on_step = lambda node, update: events.append((node, update))
    h.run()
    assert [node for node, _ in events] == [
        "prepare",
        "check_original",
        "fix",
        "apply",
        "check",
        "decide",
        "finish",
    ]
    updates = dict(events)
    assert updates["check_original"]["original"][-1].failing_tests == 2
    assert updates["check"]["attempts"][-1].index == 0
    assert updates["finish"]["result"].status == "fixed"


def test_on_step_sees_a_result_set_before_finish(tmp_path):
    h = Harness(tmp_path, {"bug": checks(0)}, answers=[])
    events = []
    h.engine.on_step = lambda node, update: events.append(node)
    assert h.run().status == "no_bugs_found"
    assert events[-1] == "finish"


def test_a_failing_callback_does_not_break_the_run(tmp_path):
    def boom(node, update):
        raise RuntimeError("terminal gone")

    h = Harness(tmp_path, {"bug": checks(2), "ok": checks(0)}, answers=["ok"])
    h.engine.on_step = boom
    assert h.run().status == "fixed"


def test_a_run_that_finds_nothing_carries_no_generated_test(tmp_path):
    result = Harness(tmp_path, {"bug": checks(0)}, answers=[]).run()
    assert (result.status, result.generated_test) == ("no_bugs_found", None)


def test_a_patch_that_drops_the_final_newline_gets_it_back(tmp_path):
    h = Harness(tmp_path, {"bug\n": checks(1), "ok\n": checks(0)}, answers=["ok"])
    (h.project / SOURCE).write_text("bug\n", encoding="utf-8")
    result = h.engine.run(None)
    assert result.status == "fixed"
    assert "+ok\n" in result.diff and "No newline" not in result.diff


def test_a_patch_that_only_drops_the_final_newline_changes_nothing_so_it_is_never_fixed(tmp_path):
    plan = TestPlan(content="def test_x(): pass\n", explanation="x")
    h = Harness(
        tmp_path,
        {"bug\n": checks(0)},
        Config(max_attempts=1, max_test_attempts=1),
        issue="add() is wrong",
        answers=[plan, "bug"],  # the original text without its final newline
        test_file=lambda calc, test: checks(0)[2],
    )
    (h.project / SOURCE).write_text("bug\n", encoding="utf-8")
    result = h.engine.run(h.issue)
    assert (result.status, result.diff) == ("not_fixed", "")


def test_a_patch_path_below_an_existing_file_is_a_spent_attempt(tmp_path):
    nested = Patch(files={f"{SOURCE}/x.py": "x = 1\n"}, explanation="nested")
    h = Harness(tmp_path, {"bug": checks(2), "ok": checks(0)}, answers=[nested, "ok"])
    result = h.run()
    assert (result.status, result.best_attempt) == ("fixed", 1)
    assert f"{SOURCE}/x.py" in h.llm.calls[1][1]["content"]  # the refusal is in the history


def test_a_workspace_that_cannot_be_removed_keeps_the_result_and_is_reported(tmp_path, monkeypatch):
    import patchloop.graph as graph_module

    real_remove = graph_module.remove_workspace

    def stuck(path):
        if path == h.engine.work:
            raise PermissionError(f"cannot remove {path}")
        real_remove(path)

    h = Harness(tmp_path, {"bug": checks(2), "ok": checks(0)}, answers=["ok"])
    leftovers = []
    h.engine.on_leftover = leftovers.append
    monkeypatch.setattr(graph_module, "remove_workspace", stuck)
    assert h.engine.run(None).status == "fixed"
    assert not h.engine.base.exists()  # the other copy is still removed
    assert len(leftovers) == 1 and str(h.engine.work) in leftovers[0]
    real_remove(h.engine.work)


def _import_failure(module: str) -> list[CheckResult]:
    failure = Failure(
        kind="test",
        file="pkg/calc.py",
        line=1,
        message=f"ModuleNotFoundError: No module named '{module}'",
    )
    build, lint, _tests = checks(0)
    return [
        build,
        lint,
        CheckResult(stage="tests", passed=False, failures=[failure], failing_tests=1),
    ]


def test_a_third_party_module_missing_from_the_image_is_an_environment_error(tmp_path):
    h = Harness(tmp_path, {"bug": _import_failure("requests")})
    with pytest.raises(ProfileError, match="requests"):
        h.engine.run(None)
    assert h.llm.calls == []  # the Programmer never deletes an import to make it pass


def test_a_missing_module_of_the_project_itself_is_a_bug_to_fix(tmp_path):
    h = Harness(tmp_path, {"bug": _import_failure("pkg.helpers"), "ok": checks(0)}, answers=["ok"])
    assert h.run().status == "fixed"


def test_a_model_timeout_is_a_spent_attempt_not_the_end_of_the_run(tmp_path):
    answer = '{"files": {"pkg/calc.py": "ok"}, "explanation": "fixed"}'
    llm = LiteLLMClient(LlmConfig(), None, ScriptedCompletion([TimeoutError("slow"), answer]))
    result = Harness(tmp_path, {"bug": checks(1), "ok": checks(0)}, llm=llm).run()
    assert (result.status, result.best_attempt) == ("fixed", 1)


def test_the_result_counts_the_checks_that_still_fail(tmp_path):
    rules = {"bug": checks(3), "v1": checks(2, "a")}
    result = Harness(tmp_path, rules, Config(max_attempts=1), answers=["v1"]).run()
    assert (result.status, result.still_failing) == ("partially_fixed", 1)
