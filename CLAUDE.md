# patchloop

Semester project (TUKE, two semesters): a multi-agent system (Programmer, Tester, Reviewer) that fixes bugs in Python projects, running on a local LLM via Ollama.

`docs/SPEC.md` is the source of truth for design. Do not change its "Zafixované rozhodnutia" table without explicit permission. `docs/DECISIONS.md` is the dated decision log; `PLAN.md` is the original plan, kept locally (gitignored, not in the repository); SPEC supersedes it, so do not keep the two in sync. All are in Slovak.

## In 30 seconds
Input: project path + optional bug description → copy into a no-network Docker sandbox → check (build, lint, tests) → Programmer writes a fix as whole files → apply to the copy → re-check → Reviewer → result (diff, explanation, run record in DB). Agents share a LangGraph state and never call each other. The original project is never modified; `patchloop apply` creates a git branch with the fix (no commit, no push).

## Scope
- Semester project, not a thesis: no research part, no ablation studies or benchmarks. A working, demonstrable system is what matters.
- `PLAN.md` is the global two-semester plan. Do not shrink it to fit the 5-week first handover.
- Architecture is language-agnostic (profiles + `patchloop.yml`); implementation and evaluation are Python only (Django, FastAPI).

## How we work
- Chat with the user in Ukrainian. Docs (`docs/`, `PLAN.md`) are in Slovak. Code, identifiers, comments and commit messages are in English.
- Small steps. Follow the order in SPEC §14. One step is one loop of the `spec-step` skill: read the spec, settle decisions, write the session prompt and get it approved, then failing test, code, checks, review, report.
- Session tasks live in `docs/prompts/NN-*.md` (English) and carry the scope, what is out of scope, and the tests that prove each sub-step; reports live in `docs/reports/NN-*.md` (Slovak, like the other docs). Read the current prompt before starting a session and do only its steps.
- Test first: write the failing test for a sub-step, see it fail for the right reason, then write the code.
- Passing tests is not the same as working: after a behavior change in `src/patchloop` run the `verify` skill against the real CLI.
- Review before the pull request: run the `branch-reviewer` subagent (read-only, fresh context, `model: opus`, checks the `invariants-check` list) on the branch, and again after fixing Critical or Important findings. A review holds only for the commit it names. All fixes of one pass go into one `fix: address review` commit, each with a test that failed first; skip taste.
- Comments on a pull request: fix them, then search the whole code base for the same mistake and fix every place (`spec-step`, "Comments on a pull request").
- Subagents run on a stronger model than the main session: pass `model: opus` when spawning one.
- A flaky test is never retried, slept around or skipped. If a check still fails after three rounds of fixes, stop and hand over.
- Before a step, tell the owner in plain Ukrainian what will be new for the user of the tool. Explain agent building (LangGraph, structured output, context) in plain words.
- A rule that a machine can check belongs in a hook, a permission or a guard test, not only in this file. When you add a rule, delete the one it makes obsolete.
- Create only the files that the current session prompt or SPEC asks for. Do not add extras (README, scripts, examples, extra config) on your own initiative; propose them first.
- If something in SPEC does not work in practice, do not work around it silently: stop and raise it as "Potrebné rozhodnutie" in the report.
- Any new dependency, library or architecture change goes through a decision first, then `docs/DECISIONS.md`.
- Update the docs in the same change that makes them true.
- At the end of a work session or when blocked, give a short report in the ZVIT shape (`report` skill): Hotovo / Čísla (measured only) / Odchýlky od SPEC / Potrebné rozhodnutie / Ďalej.
- Before the repository is shown publicly, service files (`CLAUDE.md`, `.claude/`, `docs/prompts/`) can be removed in a separate commit; they stay in git history.

## Commands
- Format: `uv run ruff format .`
- Lint: `uv run ruff check .`
- Unit tests (no Docker, no model): `uv run pytest -q`
- Docker tests (Docker running, base image pulled): `uv run pytest -m docker -q`
- Smoke test with a real model (Docker and Ollama running): `uv run pytest -m "docker and llm" -q`

