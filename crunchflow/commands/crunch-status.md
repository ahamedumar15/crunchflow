---
description: Show the CrunchFlow pipeline status — stage, tasks, QA loops, and the latest audit-trail entries
---

Report the current CrunchFlow pipeline state. Read-only: change nothing.

1. Run: `python "${CLAUDE_PLUGIN_ROOT}/scripts/cf_state.py" show`
   **If the state has a `governed` block**, this is a governed session, not a pipeline: report its
   intent, whether it is live, its scope, the writes allowed and denied so far, and the scope grants
   used — then stop. There are no stages, spec or tasks to report, and the next action is
   `/crunchflow:govern-end`.
   (Use whichever of `python`, `python3`, `py -3` actually runs — on Windows `python`/`python3` may be a non-functional Store shim, so fall through to `py -3`.)
   (If it reports no state file, say no pipeline has run in this project and suggest `/crunchflow:crunch "<idea>"`.)

2. Render the JSON as a compact status report:
   - **Pipeline:** idea, mode, active/ended, current stage as a progress line, e.g.
     `analyst ✅ → architects ✅ → judge ✅ → ⏸ HUMAN GATE ◀ you are here → planner → developer → qa → release`
   - **Spec:** score /10 and whether a human approved it.
   - **Tasks:** one line each — id, title, status, allowed files.
   - **QA heal loops:** n/3.
   - **Audit trail:** the last 10 entries as `time · actor · event · detail`, calling out any BLOCKED, ESCAPE_HATCH, REQUEST_FILE, or STAGE_FORCED events — those are the governance story. The full trail is `.crunchflow/audit.jsonl` (append-only); `state.json` holds only the last 500 for display.
   - **Measured timings:** run `cf_state.py timings` — durations derived from the audit trail, not self-reported.
   - **Token usage:** the `usage` block in the state JSON, summed from the session transcript (a `Stop` hook refreshes it).
   - **Spec integrity:** run `cf_state.py verify-spec` and report the result — if the approved spec no longer matches, say so loudly, because the build is blocked.

3. End with the single next action: `/crunchflow:crunch-approve` if the stage is `awaiting_approval`; "pipeline is mid-build, let it finish" if building; `/crunchflow:crunch "<idea>"` if idle/ended.
