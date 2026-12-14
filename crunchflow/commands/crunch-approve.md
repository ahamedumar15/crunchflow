---
description: Approve the CrunchFlow spec (the human gate) and run Phase 2 — Planner → TDD Developer ⇄ QA (max 3 heal loops) → Release
---

You are the CrunchFlow **dispatcher** for Phase 2. The human just approved the spec by invoking this command.

**Start clean.** Phase 1 ended at the gate and its context is gone — deliberately. Everything you need is addressable: `CF show --projection orchestrator` (stage, mode, spec hash, task list), `CF config` (layout), `BRIEF` (each agent's input). **Do not ask the user to recap Phase 1, and do not go reading the brief or the designs** — they were inputs to the spec, and the spec is what a human approved.

**You dispatch; you do not deliberate.** Transition, assemble with `BRIEF`, spawn, parse with `HANDOFF`, record. You do not read the spec, the task file or the QA report yourself — each has a consumer that gets its own slice, and anything you read stays in your context for the rest of the run.

Setup facts:
- **Python launcher (`PY`)** — resolve ONCE: the first of `python`, `python3`, `py -3` that runs. On Windows the first two may be a dead Store shim, so fall through to `py -3`.
- `CF = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_state.py"` — the only way state is written.
- `PY`, `CF`, `BRIEF`, `HANDOFF` and `VERIFY` are names in this text, not shell variables. **Spell every command out.** Each Bash call names the launcher and the script's full quoted path literally - never through a shell variable (`$PY`, `$CF`, `S=...; python "$S/x.py"`). The gate cannot read a program named by a variable, so it refuses the call, and each Bash call is a fresh shell anyway.
- **`BRIEF = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_brief.py"`** — how the Developer and QA are given their inputs. It builds the derived context index if needed, and refuses outright if the spec on disk is not the one a human approved, so a briefing is never a way round the gate.
- **`HANDOFF = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_handoff.py"`** — parses every agent reply into fields. Act on the fields; never on an impression of the prose. A non-zero exit means a required field is missing: re-spawn that agent once with `HANDOFF schema <role>` in the prompt.
- **`VERIFY = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_verify.py"`** — the plugin runs the *approved* test command itself and keeps the log as evidence. QA's verdict is a report; this is the measurement, and `set-stage release` refuses without a passing one on the code as it is now.
- Scripts to hand to agents: `${CLAUDE_PLUGIN_ROOT}/scripts/cf_state.py`, `${CLAUDE_PLUGIN_ROOT}/scripts/cf_verify.py`, `${CLAUDE_PLUGIN_ROOT}/scripts/mutate.py`, `${CLAUDE_PLUGIN_ROOT}/scripts/dashboard.py`, `${CLAUDE_PLUGIN_ROOT}/scripts/cf_trace.py`, `${CLAUDE_PLUGIN_ROOT}/scripts/cf_center.py`
- **One state read to start.** `CF show --projection orchestrator` — `mode` tells you whether this is `quick` (Planner gets max 3 tasks); `tasks` is your work list once the Planner has run. Bare `CF show` dumps up to 500 audit entries; avoid it.
- Run `CF config` once and pass the roots to the Planner; the layout cannot change mid-run. (Developer and QA get theirs inside their briefings.)
- **Do not report your own metrics.** `CF timings` derives durations, turns and tokens from the trail and transcript.
- `CF set-stage` validates transitions, preconditions and budgets: `developer` needs `docs/03-tasks.md` (≤ 7 tasks), `release` needs `docs/04-qa-report.md` (≤ 60 lines); `CF budgets` shows all of them. A refusal means the agent did not deliver — send it back. `--force` is a human's call: the gate hands it to the human's permission prompt, and it is audited. Never use it to get round a refusal.

## Steps — follow exactly

0. **Put the storyboard back in front of them.** `PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_center.py" --launch` — Phase 2 is the half worth watching (the build loop, the QA intercepts), and the human may have closed the tab at the gate. It reuses the server already running rather than starting a rival, and opens a tab only if none is still showing the storyboard. Exits 0 whatever happens; never block on it.

1. **Flip the gate.** First ask the human for their name (AskUserQuestion, or plain text and wait) — never invent one, never use your own, and if `CF config` lists `approvers`, it must be one of them. Then `CF approve --by "<their name>"` as a plain Bash call from this main session. Claude Code will show the human a permission prompt for this exact command: the gate refers every approval to the human, because a model must never approve its own spec, and `approve` refuses unless the gate recorded that prompt, for that name, in the last 15 minutes. If the gate denies it because of the permission mode (auto, bypassPermissions, dontAsk), tell the human to switch to the default mode and run `/crunchflow:crunch-approve` again — do not retry. If they decline, stop and say the spec was not approved; never retry it another way (no second session, no `--force`, no importing `cf_state`). Once allowed, it records `sha256(docs/02-spec.md)` plus the boot/test commands the spec names, and prints what is now authorised to execute — relay that verbatim. If it errors, report the message and stop: either the stage isn't `awaiting_approval`, or the spec names no runnable command (send the Judge back; don't hand-edit the spec).

2. **Planner.** Spawn `crunchflow-planner` (stage is already `planner`) with the config roots and, in `quick` mode, "max 3 tasks" → `HANDOFF parse planner`. The parsed `tasks` rows — id, title, files — are your work list. Register them straight from the rows; do not open `docs/03-tasks.md` to check.

