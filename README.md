# CrunchFlow 📡

**An installable Claude Code plugin that turns AI coding into a governed software team** — competing architects, a human approval gate, a TDD developer that *physically can't* touch out-of-scope files, and a QA that writes its own tests, sabotages the code to prove the tests work, and boots the real app. Enforced by deterministic hook scripts the AI cannot talk past.

![CrunchFlow — AI coding into a governed software team](crunchflow\assets\codecrunch-hero.png)

## Install

Requires Python 3 reachable as `python`, `python3`, or the Windows `py` launcher (the hook tries all three).

```
# straight from GitHub (once published):
/plugin marketplace add <your-github-username>/<repo>
# …or from a local clone (the repo root ships .claude-plugin/marketplace.json):
/plugin marketplace add <path to this repo>

/plugin install crunchflow@codecrunch
```

## Use

Plugin commands are namespaced by the plugin, so every command is `/crunchflow:…`:

```
/crunchflow:crunch "expense tracker API"         # full pipeline
/crunchflow:crunch "expense tracker API" --quick # demo mode: 1 architect, ≤3 tasks (~5 min)
/crunchflow:crunch-status                        # stage lights, tasks, audit trail
/crunchflow:crunch-approve                       # the human gate — nothing builds without it
```

## The pipeline

```
/crunchflow:crunch "idea"
  1. Analyst            -> docs/01-brief.md
  2. Architect ×3       -> compete (speed / simplicity / scalability)
     Judge              -> merges best -> docs/02-spec.md + SPEC SCORE
  3. HUMAN GATE         -> you review/edit, then /crunchflow:crunch-approve
  4. Planner            -> docs/03-tasks.md (tasks + test criteria + allowed files)
  5. Developer (TDD)    -> failing test first -> code until green
  6. QA (trusts nobody) -> own tests + mutation spot-check + smoke test
                           failures -> back to Developer (max 3 heal loops)
  7. Release            -> docs/04-qa-report.md + dashboard.html
```

## Why prompts aren't enough (and what is)

Prompts are suggestions; **hooks are physics**. `hooks/gate.py` runs before every `Write`/`Edit`/`MultiEdit`/`NotebookEdit` Claude attempts — the tools the agents author code with — and consults `.crunchflow/state.json`:

- **No approved spec → no `src/` writes.** Ask Claude to "just write the app quickly" and the hook blocks it — the hook, not the AI.
- **Scope guard:** during a task, the developer can write *only* that task's allowed files. A genuinely needed extra file goes through `request-file` — granted and logged, but **capped at 3 per task**; past that, a human must re-scope the task.
- **QA can't fix code.** An examiner who can edit the exam is not an examiner. The mutation sabotage runs through `mutate.py` (backup → flip one line → restore), outside Claude's editing tools entirely.
- **Escape hatch:** outside a pipeline, small edits are allowed but logged. Designed, not forgotten.
- **Everything is audited:** every ALLOW, DENY, approval, and scope extension lands in `state.json` and shows on the dashboard.
- **One state, no races:** all writers (cf_state.py *and* the gate's audit log) serialize through `.crunchflow/state.lock`, so the three parallel architects can't erase each other's updates.
- **Recovery is a command, not surgery:** a finished or failed run is archived with `cf_state.py reset` (`--force` to abandon a live one) — no hand-deleting state files.

**The honest boundary.** Two things are enforced by *discipline*, not the OS, and it's worth being straight about them. (1) The gate governs Claude's file-editing tools, not `Bash` — it doesn't parse shell redirects, so it can't stop a raw `echo > src/x`; the pipeline simply never authors code that way (agents write with `Write`/`Edit`). (2) `/crunchflow:crunch-approve` is the *workflow* gate: `cf_state.py approve` flips the approval flag and the orchestrator is instructed to stop and hand off to a human there — any actor that can run the script could flip it, so the human step is a flow the pipeline is built around, not a cryptographic lock. The genuine *physics* is the `src/`-lock-until-approved and the per-task scope guard on the editing tools — that's what no prompt can talk past.

## Test the governance layer

The enforcement code is itself under test — 37 tests covering every gate rule, the state machine, the request-file budget, the mutation round-trip, a parallel-writers regression, and gate-bypass hardening (UTF-8 BOM stdin, case-varied paths on case-insensitive filesystems):

```
cd crunchflow
python -m unittest discover -s tests -v     # or: py -3 -m unittest discover -s tests -v
```

## What's in the box

7 agent definitions (9 pipeline roles — the architect runs ×3), 3 commands, 2 skills (spec-writing, task-decomposition), 1 PreToolUse hook, 3 plain-Python scripts (`cf_state.py` single-writer state API, `mutate.py`, `dashboard.py`), and a stdlib-only test suite for the governance layer itself. Cheap models on analysis/reporting stages, strong models on design/code/verify — per-stage cost metrics on the dashboard. MIT licensed.

## Roadmap

Full mutation coverage (mutmut), parallel task developers, adapters for other AI coding tools (all logic is markdown + JSON + plain Python — nothing Claude-specific in the governance layer).
