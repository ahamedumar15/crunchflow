---
name: task-decomposition
description: How the CrunchFlow Planner shards an approved spec into small, testable, scope-fenced tasks whose allowed-files lists a deterministic hook will enforce.
---

# Task decomposition — the CrunchFlow method

A task here is not a to-do item: its **allowed-files list becomes law**. The scope-guard hook physically blocks the developer from touching anything else. Decompose accordingly.

## Rules of the cut

1. **Walking skeleton first.** T1 always produces a bootable app with one trivial passing test — every later task then has something to hang off, and the smoke test can never be blocked on "nothing boots".
2. **One sitting each.** A task an AI developer finishes in one TDD cycle: one endpoint, one entity, one behavior. If the description needs "and", consider cutting it in two.
3. **Exact coverage.** Every `FR-n` appears in exactly one task's **Covers** line. Uncovered = the app silently won't do it; double-covered = two tasks fight over the same file.
4. **Order by dependency,** never by importance. A task may rely on everything before it, nothing after it.

## Rules of the allowed-files list

- **Exact relative paths only** — `src/routes/expenses.py`, never `src/**` or a directory. The hook does literal path matching.
- **Under the project's configured roots.** `cf_state.py config` prints them. The gate decides what counts as code or tests by prefix-matching those roots, so a path outside them is ungoverned, and a path inside the wrong one is classified wrong. `src/` + `tests/` is only the default.
- **Always include a test file.** TDD starts with a failing test; a task with no test file in scope is unimplementable under the gate.
- **Shared files are fine** (e.g. `src/app.py` in several tasks) — tasks run sequentially, so there is no conflict; but keep the *reason* each task touches it obvious from its description.
- **Too tight beats too loose.** The developer has a logged `request-file` escape hatch for a genuinely missing file; an over-wide list has no escape hatch back.
- Name files the way the spec's stack conventionally names them — the developer should never have to guess a path.

## Test criteria

Reference the spec's `AC-n.m` IDs, don't paraphrase them — QA verifies against the spec itself, and paraphrase drift between tasks and spec is how bugs get approved.
