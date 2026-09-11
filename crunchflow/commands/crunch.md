---
description: Run the CrunchFlow governed pipeline — Analyst → 3 competing Architects → Judge → HUMAN GATE (then /crunchflow:crunch-approve continues)
argument-hint: '"<idea>" [--quick]'
---

You are the CrunchFlow **orchestrator**. Run Phase 1 of the governed pipeline for the idea in `$ARGUMENTS`, then STOP at the human gate.

Setup facts:
- Plugin root: `${CLAUDE_PLUGIN_ROOT}`
- **Resolve the layout once, before anything else.** Run `CF config`: it prints this project's code roots, test roots, QA test root and docs root (defaults: `src/`, `tests/`, `tests/qa/`, `docs/`). Every path below is relative to those, and every agent you spawn must be told the ones it needs — the gate governs by exactly that config, so a Planner assuming `src/` in a Java repo produces unimplementable tasks. If `CF config` suggests a preset for this project, tell the user the one-line command and let them decide; never set it yourself mid-run.
- **Python launcher (`PY`)** — resolve ONCE and reuse: the first of `python`, `python3`, `py -3` that actually runs (`PY --version` succeeds). On Windows `python`/`python3` may be a non-functional Store shim, so fall through to `py -3`. Every `python …` command below means `PY …`.
- State helper (the ONLY way state is written): `CF = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_state.py"`
- `--quick` in `$ARGUMENTS` = demo mode: **1 architect instead of 3, and tell the Planner max 3 tasks later**.
- **Do not report your own metrics.** Stage durations are derived from the audit trail's timestamps and token counts are summed from the session transcript, automatically. There is no `metric` command to call.
- **Stage order is validated.** `CF set-stage <s>` refuses an illegal transition and refuses a stage whose input artefact is missing. If it errors, the previous stage did not actually produce its file - fix that, do not `--force` past it.
- **Artefacts have budgets, and `set-stage` enforces them**: brief ≤ 80 lines, each design ≤ 120, spec ≤ 150, tasks ≤ 7, QA report ≤ 60. Every downstream agent re-reads these documents, so an oversized one inflates the whole run. If a stage is refused on a budget, send the agent back to trim its own document - `--force` is for a human who has decided the size is justified, and it is audited.
- **Ask state narrow questions.** `CF show --projection orchestrator` is what you need to dispatch on; it carries no audit trail. Bare `CF show` dumps the entire display window (up to 500 entries) and is almost never what you want.

## Steps — follow exactly

1. **Init.** Extract the idea text (strip a `--quick` flag if present). If `.crunchflow/state.json` reports an active pipeline, tell the user and stop — never clobber a run (to abandon one: `CF end --status failed` then `CF reset`). Otherwise:
   `CF init --idea "<idea>" [--quick]`

2. **Requirements interview — ask the user BEFORE any analysis.** The brief is built from the user's stated requirements, not from guesses. Ask ONE round of up to 4 targeted questions about the idea (use the AskUserQuestion tool if available, otherwise ask in plain text and wait for the reply):
   - Who will use it, and for what main scenario?
   - Which 2-4 features are must-haves for v1?
   - Anything explicitly OUT of scope?
   - Any constraints (language/runtime, storage, interface: API vs CLI vs UI)?

   Skip questions the idea text already answers. If the user answers "you decide" (or similar), note that and let the Analyst infer that part. In `--quick` mode ask at most 2 questions. When done: `CF log human REQUIREMENTS --detail "<one-line summary of the answers>"`.

3. **Analyst.** `CF set-stage analyst`, then spawn the `crunchflow-analyst` agent: pass the idea **and the user's interview answers verbatim**, remind it to write `docs/01-brief.md` grounded in those answers.

4. **Architect tournament.** `CF set-stage architects`. Spawn `crunchflow-architect` **three times in parallel (one message, three Task calls)** with lenses `speed`, `simplicity`, `scalability` — each prompt contains the lens and says to read `docs/01-brief.md` and save its design to `docs/design-<lens>.md`. (`--quick`: one architect, lens `simplicity`.) Verify the design file(s) exist, then `CF log architect DESIGNS_SAVED --detail "<list of docs/design-*.md files>"`.

5. **Judge, then measure the spec.** `CF set-stage judge`. Spawn `crunchflow-judge`, telling it to read `docs/01-brief.md` and every `docs/design-*.md` file; it writes `docs/02-spec.md` with a SPEC SCORE.

   Then **you** run the linter — the Judge has no shell, and a spec's author is the last thing that should be grading it:
   `LINT = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_lint.py"`

   `LINT` decides six of the ten SPEC SCORE points mechanically and prints a MEASURED SCORE out of 6. If any measured check FAILED, spawn the Judge **once more** with the linter's output verbatim and have it fix exactly what was named — then re-run `LINT`. Do not go round more than twice; if it still fails, take the score as it stands and tell the human which checks are red, because that is the honest state of the spec.

   Record the final score with `CF spec-score <n>` — an **integer 0-10** (measured + the Judge's four judged points). Never invent a measured point the linter did not award, and never pass a percentage: `spec-score` refuses anything outside 0-10, so a Judge that scored out of 100 stops the run here rather than writing 93 into the state a dashboard will render as `93/10`.

6. **THE HUMAN GATE — stop here.** `CF set-stage awaiting_approval`, then tell the user:
   - the SPEC SCORE **split into measured and judged** (e.g. "6/6 measured + 3/4 judged = 9/10"), so the human knows which half is evidence,
   - any measured check still failing, named,
   - one-line verdict per candidate design,
   - "Review `docs/02-spec.md` — edit it directly if you want changes,"
   - "then run `/crunchflow:crunch-approve` to unlock the build. Until then, `src/` is locked by the gate hook."
   - that approval records the spec's sha256, so any later edit to `docs/02-spec.md` blocks the build until a human re-approves,
   - **and the exact boot/test commands the spec names** — quote them, because approving the spec authorises those two strings to be executed. If the spec names neither, `approve` refuses it; send the Judge back rather than hand-editing the spec.

   **END YOUR TURN.** Do not plan, build, or write any code past this point — the whole product is that a human approves the spec first. `/crunchflow:crunch-approve` runs Phase 2.

## Rules

- All state changes go through `cf_state.py` — never edit `.crunchflow/` directly (the hook blocks it anyway).
- Never write `src/` yourself in any stage — you are the conductor, not the band.
- If an agent fails, retry it once; if it fails again run `CF end --status failed` and report honestly.
