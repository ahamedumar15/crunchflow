---
name: spec-writing
description: What a good CrunchFlow spec contains — the checklist Architects design against and the Judge lints against before a spec may reach the human gate.
---

# Spec writing — the CrunchFlow bar

A spec exists so that (1) a **human can approve it in two minutes** and (2) a **machine can verify the build against it**. Every rule below serves one of those two readers.

## The ten checks (the Judge scores 1 point each — SPEC SCORE /10)

1. Every requirement (`FR-n`) from the brief is covered by at least one acceptance criterion.
2. Every acceptance criterion is **measurable** — a script could decide pass/fail. "Returns HTTP 400 for a negative amount" ✅; "handles bad input gracefully" ❌.
3. Every requirement has at least one **edge-case** criterion (empty, negative, missing, wrong type, too long).
4. Every interface entry (endpoint/command/screen) lists its **error cases**, not just the happy path.
5. Data model fields carry **concrete types**.
6. The **boot command** is exact, copy-pasteable, and labelled — `- Boot: <cmd>` with the command in backticks.
7. The **test command** is exact, copy-pasteable, and labelled — `- Tests: <cmd>` with the command in backticks.
   These two are the only commands QA may execute: `approve` lifts them out of the spec, records them, shows them to the human, and **refuses a spec that names neither**. QA then runs the recorded strings rather than the file, so a spec edited after approval — or one that arrived with a cloned repo — cannot choose what gets executed.
8. The stack is **boring**: nothing an AI developer could stumble on for want of docs.
9. **Non-goals are restated** — scope is fenced against creep.
10. The whole spec is under ~150 lines — a human at a gate actually reads it.

## Writing habits

- IDs everywhere: `FR-n` for requirements, `AC-n.m` for criteria. Traceability (requirement → task → code → test) hangs off these IDs downstream — never renumber.
- One decision, not three options. A spec that says "either SQLite or Postgres" hasn't decided; the Judge must decide.
- Acceptance criteria are *behavior*, never implementation ("stores in a dict" is not a criterion).
- If two readers could reasonably disagree about what a sentence requires, rewrite it.
