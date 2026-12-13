---
name: spec-step
description: Work loop for patchloop. Use when starting or continuing a step of SPEC §14, when the user says "next step" or names one, when planning a session, for work outside the steps (fix, refactor, cleanup), and when the owner leaves comments on a pull request. Covers reading the spec, decisions first, the session prompt, test first, implementation rules, checks, independent review, local commits and the report.
argument-hint: "[step number from SPEC §14]"
---

# Implementing a step

Follow these phases in order. The step list is in `docs/SPEC.md` §14; the rules behind the loop are in `CLAUDE.md`. Phases 1-3 produce a plan and stop for the owner; code starts in phase 4.

Work outside the steps of §14 (a fix, a refactor, a cleanup) follows the same loop: phases 1-3 shrink to a short plan agreed in the chat, and phases 4-11 apply unchanged.

1. **Read.** Open the step in SPEC §14 and every section it relies on, the last report in `docs/reports/`, and the DECISIONS entries about the area. Check memory for decisions the owner confirmed but that are not in `docs/DECISIONS.md` yet.
2. **Decisions first.** List what the step needs decided before code (a new dependency, a contract change, a choice SPEC leaves open), each with a recommendation and the alternatives. Ask the owner, numbered, so each can be answered by number. For a new technology, read current best practice first, try it in a small spike, and record the rejected alternatives. Record the answers in `docs/DECISIONS.md` (next number, Slovak) before writing code. If SPEC is silent or wrong, stop and report "Potrebné rozhodnutie"; do not guess.
3. **Session prompt.** Write `docs/prompts/NN-<name>.md` in English: scope, what is out of scope, numbered sub-steps, and for each sub-step the tests that prove it (the acceptance criteria). Show it to the owner together with a short summary in Ukrainian of what will be new for the user of the tool, and wait for approval. Check `git branch --show-current`: work happens on a branch, never on `main`; a new branch is cut from a fresh `origin/main` (`git fetch origin` first) and only when the owner asks for it.
4. **Test first.** For each sub-step write the failing test in `tests/unit/` (fakes from `tests/support/`, no real LLM, no network), run it and see it fail for the right reason. A flaky test is never retried, slept around or skipped: find the cause, or delete it and say why. Tests that need Docker or a model go to `tests/docker/` or `tests/e2e/` with the `docker` / `llm` markers.
5. **Implement.** Smallest code that passes, within the rules of `CLAUDE.md` ("Code"). Create only the files the prompt names. Do not go beyond the step: a later step of §14 is out of scope even when it looks close.
6. **Check.** `uv run ruff format --check .`, `uv run ruff check .` and `uv run pytest -q`; with Docker running also `uv run pytest -m docker -q`. The commit gate hook runs the first three and blocks a red commit.
7. **Verify.** For a change to behavior in `src/patchloop`, run the `verify` skill against the real CLI. A run with a real model is reported as measured; the prompt is not tuned to make one example pass. A step that could not run is reported as not verified.
8. **Document.** A design choice made on the way goes to `docs/DECISIONS.md`; SPEC is edited only for factual changes, in the same change that makes them true, and never its "Zafixované rozhodnutia" table.
9. **Commit locally.** With `ruff` and `pytest` green, commit in a few larger groups: one per finished chunk of 2-3 sub-steps, module and its tests together, all fixes of one review pass in one `fix: address review` commit. Stage by explicit path. Conventional Commits message in English, ending with the `Co-Authored-By` trailer from `CLAUDE.md`. Never push, never amend or reset history.
10. **Review.** Run `git fetch origin`, then the `branch-reviewer` subagent, naming the step, the prompt file and the commit SHA. Fix each confirmed finding with a test that failed first; leave findings that are taste or belong to a later step, and say so. After fixing a Critical or Important finding run it again with the earlier findings listed; a pass with only Minor findings needs no repeat. A review of an older commit does not cover a newer one: say which commits are unreviewed.
11. **Report and hand over.** Write `docs/reports/NN-<name>.md` with the `report` skill, add a line to `docs/REPORT.md` if the first attempt was wrong somewhere, commit them, and show `git log --stat origin/main..HEAD`. The owner pushes, opens and merges the pull request; when the owner asks, write the title and add the description with `gh`.

## Comments on a pull request

1. Read every comment (`gh pr view`, `gh api` for line comments).
2. For each one, search the whole code base for the same mistake, not only the line named. List the places found.
3. Fix all of them, with a test or guard test that failed first where a machine can check it. One commit: `fix: address PR review`.
4. Run the reviewer on the fix commit. Draft the replies and post them when the owner asks.
5. A pattern that the owner caught and the reviewer missed in two pull requests goes into "Lessons from missed findings" in `invariants-check`.

If a check or verification still fails after three rounds of fixes, stop and say what you tried instead of looping.