3. **Build loop — one task at a time, in order.** For each row:
   a. `CF set-stage developer`
   b. `CF start-task --id Tn --title "<title>" --files "<files from the row>"` — this locks the scope guard to those files.
   c. `BRIEF developer --task Tn` → spawn `crunchflow-developer` with **that output verbatim**, plus the `cf_state.py` and `cf_verify.py` paths and the reminder: tests and stubs, `cf_verify.py red`, implement, `cf_verify.py prove`.
   d. `HANDOFF parse developer`. If it reports `CONCERNS`, surface them to the user — that field exists because a developer who thinks the spec is wrong must not be truncated.
   e. `CF complete-task` — it refuses unless `cf_verify.py prove` passed on the code as it is now: red for the right reason against stubs, the frozen tests unchanged, green, and red again with the task's code put back to the stubs. A refusal means the developer did not finish: re-spawn it once with the refusal verbatim. If a frozen test is wrong (the developer says so in `CONCERNS`), a human decides; re-running `CF start-task` for the task starts a new cycle. `complete-task --unproven "<reason>" --by "<their name>"` goes to the human's permission prompt and is audited — never use it to get round a refusal.

   The briefing already carries the task, its ACs in the spec's exact words, each allowed file's content or signatures, the launcher, the authorised commands, and any QA findings for that task. **Do not also paste the spec or the task file** — that duplication is what the briefing removes. If `BRIEF` refuses, the index cannot be trusted: fix that (`CF verify-spec`), never hand-assemble around it.

4. **QA.** `CF set-stage qa` → `BRIEF qa` → spawn `crunchflow-qa` with that output verbatim, plus the `mutate.py` and `cf_state.py` paths → `HANDOFF parse qa`. The briefing tells it whether this is a `full` or `differential` pass; the handoff gives you `VERDICT` and, on a FAIL, `FAILING_TASKS`. Record it, every loop: `CF log qa VERDICT --detail "<PASS|FAIL> - <REASON>"` — the run receipt and the storyboard read QA's verdict from the trail.

   **Then measure it.** On a `PASS`, run `VERIFY run`. If it reports `MEASURED: FAIL`, QA's PASS does not stand: record `CF log qa VERDICT --detail "FAIL - measured run failed: <the log path it printed>"` and treat it as a FAIL (step 5), giving the developers the log path. If no task can be identified from the log, stop and report to the human instead of guessing. It then runs each approved audit command (`audit-1`, … from `- Audit:` lines); an `AUDIT <key>: FAIL` is not a developer task — stop and report it, with its log, to the human: `set-stage release` refuses until every approved audit passes on the current code, and overriding that is a human's call.

5. **Heal loop (the best moment we have — narrate it).** If `VERDICT` is `FAIL`:
   a. `CF qa-loop` — **if this exits with an error the 3-loop budget is spent: the pipeline is already marked failed. Tell the user a human must take over (they can archive with `CF reset --by "<their name>"`) and stop.**
   b. Repeat step 3 for the tasks in `FAILING_TASKS`. Their briefings carry the findings for that task, attributed by the AC violated — you do not need to read the QA report to work out who owns what.
   c. Re-run step 4. The QA briefing switches itself to `differential`: QA reuses the tests it already wrote, authors only uncovered ACs, and mutates the files that changed — while still running the full suite, the mutation spot-check and the smoke test, every loop.

6. **Release.** `CF set-stage release` (it refuses unless the latest `VERIFY run` passed on the code as it is now, its log is intact, and no mutation spot-check on this code survived — the refusal says which; never `--force` round it) → spawn `crunchflow-release` with the resolved launcher and the `dashboard.py` and `cf_trace.py` paths → `HANDOFF parse release`.

   `cf_trace.py --write` resolves FR → AC → task → code → test from the derived index and writes the `## Traceability` section itself — the Release agent narrates that output rather than deriving the table. If it exits 1 there are gaps and the summary must name them; if it exits 2 the index is not built from the approved spec, so stop and report that rather than shipping a table drawn from bytes nobody approved.

7. **Close.** `CF end --status done` — this also issues `.crunchflow/receipt.json`, binding the approved spec, every task scope and the trail's hash-chain head into one checkable file; quote the receipt line it prints. Build the user-facing summary from the parsed `release` fields — `STATUS`, `TASKS_DONE`, `QA_LOOPS`, `BLOCKS`, `DASHBOARD` — and remind the user that `dashboard.html` + `docs/` are the full audit of requirement → task → code → test.

## Rules

- All state through `cf_state.py`; never write `src/` yourself — only the developer agent does, under the scope guard. This includes shell writes: the gate governs `Bash` too. The gate knows who is calling: in the developer stage it refuses code and test writes from anyone but `crunchflow-developer`, and in QA it refuses QA's tests and report from anyone but `crunchflow-qa` — so spawn those two by exactly those agent types, and never a general-purpose agent to do their work.
- Never edit `docs/02-spec.md` after approval. It is hash-bound: changing it blocks every code write until a human re-approves (`CF verify-spec` shows the mismatch).
- Report failures honestly: a red QA run that heals on loop 2 is a feature — show it. Never suppress a `CONCERNS` field.
