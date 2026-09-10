# CrunchFlow 📡

[![CI](https://github.com/ahamedumar15/crunchflow/actions/workflows/ci.yml/badge.svg)](https://github.com/ahamedumar15/crunchflow/actions/workflows/ci.yml)
[![tests](https://img.shields.io/badge/governance%20tests-124-brightgreen)](crunchflow/tests)
[![python](https://img.shields.io/badge/python-3.9%20%E2%80%93%203.13-blue)](https://github.com/ahamedumar15/crunchflow/actions/workflows/ci.yml)
[![license](https://img.shields.io/badge/license-MIT-black)](LICENSE)
[![dependencies](https://img.shields.io/badge/dependencies-0-blueviolet)](crunchflow/scripts)

**An installable Claude Code plugin that turns AI coding into a governed software team** — competing architects, a human approval gate bound to the spec's sha256, a TDD developer that *physically can't* touch out-of-scope files, and a QA that writes its own tests, sabotages the code to prove the tests work, and boots the real app. Enforced by deterministic hook scripts the AI cannot talk past — including through a shell.

![CrunchFlow — AI coding into a governed software team](assets/codecrunch-hero.png)

## See it before you install it

**[→ Open the worked example](examples/expense-tracker/)** — a complete run: the
brief, three competing designs, the merged spec, the task plan with per-task file
scopes, the QA report, and a `dashboard.html` whose audit trail contains **eight
real gate denials**, including QA twice trying to shell its way into the code it
was grading.

## Install

Requires Python 3.9+ reachable as `python`, `python3`, or the Windows `py` launcher (the hook tries all three).

```
/plugin marketplace add ahamedumar15/crunchflow
/plugin install crunchflow@codecrunch
```

…or from a local clone (the repo root ships `.claude-plugin/marketplace.json`):

```
git clone https://github.com/ahamedumar15/crunchflow
/plugin marketplace add ./crunchflow
/plugin install crunchflow@codecrunch
```

## Quickstart — 60 seconds

```
/crunchflow:crunch "expense tracker API" --quick   # 1 architect, ≤3 tasks
```

1. It asks you up to two questions about what you actually want.
2. It writes `docs/01-brief.md`, a design, and `docs/02-spec.md` with a SPEC SCORE — then **stops**.
3. You read the spec (edit it if you like) and run `/crunchflow:crunch-approve`.
4. It builds test-first, QA tries to break it, and you get `dashboard.html`.

Want to watch the gate work? Before approving, ask Claude to "just write the app
quickly". The hook denies it — the hook, not the model.

```
/crunchflow:crunch "expense tracker API"     # full pipeline: 3 architects
/crunchflow:crunch-status                    # stage lights, tasks, audit trail
/crunchflow:crunch-approve                   # the human gate — nothing builds without it
/crunchflow:govern "<what you're doing>"     # governed session in an existing repo
/crunchflow:govern-end                       # close it and get the record
```

## Two ways to use it

**The pipeline** builds something new under a human approval gate — `/crunchflow:crunch`.

**A governed session** is for everything else: the repo you already have, a change
you already understand, worked on normally — with the same referee watching every
write and the same append-only trail recording it.

```
/crunchflow:govern "add rate limiting to the upload endpoint" --scope src/api,tests/api
  ... now just work. The gate denies writes outside that scope, and records every one.
/crunchflow:govern-end
  → files written 3 · writes denied 2 · scope grants 1/5 · 48,210 billed tokens
```

No analyst, no architect tournament, no spec — a session has no stages to be in, and
`cf_state.py` refuses the pipeline machinery while one is open. What it gives you is
the part that transfers to real work: **a scope you agree in advance**, and an
account afterwards of exactly what the AI changed and what it was stopped from
changing. A write that lands outside the scope is denied by the hook; the honest
escape is `request-file`, granted and logged, five times per session — past that the
scope was simply drawn wrong and it is a human's call to redraw it.

Leave `--scope` off and nothing is denied: you still get the complete audit trail,
which is the cheapest possible way to start.

## Works on your repo, not just on `src/`

The gate governs the paths this project actually uses. Check what it thinks:

```
python <plugin>/scripts/cf_state.py config          # print the governed layout
python <plugin>/scripts/cf_state.py config --detect # guess it from the repo
python <plugin>/scripts/cf_state.py config --preset java
python <plugin>/scripts/cf_state.py config --code-roots packages/api/src,packages/web/src                                           --test-roots packages/api/tests
```

Presets: `python` (the default — `src/`, `tests/`), `node` (`src`, `app`, `lib`,
`components` + `__tests__`), `java` (`src/main/java` + `src/test/java`), `go`
(`cmd`, `internal`, `pkg`). Anything else is spelled out root by root.

Nesting is handled by longest-prefix matching, which is what makes a Java tree
work: `src/main/java` is code, `src/test/java` is tests, and plain `src/` is
neither — a container, not a code root. Tests that live beside code (Go's
`_test.go`, co-located `*.spec.ts`) are simply governed *as code*, which is
correct: they are the developer's files, and QA still gets its own separate root.

Two properties worth noting. The config lives in `.crunchflow/config.json`, so
**rule 0 stops any agent editing it** — a model that could widen its own scope
would not be governed at all. And it **cannot change mid-run**: the boundary a
build starts under is the one it finishes under. Every dashboard shows the
layout its run was actually held to, so you can check rather than assume.

Prefixes only, never globs: a deny has to be explainable by reading one string.

## The pipeline

```
/crunchflow:crunch "idea"
  1. Analyst            -> docs/01-brief.md
  2. Architect ×3       -> compete (speed / simplicity / scalability)
     Judge              -> merges best -> docs/02-spec.md + SPEC SCORE
  3. HUMAN GATE         -> you review/edit, then /crunchflow:crunch-approve
                           (approval records sha256(docs/02-spec.md))
  4. Planner            -> docs/03-tasks.md (tasks + test criteria + allowed files)
  5. Developer (TDD)    -> failing test first -> code until green
  6. QA (trusts nobody) -> own tests + mutation spot-check + smoke test
                           failures -> back to Developer (max 3 heal loops)
  7. Release            -> docs/04-qa-report.md + dashboard.html
```

Stage order is not a suggestion in a prompt: `cf_state.py` holds a transition
table and refuses illegal edges, and each stage requires the previous stage's
artefact to exist on disk. You cannot reach the approval gate without a spec,
because there would be nothing to approve.

## Why prompts aren't enough (and what is)

Prompts are suggestions; **hooks are physics**. `hooks/gate.py` runs before every `Write`/`Edit`/`MultiEdit`/`NotebookEdit` **and before every `Bash` command**, and consults `.crunchflow/state.json`:

- **No approved spec → no code writes.** Ask Claude to "just write the app quickly" and the hook blocks it — the hook, not the AI.
- **Approval authorises specific commands.** `approve` lifts the boot and test commands out of the spec's `## How to run`, shows them to you as part of what you are approving, and records them — and it **refuses a spec that names neither**. QA and the developer then run those recorded strings via `cf_state.py commands`, never the file, so a spec edited after approval (or one that arrived with a repo you cloned) cannot choose what gets executed.
- **A gate that cannot judge does not shrug.** If the hook crashes mid-run it denies and logs `GATE_ERROR` rather than silently allowing an unevaluated write; if no Python interpreter can be found at all, the hook chain exits 2, which blocks the call. Outside a pipeline both cases fall open, because a bug in the governance layer must never stop you editing an unrelated project.
- **Approval is bound to bytes, not to a boolean.** `/crunchflow:crunch-approve` records `sha256(docs/02-spec.md)`. The spec freezes at that moment, and if the file changes afterwards by so much as a byte, every write to `src/` and `tests/` is denied until the approved bytes come back or a human re-approves. Check any time with `cf_state.py verify-spec`.
- **Scope guard:** during a task, the developer can write *only* that task's allowed files, wherever this project keeps its code. A genuinely needed extra file goes through `request-file` — granted and logged, but **capped at 3 per task**; past that, a human must re-scope the task.
- **QA can't fix code — not even from a shell.** An examiner who can edit the exam is not an examiner. The gate extracts the *write targets* of a shell command (redirects, `tee`, `sed -i`, `cp`/`mv`, `rm`, `dd of=`, `patch`, `git apply`, inline `python -c` that opens a file for writing) and runs each one through the same rules. The mutation sabotage runs through `mutate.py`, outside Claude's editing tools entirely.
- **Escape hatch:** outside a pipeline or session, small edits are allowed but logged. Designed, not forgotten.
- **Everything is audited, permanently.** Every ALLOW, DENY, approval, and scope extension appends to `.crunchflow/audit.jsonl` — append-only, never truncated, archived beside the state it explains when a run is reset. (`state.json` keeps the last 500 for display; a cache may be truncated, a trail may not.)
- **One state, no races:** every mutation goes through `cf_state.py` under `.crunchflow/state.lock`, so the three parallel architects can't erase each other's updates. Audit appends need no lock at all — `O_APPEND` plus one write — so the trail costs O(1) per event instead of rewriting the state file.
- **Recovery is a command, not surgery:** a finished or failed run is archived with `cf_state.py reset` (`--force` to abandon a live one). A stuck run is unstuck with `set-stage --force`, which is audited as `STAGE_FORCED` — no hand-deleting state files.
- **The numbers on the dashboard are measured.** Stage durations are derived from the audit trail's own timestamps; token counts are summed from the harness transcript by `cf_state.py usage` (wired to a `Stop` hook). Nothing on that page is a figure a model reported about itself.

**The honest boundary** — set out in full, with the failures we have already had, in **[THREAT_MODEL.md](THREAT_MODEL.md)**. Two limits are worth stating here. (1) **Bash governance is defence in depth, not containment.** A shell is an open-ended language: the gate parses the constructs that actually write files, and it denies the obvious bypass — `echo "fixed" > src/app.py` from an actor that may not write `src/app.py` — but it does not track `cd`, so `cd elsewhere && …` moves the goalposts, and a determined author will always find a construct the parser doesn't model. What changed is that the bypass is no longer *free*. (2) **`/crunchflow:crunch-approve` is the workflow gate.** `cf_state.py approve` flips the approval flag, hash-binds the spec and records the commands it authorises; any actor that can run the script could flip it, so the human step is a flow the pipeline is built around, not a cryptographic lock. And a human who approves a spec without reading its `How to run` section has authorised whatever it says — `approve` prints both commands back to you for exactly that reason. The genuine *physics* is the code-lock-until-approved, the spec-hash binding, and the per-task scope guard on the write paths — that is what no prompt can talk past.

## Test the governance layer

The enforcement code is itself under test — **124 tests** covering every gate rule, the state machine's legal transitions and artefact preconditions, the spec-hash binding (tamper → denied → restore → allowed), Bash write-target governance (including QA's seven ways of trying to reach `src/`, eight ordinary commands that must *not* trip it, and every rule re-checked with the hook running from a different working directory), configurable code/test roots (the same rules driven against a Java layout, longest-prefix classification, a config that cannot move mid-run), governed sessions (scope enforcement through both the file tools and the shell, the pipeline machinery refused mid-session, an unrestricted session that denies nothing but records everything), the request-file budget, path-traversal refusal, the mutation round-trip and its crash window, transcript-derived usage, a parallel-writers regression, gate-bypass hardening (UTF-8 BOM stdin, case-varied paths on case-insensitive filesystems), and the lint rules CI enforces, checked offline with nothing but the stdlib so a zero-dependency project can still catch them before pushing:

```
cd crunchflow
python -m unittest discover -s tests -v     # or: py -3 -m unittest discover -s tests -v
```

CI runs the whole suite on **Ubuntu, Windows and macOS × Python 3.9–3.13** — the gate has real platform-specific logic (case-folded path comparison, a Windows `PermissionError` retry, the `py -3` launcher fallback), so that matrix is what makes those claims provable rather than merely asserted.

## What's in the box

7 agent definitions (9 pipeline roles — the architect runs ×3), 5 commands, 2 skills (spec-writing, task-decomposition), 2 `PreToolUse` hook matchers plus a `Stop` hook, 4 plain-Python scripts (`cf_state.py` single-writer state API, `cf_common.py` shared helpers, `mutate.py`, `dashboard.py`), and a stdlib-only test suite for the governance layer itself. **Zero dependencies, no network calls, no telemetry** — you can audit the whole governance layer in twenty minutes. Cheap models on analysis/reporting stages, strong models on design/code/verify — measured per-stage timing and real token counts on the dashboard. MIT licensed.

## Roadmap

Full mutation coverage (mutmut), parallel task developers scheduled off the per-task `allowed_files` conflict graph, signed provenance attestations (which model wrote which line, against which approved requirement), and adapters for other AI coding tools (all logic is markdown + JSON + plain Python — nothing Claude-specific in the governance layer).