## What enforces what
Hooks and permissions in `.claude/settings.json` run without being asked; the other lines in this file are guidance.
- `commit_gate.py` reads the `git` calls written directly in a Bash command and blocks: `git add` of anything but explicit paths or of `.env`; `git commit` with `--amend`, `-a`, `-o`, `-i` or paths; `git switch -f`; read commands that write files; and a commit while code is changed but unstaged, or while `ruff format --check`, `ruff check` or the unit tests fail. If it cannot parse a git command, it blocks it; stage and commit in plain separate commands.
- `format_python.py` runs `ruff format` on every edited Python file.
- `checks_before_stop.py` runs `ruff check` and the unit tests when code changed and returns a red result once.
- Permissions deny `git push` and `reset --hard`; merge, rebase, checkout and `uv add` ask first.
- Guard tests (`tests/guards/`): one simple statement per `try`, no bare stub functions, host processes only in `runs.py` and `environment.py`, contracts inherit the frozen base. Comments and docstrings are not restricted.
- CI (`.github/workflows/ci.yml`) runs format check, lint and unit tests on every pull request.
- The `branch-reviewer` subagent has no edit tools, and `reviewer_readonly.py` lets its Bash run only read-only git, ruff checks and pytest.

## Stack and dependencies
Python 3.12 (`.venv`, dependencies managed with `uv`: `pyproject.toml` + `uv.lock`), LangGraph, Pydantic, LiteLLM, Ollama, docker-py, SQLAlchemy 2 + Alembic + PostgreSQL (pgvector), Typer + Rich, tree-sitter. Dev: pytest, ruff. List is in SPEC §13; anything else needs a decision first.

## Code
- src-layout under `src/patchloop/`; structure in SPEC §13.
- Comments and docstrings are welcome where they explain why: the owner defends this project.
- A `try` block holds one simple statement (no `with`, `for`, `if`); put the guarded step in its own function. A function does one thing.
- Type hints everywhere. Contracts between agents are Pydantic models in `schemas.py` with `schema_version` (`frozen`, `extra="forbid"`).
- Limits, timeouts, image names and commands live in config (`patchloop.yml`, `configs/`), not in code.
- The model never decides control flow (limits, stopping, rollback): plain code in the graph does.
- Every loop has a stop condition (iteration limit, stagnation check, timeout). See SPEC §8.
- A generated test must fail on the original code before the fix, and the Tester never sees the fix.
- No silent fallbacks: a missing model, image or Docker is an error with a clear message.
- Tests (pytest) must not use a real LLM or the network; use a fake LLM client. Run `uv run ruff check .` and `uv run pytest -q` before saying work is done.
- The same rules as a checklist with red flags (P1-P12): `invariants-check` skill.

## Git
- Commit locally; never run `git push`: the user pushes, opens the pull request and merges.
- A few larger commits: one per finished chunk (2-3 sub-steps, a module together with its tests), only when `ruff` and `pytest` are green (docs-only commits excepted). After a series of commits show `git log --stat`.
- Messages are Conventional Commits in English (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `refactor:`), a one-line subject describing behavior, then a blank line and a `Co-Authored-By: <model name> <noreply@anthropic.com>` trailer naming the model that made the commit. Pull request descriptions carry no footer.
- Stage files by explicit path, never `git add .`; never stage `.env`.
- No `--amend`, `reset` or `rebase` on existing history unless the user asks. Work on a feature branch, not directly on `main`; do not create a branch unasked.

## Secrets and artifacts
- Secrets only in `.env` (gitignored); keep `.env.example` with empty values. The agent may read `.env` when the work needs it, but never prints secret values in the chat, logs, reports or commits.
- `.venv`, caches, run results and model weights stay out of git.

## Do not
- Do not run user or generated code outside the sandbox.
- Do not modify the user's original project in any code path except an explicit `patchloop apply`.
- Do not invent numbers in reports; write only what was measured.
