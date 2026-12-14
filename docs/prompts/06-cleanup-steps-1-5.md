# Session 06: cleanup of steps 1-5

Source: the analysis of 2026-12-13 (findings 1-33) and decision 34. Branch `refactor/steps-1-5-cleanup`.

## Scope

Fix the confirmed defects, change the behaviour that gives dishonest results on real projects, and refactor without changing behaviour. Every behaviour change starts with a test that fails first.

## Out of scope

Step 6 (Reviewer), step 7 (database, answer cache, `runs`, `report`), poetry and `requirements/` directory support, junit XML parsing, LangGraph retry policies, token accounting, the elided-code check (research N7). `README.md` (untracked, owner's file).

## Sub-steps and the tests that prove them

### A. Defects

1. A patch that only drops the final newline is a spent attempt ("changes nothing"), so `fixed` never comes with an empty diff. Test: graph run with an issue, no reproducing test and such an answer ends without `fixed`.
2. A patch path below an existing file (`pkg/calc.py/x.py`) is refused before anything is written; the run goes on. Tests: `read_text`/`apply_patch` raise `PatchError`; graph run spends the attempt.
3. Workspaces are removed even when the sandbox made read-only directories; a copy that still cannot be removed does not hide the result and is reported. Tests: `remove_workspace` on a 0o555 directory; engine returns the result and names the leftover.
4. `make_workspace` removes its temp directory when the copy fails. Test: unreadable file in the project, nothing left.
5. A failure whose innermost frame is outside the workspace gets the line of the last frame inside it, never a foreign line with the test file. Test: parser on real pytest output with a `json` frame.
6. `runs_dir` inside the project is refused also when the letter case differs. Test: same directory spelled differently (case-insensitive filesystem only).
7. `Patch` refuses `.git` in any letter case. Test: `.Git/config`.
8. Manifests are not read through a symlink anywhere in the path. Test: `-r conf/x.txt` with `conf` a link outside.
9. `.envrc`, `.netrc`, `.pypirc` and `*.env` stay out of the sandbox unless `copy_env`. Test: ignore function.

### B. Behaviour (decision 34)

10. Lint findings of the original code are a baseline: not failures, not shown to the Programmer; the Tester runs when only baseline lint fails. Tests: graph run with baseline lint and an issue calls the Tester; a new lint finding still fails.
11. A `No module named 'x'` in the original checks for a module that is not part of the project ends the run with an environment error; `-c` includes are copied. Tests: profile function, graph run raises, manifests contain the constraints file.
12. A patch that edits an existing test file or adds/changes test or lint configuration is refused. Tests: programmer refuses each kind; a new ordinary test file and a source file are accepted.
13. The default test command has no `-x`; the generated test keeps it. Test: profile setup.
14. `<project>/patchloop.yml` may set only project keys and is read from the project; the current directory is no longer searched; `--config` wins. Tests: config loading and merge, forbidden key error, CLI uses the project file.
15. An LLM timeout is a spent attempt; a refused connection still ends the run. Test: client raises the attempt-level error; graph run continues.
16. The run record stores the model and a prompt fingerprint; `SCHEMA_VERSION` 3. Tests: record fields, fingerprint changes with a prompt.
17. Tool versions in the image come from `tool_versions`. Test: install command.

### C. Refactoring (no behaviour change; existing tests stay green)

18. Duplicates: one `clip`, one `read_or_none`, `StopReason` from `schemas.py`, one `MB`, one `WORKDIR`, distinct names for the container and Python environments.
19. `code_section` and `clip` in `agents/prompting.py`; `FakeLLMClient` in `tests/support/fake_llm.py`; the `workspace()` context manager in `tests/support/`.
20. `environment.run_checks` renamed `check_environment`.
21. Long functions split: `Engine.tester`, `cli.fix`, `runs.apply_record`; scoring and stop rules in `scoring.py`.
22. The tester progress line comes from a `tester_outcome` field, not from parsing the explanation.
23. Type hints: Docker client type, return types, typed `git` callable.
24. Environment check timeouts in config (`check_timeout_s`); the Docker check uses docker-py (finding 32).
25. No runtime `assert`s in `graph.py`.

### D. Docs and small items

26. SPEC §8 limits match the config. 27. `apply` warns with the number of failing checks (`RunResult.still_failing`). 28. `.env.example` lists no unused variable. 31. Progress names the generated test. 33. The diff is printed without padding.

## Checks

`uv run ruff format --check .`, `uv run ruff check .`, `uv run pytest -q`, `uv run pytest -m docker -q`, then the `verify` skill in both modes and `branch-reviewer`.
