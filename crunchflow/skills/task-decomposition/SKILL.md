---
name: task-decomposition
description: Why CrunchFlow tasks are cut the way they are — the reasoning behind the Planner's rules, for anyone reviewing or hand-editing docs/03-tasks.md.
---

# Task decomposition — the CrunchFlow method

A task here is not a to-do item: its **allowed-files list becomes law**. A deterministic hook physically blocks the developer from writing anything else, and the list is locked the moment `start-task` runs.

## Where the rules live

The Planner's operating rules are **not restated here**, on purpose — they live in `agents/planner.md`, which is the prompt that actually runs: the task format, the 3-7 task range, exact-coverage of every `FR-n`, dependency ordering, the allowed-files constraints, and the file-affinity tiebreaker. Several of them are enforced rather than advised:

- `set-stage developer` counts `## Tn:` blocks and **refuses more than seven**.
- The gate matches allowed files by literal path, so a glob or a directory governs nothing.
- `cf_index.py` measures the plan's file overlap afterwards, and `cf_trace.py` reports any tasks sharing an identical scope.

A rule copied into two files is two rules as soon as one is edited. This document explains *why* the cuts are made that way; `planner.md` is what is followed.

## Why the cuts land where they do

**The walking skeleton is first because the smoke test needs somewhere to stand.** QA boots the real app and makes one real request. If nothing boots until task four, the first three tasks cannot be smoke-tested at all, and a failure in any of them surfaces late and unattributed.

**A task is one TDD cycle because the cycle is the unit of evidence.** One failing test, then code until green. A task holding two behaviours produces a red suite that does not tell you which half is wrong, and it stretches the window in which the developer is editing under a scope guard it cannot widen.

**Exact coverage matters in both directions.** An uncovered `FR-n` means the app silently will not do something a human approved. A doubly-covered one means two tasks racing over the same file, and `cf_trace.py` reports it as a traceability gap rather than letting it pass.

**Too tight beats too loose.** A developer that genuinely needs another file has a logged escape hatch — `cf_state.py request-file <path> --reason "..."`, granted up to three times per task and recorded in the audit trail. An over-wide allowed-files list has no escape hatch back: nothing narrows it mid-task, and every extra path is a file the briefing may inline in full.

**Shared files are legitimate but not free.** Tasks run sequentially, so two tasks touching `src/app.py` never conflict. But each developer is a fresh context that reads that file cold, and the second one reads whatever the first left in it — so overlap is a cost paid in every later task, which is why the Planner treats it as a tiebreaker between otherwise-equal plans and never as something to optimise against granularity.

## Naming

Name files the way the spec's stack conventionally names them. The developer is told its allowed files and cannot create others without a logged grant, so a path it would not have guessed is a path it has to spend a grant to reach.
