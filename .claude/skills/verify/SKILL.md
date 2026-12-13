---
name: verify
description: Runs the real patchloop CLI end to end (check, fix, apply) on a throw-away buggy project with Docker and a local model. Use after the checks pass and before committing any change to behavior in src/patchloop, and whenever asked to confirm a change works for real and not only in tests. Not needed for docs-only or test-only changes.
---

# Verify the running tool

Tests can pass while the tool is broken: the unit tests replace the model and Docker with fakes. This skill uses `patchloop` like a user.

1. **Docker** must answer (`docker info`). **Ollama** must run with the model from the config (`curl -s http://localhost:11434/api/tags`); otherwise start `ollama serve` in the background, logging to a file in the scratchpad, and stop it afterwards.
2. **Drive.** `uv run python .claude/skills/verify/smoke.py`. It creates a throw-away git project with a one-line bug, runs `patchloop check`, `patchloop fix` and `patchloop apply`, and checks that `fix` left the original untouched and `apply` made a branch with no commit.
3. **Mode with a description.** If the change touches the Tester or `graph.py`, run it again with `--issue "add(1, 2) returns -1 instead of 3"`: the project's own test then passes, so the Tester has to reproduce the bug.
4. **Report** every line under "Čísla": the model, the run status, the number of runs. One run is not a statistic. A model that did not fix the bug is a result, not a reason to tune the prompt; a `FAIL:` line is a defect or an environment problem. A step that could not run is "neoverené", never passed.

If verification still fails after three rounds of fixes, stop and hand over to the owner with what you tried.
