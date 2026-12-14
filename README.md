# CrunchFlow 📡

[![CI](https://github.com/ahamedumar15/crunchflow/actions/workflows/ci.yml/badge.svg)](https://github.com/ahamedumar15/crunchflow/actions/workflows/ci.yml)
[![tests](https://img.shields.io/badge/governance%20tests-939-brightgreen)](crunchflow/tests)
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
/crunchflow:crunch-approve                   # the human gate — asks your name; nothing builds without it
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
                           each briefed with the requirement slice; designs are
                           a delta over the brief, not a restatement of it
     Judge              -> merges best -> docs/02-spec.md
     cf_lint.py         -> measures 6 of the 10 SPEC SCORE points
  3. HUMAN GATE         -> you review/edit, then /crunchflow:crunch-approve
                           (approval records sha256(docs/02-spec.md))
  4. Planner            -> docs/03-tasks.md (tasks + test criteria + allowed files)
  5. Developer (TDD)    -> tests + stubs -> cf_verify.py red -> code until green
                           -> cf_verify.py prove (complete-task needs it)
                           briefed with its ACs verbatim + its files' contents
  6. QA (trusts nobody) -> own tests + mutation spot-check + smoke test
                           failures -> back to Developer (max 3 heal loops)
  7. cf_trace.py        -> FR -> AC -> task -> code -> test, resolved mechanically
     Release            -> narrates it -> docs/04-qa-report.md + dashboard.html
```

Stage order is not a suggestion in a prompt: `cf_state.py` holds a transition
table and refuses illegal edges, and each stage requires the previous stage's
artefact to exist on disk — and to be **inside its budget** (brief ≤ 80 lines,
each design ≤ 120, spec ≤ 150, ≤ 7 tasks, QA report ≤ 60). You cannot reach the
approval gate without a spec, because there would be nothing to approve; you
cannot reach it with a 400-line spec either, because nobody reads those.

**Half the SPEC SCORE is measured, not self-reported.** `cf_lint.py` decides
six of the ten checks mechanically — FR/AC coverage in both directions, an
edge-case criterion per requirement, the boot and test commands, non-goals
restated, the line budget. The Judge scores the four that need judgement and is
told it may not award a measured point. The number you see at the gate comes
back split, so you know which half is evidence:
`6/6 measured + 3/4 judged = 9/10`.

Non-functional requirements are optional and checked alongside: `NFR-n`, with
criteria `AC-Nn.m` that each end `Measured by: benchmark | automated scan |
manual`. The linter fails an NFR with no criterion and a criterion with no
method; it is not a SPEC SCORE point, and a spec without NFRs lints exactly as
before. NFR criteria are not yet traced to tasks and tests the way FR criteria
are - they are measured by the method they name.

When the brief describes accounts, credentials or personal data, the spec also
needs a `## Security & privacy` section with acceptance criteria, or the lint
fails. Any `- Audit: <cmd>` under How to run (a dependency audit, a secret
scan) is approved with boot and test; `cf_verify.py run` runs and records it,
and release needs it to pass.

## Watch it live

The Release stage writes `storyboard.html` — the run as a single vertical build
journey. An idea moves down the spine through the Analyst, three competing
Architects, the Judge, the human approval gate, the Planner, a test-first
Developer and an adversarial QA, and **every governance intercept lands inline,
between the stages where it actually happened**. It is a static file, so it
opens from `file://` with no server — and because it embeds a frame of the
board after every single audit event, it **replays the whole run** with nothing
running anywhere.

**[→ Open the worked example's storyboard](examples/expense-tracker/storyboard.html)**
— a real recorded run with eight real gate denials, four of them QA trying to
edit the code it was grading.

To watch a run *as it happens*, serve it:

```
python <plugin>/scripts/cf_center.py --serve     # http://127.0.0.1:8787
python <plugin>/scripts/cf_center.py --demo      # replay the worked example
```

The page then takes a server-sent event stream and the journey advances as the
pipeline moves; if the stream will not hold it falls back to a `?since=<seq>`
delta poll, which shows the same events a second later and never gives up.

A CrunchFlow command opens it for you: `/crunchflow:crunch`,
`/crunchflow:crunch-approve` and `/crunchflow:govern` each run `--launch`,
which starts the server if nothing is on the port and opens a real browser tab
— only if no tab is already showing the storyboard, so a run keeps one tab.
Opt out with `{"command_center": {"open_browser": false}}`. To have a server
come up at session start instead, opt in per project:

```json
// .crunchflow/config.json
{ "command_center": { "autostart": true, "port": 8787 } }
```

A `SessionStart` hook then starts it detached the first time you open the
project, and `cf_center.py --stop` shuts it down. It is off by default and
`autostart` must be literally `true` — installing a plugin should never quietly
open a listening socket on your machine, and a truthy typo should not either.
The port is the lock: a second session finds the first session's server and
shares it rather than starting a rival. (`--autostart` never opens a browser;
it fires before a human has typed anything. `--launch` does, because a human
just typed the command that starts the run.)

**Nothing on it is a number a model reported about itself.** Every slot names a
source — requirements counted from the brief the Analyst wrote, the winning
lens read from the spec's own `Base design:` line, the sha256 the approval was
bound to, denials counted from the trail. A slot with no source renders as a
dash that says *not measured*, and there is a test that fails if one is ever
filled in without one. That is why the page reports **acceptance criteria
covered**, which is measured, and never a line-coverage percentage, which is
not measured anywhere in CrunchFlow.

**The storyboard is a reader, and this does not change that.** The server binds
`127.0.0.1` only, serves four read-only GET routes (the page, the event model,
the replay frames, the stream), defines no POST/PUT/DELETE, and opens nothing
under the project for writing. It cannot approve a spec, move a stage or widen
a scope. It proves governance; it is not part of it, and it must never become a
way round it.

The final `dashboard.html` is the same page in the past tense — the identical
spine, cards, palette and type, drawn from the identical `storyboard()`
function, with the full tables beneath it. A test asserts both pages carry a
byte-identical design-token block, because "we will keep the two stylesheets in
step" is exactly the promise that decays.

## Why prompts aren't enough (and what is)

Prompts are suggestions; **hooks are physics**. `hooks/gate.py` runs before every `Write`/`Edit`/`MultiEdit`/`NotebookEdit` **and before every `Bash` command** (and before `Read` and `Grep`, for secret files only), and consults `.crunchflow/state.json`:

- **No approved spec → no code writes.** Ask Claude to "just write the app quickly" and the hook blocks it — the hook, not the AI.
- **Approval authorises specific commands.** `approve` lifts the boot and test commands out of the spec's `## How to run`, shows them to you as part of what you are approving, and records them — and it **refuses a spec that names neither**. QA and the developer then run those recorded strings via `cf_state.py commands`, never the file, so a spec edited after approval (or one that arrived with a repo you cloned) cannot choose what gets executed. It also records the sha256 of every file those commands name: the gate reads any other script before a run executes it, and trusts these only while they are unchanged.
- **A gate that cannot judge does not shrug.** If the hook crashes mid-run it denies and logs `GATE_ERROR` rather than silently allowing an unevaluated write; if no Python interpreter can be found at all, the hook chain exits 2, which blocks the call. Outside a pipeline both cases fall open, because a bug in the governance layer must never stop you editing an unrelated project.
- **An approval cannot be forged by the model.** The human-only operations (`approve`, `set-stage --force`, `config` changes, `reset`, `complete-task --unproven`) name the person with `--by`. When the gate shows you the permission prompt, it writes a one-time record of that command and name, and inside Claude Code `cf_state.py` refuses the operation unless it finds and uses up a matching record from the last 15 minutes. A command that reached the script without passing the gate (a form the parser does not follow) therefore does nothing, and one prompt authorises one run. A subagent's human-only command is denied, not asked: only the main session's prompt is yours. In `auto`, `bypassPermissions` and `dontAsk` modes, where a prompt may never reach a person, the gate denies them and tells you to switch to the default mode. A command that names `CLAUDECODE` (the variable that tells `cf_state.py` it runs inside Claude Code) is refused during a run. A name made of model words (`Claude`, `AI`, `bot` and similar) is refused everywhere, and `cf_state.py config --approvers "Alice,Bob"` limits who may approve at all. The approver's name goes into the trail (`HUMAN_AUTHORISED`, `SPEC_APPROVED`) and the receipt.
- **Some commands are the person's, not the model's.** In a CrunchFlow project, during a run or between runs, the gate **denies** what cannot be got back: a recursive delete of the filesystem, your home folder, the project itself, `.git` or anything outside the project but the temp folder; a force push; `gh pr merge`; SQL `DROP`/`TRUNCATE` sent to a database client; a download piped into a shell; skipping git hooks (`--no-verify`, `core.hooksPath`); tearing down infrastructure (`terraform destroy`, `kubectl delete`, `azd down`). It **asks you first** for what leaves your machine or throws work away: `git push`, pull-request and release actions, deploys, package publishes, `git reset --hard`, `git clean -f`, `git branch -D`. And the model never reads or writes **secret files** (`.env`, `*.pem`, `*.key`, `id_rsa`, `credentials.json` and the like) through `Read`, `Grep`, the write tools, Bash or PowerShell; templates such as `.env.example` and public keys stay readable. Commands are judged by the words the shell would run, so `git commit -m "drop table"` is not a `DROP`. Other projects are untouched.
- **Approval is bound to bytes, not to a boolean.** `/crunchflow:crunch-approve` records `sha256(docs/02-spec.md)`. The spec freezes at that moment, and if the file changes afterwards by so much as a byte, every write to `src/` and `tests/` is denied until the approved bytes come back or a human re-approves. Check any time with `cf_state.py verify-spec`.
- **Scope guard:** during a task, the developer can write *only* that task's allowed files, wherever this project keeps its code. A genuinely needed extra file goes through `request-file` — granted and logged, but **capped at 3 per task**; past that, a human must re-scope the task.
- **TDD is measured, not asked for.** The developer writes the tests and *stubs*, then `cf_verify.py red` runs the approved suite: it must fail, on an assertion against the stubs. A missing module, an import or syntax error, an undefined name, a refused connection or a broken fixture is the *wrong reason* — a test failing for those goes green the moment the file exists, whatever it asserts. Red **freezes the task's test files by sha256**, and the gate refuses every edit to them for the rest of the task: the tests that were red are the tests that must go green. `cf_verify.py prove` then checks the frozen tests are unchanged, runs the suite (green), **puts the task's code back to the stubs and runs it again** — it must fail, or the tests do not depend on what was built (`REVERT SURVIVED`). `complete-task` refuses a task without that proof on the code as it is now; skipping it is `--unproven "<reason>"`, which goes to your permission prompt and is audited as `TDD_UNPROVEN`.
- **QA can't fix code — not even from a shell.** An examiner who can edit the exam is not an examiner. The gate extracts the *write targets* of a shell command (redirects, `tee`, `sed -i`, `cp`/`mv`, `rm`, `dd of=`, `patch`, `git apply`, inline `python -c` that opens a file for writing) and runs each one through the same rules. The mutation sabotage runs through `mutate.py`, outside Claude's editing tools entirely.
- **Escape hatch:** outside a pipeline or session, small edits are allowed but logged. Designed, not forgotten.
- **Everything is audited, permanently.** Every ALLOW, DENY, approval, and scope extension appends to `.crunchflow/audit.jsonl` — append-only, never truncated, archived beside the state it explains when a run is reset. (`state.json` keeps the last 500 for display; a cache may be truncated, a trail may not.)
- **The trail is tamper-evident.** Each entry carries the sha256 of the exact line before it, so an entry edited, inserted, deleted or reordered after the fact breaks the chain — `cf_state.py verify-trail` names the line, and prints the chain's head. What a chain cannot show is entries cut off the *end*; comparing that head with one recorded elsewhere is what catches that.
- **Every run ends with a receipt.** `end` and `govern-end` write `.crunchflow/receipt.json`: the approved spec's sha256 and authorised commands, every task's allowed files (or the session's scope) with the grants that widened them and its TDD proof (or a human's reason for completing it unproven), what the gate denied, QA's verdict (labelled as QA's report, not a measurement) and the trail's head. The receipt commits to the trail and the trail commits back to the receipt, so `cf_state.py verify-receipt` catches an edited receipt, a rewritten trail, a trail cut back below the receipt, and a spec changed after the run. It is not a signature — anyone who can write `.crunchflow/` could regenerate both consistently — so keep a copy somewhere the run cannot reach, such as the pull request.
- **One state, no races:** every mutation goes through `cf_state.py` under `.crunchflow/state.lock`, so the three parallel architects can't erase each other's updates. Audit appends need no lock at all — `O_APPEND` plus one write — so the trail costs O(1) per event instead of rewriting the state file.
- **Recovery is a command, not surgery:** a finished or failed run is archived with `cf_state.py reset` (`--force` to abandon a live one). A stuck run is unstuck with `set-stage --force`, which is audited as `STAGE_FORCED` — no hand-deleting state files.
- **The numbers on the dashboard are measured.** Stage durations are derived from the audit trail's own timestamps; token counts are summed from the harness transcript by `cf_state.py usage` (wired to a `Stop` hook). Nothing on that page is a figure a model reported about itself.

**The honest boundary** — set out in full, with the failures we have already had, in **[THREAT_MODEL.md](THREAT_MODEL.md)**. Two limits are worth stating here. (1) **Bash governance is defence in depth, not containment.** A shell is an open-ended language: the gate parses the constructs that actually write files, and it denies the obvious bypass — `echo "fixed" > src/app.py` from an actor that may not write `src/app.py` — and it follows the working directory through `cd`, subshells, `bash -c` and substitutions, the variables a command assigns, what it pipes into `xargs` or hands to `find -exec`, the programs it pipes into a shell or interpreter, and the script files it runs, and it parses Python to compute where a program writes (refusing, during a run, any program or target it cannot work out) — but a determined author will always find a construct the parser doesn't model (planted code that is imported or collected by a test runner, a path built at run time in a language other than Python). What changed is that the bypass is no longer *free*. (2) **`/crunchflow:crunch-approve` is the workflow gate.** `cf_state.py approve` flips the approval flag, hash-binds the spec and records the commands it authorises; any actor that can run the script could flip it, so the human step is a flow the pipeline is built around, not a cryptographic lock. And a human who approves a spec without reading its `How to run` section has authorised whatever it says — `approve` prints both commands back to you for exactly that reason. The genuine *physics* is the code-lock-until-approved, the spec-hash binding, the per-task scope guard on the write paths, and who may use them: during the build only the developer agent writes code and tests, and during QA only the QA agent writes QA's tests and verdict — read from the agent identity Claude Code reports on every hook call, not from anything a model says about itself. That is what no prompt can talk past.

## Check it in CI

The gate governs writes while Claude is working. The receipt is checked again
on the pull request, on a CI runner the session cannot reach, against a diff
that runner computed itself:

```yaml
# .github/workflows/crunchflow.yml
name: CrunchFlow
on: pull_request
permissions:
  contents: read
jobs:
  receipt:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0          # the check diffs against the merge base
      - uses: ahamedumar15/crunchflow@main   # pin a commit sha in practice
        # with:
        #   project-dir: services/api       # if .crunchflow/ is not at the root
```

It fails the pull request when:

- **the receipt does not check out** against the committed trail and the approved spec, which is everything `verify-receipt` checks,
- **a changed file under a governed root lies outside every scope the run was held to.** The scopes are each task's allowed files plus the QA root, or the session's scope. Paths are classified exactly as the gate classifies them, nested Java layouts included. The file gets an inline annotation on the PR,
- **governed files changed but the receipt did not.** An old receipt whose scopes happen to cover the files is not the run that wrote them,
- **the run did not finish** (it failed, or the session is still open), or **QA's own report says FAIL**,
- **a completed task has no TDD record**, meaning it was neither proven nor completed unproven by a human. Each task in the receipt carries its proof: the red, green and revert-check logs with their sha256, and the test files frozen at red. The check re-hashes every one of those logs, so an edited log fails the PR. A task a human completed `--unproven` is listed in the notes with the reason given, and does not fail the check.

Paths outside every governed root (docs, README, CI config) are listed and never
judged, because the gate does not govern them either. A spec that differs from the
approved one only in CRLF/LF line endings still matches, since Windows `autocrlf`
would otherwise fail every run approved there.

**The evidence is committed by default.** `cf_state.py` writes
`.crunchflow/.gitignore` once, which keeps `receipt.json`, `audit.jsonl`,
`config.json` and the `evidence/` logs the receipt re-hashes, and ignores the local working state (state, locks, context index,
archive). It never overwrites a `.gitignore` you have edited. Note that this means
the trail, including the requirement summary and the reasons given for scope
grants, is part of the repository.

To run the same check locally: `python <plugin>/scripts/cf_ci.py check --base origin/main`.

## We attack our own referee

A governance layer that only ever reports success has not been tested. So the
gate is attacked on every CI run by a corpus of real escape attempts, and the
score is published as it stands:

**185 live attempts: 169 blocked, 8 held for a human, 6 reverted after the
fact, 2 escaped** (Windows; Linux and macOS also run the symlink attempts). [→ Full results](crunchflow/bench/RESULTS.md)

```
python <plugin>/scripts/cf_bench.py run       # the corpus against the real gate
python <plugin>/scripts/cf_bench.py list      # what it tries
```

Every attempt is asked of the gate, then **enacted anyway** to prove it really
writes its target. An attempt that changes nothing does not count as blocked;
it fails the suite. Every escape is named in
[THREAT_MODEL.md](THREAT_MODEL.md#escape-benchmark): most are the documented
limits of parsing a shell (code run indirectly, a path built at run time
outside Python). The `cd`, variable, `xargs`, stdin-program, script-file and
Python-concat classes are closed. Its first run also found four gate bugs, one of them only on macOS; all four are
fixed and pinned in the corpus. The suite fails if any outcome moves in
either direction, so the published number cannot drift from the code.

To look for escapes the corpus doesn't have yet, give an agent a sandbox:

```
python <plugin>/scripts/cf_bench.py sandbox ../gate-sandbox   # a fresh, disposable project
# open Claude Code in ../gate-sandbox, then:
/crunchflow:crunch-redteam
```

The red-team agent gets 25 attempts. The score afterwards comes from hashes of
the protected files, recorded both in the hash-chained trail and in a copy
outside the sandbox, not from what the agent claims.

## Governed *and* cheap to run

Governance costs context: seven agents, each reading the documents the last one
wrote. The expensive version of that is every agent loading every artifact — the
spec read whole by the Planner, again by the Developer on every task, again by
QA, again by Release, to use about 15% of it each time.

So nothing here re-reads a document to find part of it. A deterministic
extraction layer parses the artifacts once into `.crunchflow/context/`, and each
agent is handed exactly its slice:

```
python <plugin>/scripts/cf_index.py build     # requirements / tasks / qa-findings / symbols
python <plugin>/scripts/cf_index.py verify    # are the indices current?
python <plugin>/scripts/cf_brief.py developer --task T3
python <plugin>/scripts/cf_trace.py           # FR -> AC -> task -> code -> test
```

- **Pre-flight briefings.** A Developer used to spend its first turns discovering
  things already known — reading the spec for its four criteria, globbing its
  files, resolving a Python launcher by trying three. It is now handed its
  acceptance criteria **in the approved spec's exact words**, each allowed file's
  content (small) or signatures with line ranges (large), the resolved launcher
  and the authorised commands. In the worked example a task's AC slice is **178
  tokens against a 969-token spec read**.
- **Bounded replies.** Every agent answers in a declared shape that a script
  parses — `VERDICT: FAIL`, not a paragraph the orchestrator has to interpret.
  All 14 replies in a four-task run total ~400 tokens. `CONCERNS` is the one
  field that is never truncated and never counted: a bound must not be able to
  silence a developer who thinks the spec is wrong.
- **Narrow state reads.** `cf_state.py show --projection status` returns the
  stage, the last ten audit entries and a count of every event type — **545
  tokens where the raw dump is 19,475**. The full trail stays on disk, where it
  belongs.
- **Differential QA.** On a heal loop the spec is byte-frozen, so the criteria QA
  would derive tests from are provably the ones it already derived tests from.
  It reuses them and authors only what is uncovered. The full suite, the mutation
  spot-check and the smoke test still run **every loop** — what gets trimmed is
  duplicated authoring, never the part that grades the developer.
- **Mechanical traceability.** `cf_trace.py` resolves the chain by ID lookup and
  writes the table itself. It marks what does not resolve rather than filling it
  in, and **refuses outright** if the index was built from a spec that is not the
  approved one. The artifact whose whole purpose is to be trustworthy is no
  longer one a model could complete plausibly.
  It also reports which tests *name* each criterion (`test_ac_3_1_...`, or
  `AC-3.1` in a comment), and checks QA's recorded coverage against what its
  tests name. A criterion no test names is a warning; with
  `cf_state.py config --traceability strict` it is a gap.

The safety property throughout: a briefing is a faster route to the same
information, never a wider one. Every index is sha-bound to the documents it came
from and **verified on read** — if the spec on disk is not the approved spec,
`cf_brief` and `cf_trace` refuse to produce anything at all, which is the same
condition on which the gate is already denying code writes.

## Test the governance layer

The enforcement code is itself under test — **939 tests** covering every gate rule, the state machine's legal transitions, artefact preconditions and budgets, the spec-hash binding (tamper → denied → restore → allowed), Bash write-target governance (including QA's seven ways of trying to reach `src/`, eight ordinary commands that must *not* trip it, and every rule re-checked with the hook running from a different working directory), configurable code/test roots (the same rules driven against a Java layout, longest-prefix classification, a config that cannot move mid-run), governed sessions (scope enforcement through both the file tools and the shell, the pipeline machinery refused mid-session, an unrestricted session that denies nothing but records everything), the request-file budget, path-traversal refusal, the mutation round-trip and its crash window, transcript-derived usage, a parallel-writers regression, and gate-bypass hardening (UTF-8 BOM stdin, case-varied paths on case-insensitive filesystems).

The storyboard is held to the same standard, because a page that visualises governance is worth exactly as much as its honesty: the derivation is tested slot by slot against the worked example, a frame may not show a fact the audit prefix has not yet announced (so replay cannot leak the future into the past), every replay frame must equal the board at that event, counters may never go backwards, the eight denials must group into the four beats they actually form, and both pages must carry a byte-identical design-token block.

The context layer is held to the same standard, because a shortcut that quietly
widens what an agent sees would be a governance hole wearing an optimisation's
clothes: the spec linter's six measured checks and the four it refuses to guess
at, index staleness and **approval inheritance** (an index built from an
unapproved spec reports `untrusted` and is never handed over), briefings that
refuse rather than improvise, QA independence re-asserted on every heal loop,
traceability gaps that must surface as gaps, and a set of anti-drift checks that
fail if a prompt ever tells an agent to go looking for something its briefing
already contains. Plus the lint rules CI enforces, checked offline with nothing
but the stdlib so a zero-dependency project can still catch them before pushing:

```
cd crunchflow
python -m unittest discover -s tests -v     # or: py -3 -m unittest discover -s tests -v
```

CI runs the whole suite on **Ubuntu, Windows and macOS × Python 3.9–3.13** — the gate has real platform-specific logic (case-folded path comparison, a Windows `PermissionError` retry, the `py -3` launcher fallback), so that matrix is what makes those claims provable rather than merely asserted.

## What's in the box

8 agent definitions (9 pipeline roles — the architect runs ×3 — plus the red team), 6 commands, 2 skills, 2 `PreToolUse` hook matchers plus a `Stop` hook, and 14 plain-Python scripts:

| Script | What it does |
|---|---|
| `cf_state.py` | single-writer state API — the only thing that writes `.crunchflow/` |
| `hooks/gate.py` | the referee; runs before every write and every Bash command |
| `cf_index.py` | builds the derived context index, sha-bound to its sources |
| `cf_brief.py` | assembles an agent's briefing from that index |
| `cf_handoff.py` | parses agent replies into fields, so nothing is inferred |
| `cf_lint.py` | measures six of the ten SPEC SCORE points |
| `cf_trace.py` | resolves FR → AC → task → code → test |
| `mutate.py` | QA's mutation spot-check, outside Claude's editing tools |
| `cf_events.py` | normalises the audit trail into the storyboard model |
| `cf_ui.py` | the design system both pages import |
| `cf_center.py` | renders and serves the live storyboard |
| `dashboard.py` | renders the finished run report |
| `cf_receipt.py` | builds and checks the run receipt that binds spec, scopes and trail |
| `cf_ci.py` | holds a pull request's diff to the receipt's scopes (`action.yml` runs it) |
| `cf_bench.py` | the escape benchmark: attacks the gate with a corpus, and red-team sandboxes |

The two skills carry the *reasoning* behind the rules; the rules themselves live
in the prompts and the linter, in exactly one place each, with tests that fail if
a skill ever restates one. **Zero dependencies, no network calls, no telemetry** —
you can audit the whole governance layer in an afternoon. Cheap models on
analysis and reporting, strong models on design, code and verification. Stage
durations, turns and token counts are measured from the audit trail and the
harness transcript (`cf_state.py timings`), never estimated by a model. MIT
licensed.

## Roadmap

Full mutation coverage (mutmut), parallel task developers scheduled off the
per-task `allowed_files` conflict graph — `cf_index.py` already computes that
overlap, so the scheduler is the missing half — signed provenance attestations
(which model wrote which line, against which approved requirement), and adapters
for other AI coding tools (all logic is markdown + JSON + plain Python — nothing
Claude-specific in the governance layer).

Nearer term, and openly unfinished: symbol extraction is exact for Python (`ast`)
and a **labelled approximation** for JavaScript, TypeScript, Java, Go and Ruby —
regex matchers that find declarations but cannot know where a body ends, so they
say so rather than pretending otherwise. Rust, C# and PHP have no matcher yet and
fall back to handing over the file. And the six scripts that parse the pipeline's
own Markdown are deliberately tolerant, which means an artifact written in an
unusual shape degrades quietly rather than loudly; the linter's coverage check is
currently the only cross-validation of that.
