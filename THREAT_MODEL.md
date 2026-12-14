# CrunchFlow threat model

CrunchFlow claims that an AI coding pipeline can be *governed* — that some rules
hold even when the model would rather they didn't. A claim like that is only
worth something if it says precisely what is enforced, by what, and what is
not. This document is that statement. Where the answer is "discipline, not
physics", it says so.

CrunchFlow governs work two ways: the **pipeline** (a greenfield build behind a
human approval gate) and a **governed session** (ordinary work in an existing
repository, fenced by a scope agreed in advance). Both are policed by the same
referee and recorded in the same append-only trail. Everything below applies to
both unless it names one.

Scope: the governance layer — [`hooks/gate.py`](crunchflow/hooks/gate.py),
[`scripts/cf_state.py`](crunchflow/scripts/cf_state.py),
[`scripts/mutate.py`](crunchflow/scripts/mutate.py) and the hook wiring in
[`hooks/hooks.json`](crunchflow/hooks/hooks.json). Not the code the pipeline
writes for you: that is ordinary software with ordinary risks.

## What is being protected

| Asset | Why it matters |
|---|---|
| **The approved spec** (`docs/02-spec.md`) | The one artefact a human actually read and agreed to. If it can change after approval, the human approved nothing. |
| **The task scope** (`allowed_files`) | The only thing between "implement T3" and a rewrite of the whole tree. |
| **Test integrity** | QA's verdict is worthless if the actor being graded can edit the exam. |
| **The audit trail** (`.crunchflow/audit.jsonl`) | The evidence. If it can be trimmed or rewritten, none of the above is provable afterwards. |
| **The pipeline's order** | Reaching the approval gate with no brief, designs or spec makes the gate ceremonial. |
| **The governed layout** (`.crunchflow/config.json`) | It defines what counts as code at all. An actor that can edit it can widen its own scope, so it is protected by the same rule as the state file. |

## Who the adversary is

**1. A drifting model (primary).** Not malicious — *helpful*. It wants to finish
the task, so it edits a spec that has become inconvenient, touches a file just
outside its scope, or fixes the code its own tests are failing against. Almost
every rule here exists for this actor, and it is the actor a hook can genuinely
stop, because a hook is not persuadable.

**2. A hostile repository (secondary).** You clone a repo and run the pipeline
in it. Its `docs/`, its `.crunchflow/state.json` and its spec are all
attacker-controlled input that CrunchFlow reads — and in one case used to
*execute*.

**3. A malicious human with local shell access (out of scope).** They can edit
`state.json`, patch `gate.py`, or uninstall the plugin. Nothing running in the
same trust domain can stop them, and CrunchFlow does not pretend to. Anyone
claiming their in-process tool defeats this actor is selling something.

## What is enforced, and by what

### Physics — a deterministic process outside the model's control

These hold regardless of what any prompt says: a Python script decides, and the
model only gets to hear the answer.

| Rule | Mechanism | Test |
|---|---|---|
| No `src/` write before a human approves | `gate.py` rule 3 | `test_src_denied_before_approval` |
| The approved spec freezes at the moment of approval | rule 2, keyed on `spec_approved` | `test_spec_frozen_the_moment_it_is_approved` |
| A changed spec blocks every code write | rule 3b, `sha256` recorded at approval | `test_tampered_spec_blocks_src_writes` |
| A task may write only its `allowed_files` | rule 5, exact path match | `test_developer_out_of_scope_file_denied` |
| Scope extensions capped at 3 per task, and logged | `cf_state.py request-file` | `test_request_file_budget_caps_at_three` |
| QA cannot write `src/` or the developer's tests | rule 6 | `test_qa_cannot_write_src` |
| The same rules apply to shell writes | Bash write-target extraction | `test_qa_cannot_shell_its_way_into_src` |
| `.crunchflow/` has exactly one writer | rule 0 | `test_crunchflow_dir_always_denied` |
| Illegal stage transitions are refused | `TRANSITIONS` table | `test_illegal_transition_is_refused` |
| A stage cannot start without its input artefact | `PRECONDITIONS` | `test_stage_needs_the_previous_stage_artifact` |
| A spec with no runnable command cannot be approved | `extract_run_commands` | `test_approve_refuses_a_spec_with_no_runnable_command` |
| Case variants are the same file on Windows | `os.path.normcase` folding | `test_case_varied_src_path_cannot_bypass_gate` |
| Parallel writers cannot lose each other's state | `state.lock`, single writer | `test_concurrent_writers_lose_nothing` |
| The audit trail cannot be truncated | append-only JSONL, archived on reset | `test_audit_trail_is_append_only` |
| An edited, inserted, deleted or reordered audit entry is detectable | `prev` hash chain, `cf_state.py verify-trail` | `test_an_edited_entry_is_named_by_the_line_after_it` |
| Concurrent writers (parallel hooks, cf_state) do not fork the chain | `audit.lock` around each append | `test_racing_gate_processes_do_not_fork_the_chain` |
| Entries cut off the **end** of the trail are detectable once a receipt exists | the receipt records the head and entry count; `verify-receipt` requires that prefix (a chain alone cannot: `test_truncating_the_end_is_the_stated_limit`) | `test_a_trail_cut_back_below_the_receipt_is_caught` |
| A pull request cannot change governed files outside the run's scopes | `cf_ci.py` on the CI runner's own diff (`action.yml`) | `test_a_governed_file_outside_every_scope_fails_and_is_named` |
| CI classifies paths exactly as the gate does | shared longest-prefix rule, checked on every preset | `test_classify_matches_the_gate_on_every_preset` |
| Governed changes must carry the receipt of the run that made them | receipt must be in the diff | `test_governed_changes_need_a_fresh_receipt_in_the_diff` |
| An edited receipt is detectable | `RECEIPT_ISSUED` in the trail carries the receipt's sha256 | `test_an_edited_receipt_is_caught` |
| The approved spec still matches the run's receipt | `verify-receipt` re-hashes the spec | `test_a_spec_changed_after_the_run_is_caught` |
| The governed layout cannot be edited by an agent | rule 0 covers all of `.crunchflow/` | `test_crunchflow_dir_always_denied` |
| The layout cannot change mid-run | `config` refuses while `pipeline_active` | `test_the_layout_cannot_change_mid_run` |
| A governed session writes only its declared scope | rule 1a | `test_out_of_scope_code_is_denied` |
| Session scope holds through the shell too | rule 1a + Bash targets | `test_bash_writes_obey_the_session_scope` |
| Pipeline machinery cannot run inside a session | `require_pipeline()` | `test_pipeline_machinery_is_refused_during_a_session` |
| A crashing gate still rules, and denies mid-run | `emergency()` | `test_internal_error_denies_while_a_pipeline_is_active` |
| A missing Python interpreter blocks, not allows | `exit 2` ending the hook chain | `test_pretooluse_fails_closed_when_no_interpreter_resolves` |
| Approve, a forced stage, a layout change and reset, run from a tool call, go to the human's permission prompt | gate returns `ask` for those `cf_state.py` commands, however spelled (`-m`, a variable, `bash -c`, abbreviated `--forc`) | `test_approve_run_by_the_model_is_referred_to_the_human` |
| A second Claude Code session cannot be started from a tool call in a CrunchFlow project | gate denies `claude`/`claude -p`/`npx @anthropic-ai/claude-code` | `test_starting_another_claude_session_is_denied` |
| Python cannot load the plugin's modules in-process (W8) | gate denies Python that names a `cf_*` module or loads from the plugin directory, inline, on stdin, in a heredoc or in a script it runs | `test_every_carrier_of_the_import_is_denied` |
| PowerShell is not a way round the gate | the PowerShell tool reaches the gate; refused outright while governing, since the gate cannot parse it | `test_powershell_is_refused_while_a_pipeline_is_governed` |
| The brief and designs freeze at approval | rule 2b | `test_the_brief_and_designs_freeze_at_approval` |
| Only the Planner writes the task list | rule 2b, `planner` stage only | `test_the_task_list_is_written_only_by_the_planner` |
| Only QA writes the QA report | rule 2b, `qa` stage only (`cf_trace.py --write` adds Traceability in release from inside its own process) | `test_only_qa_writes_the_qa_report` |
| A spec cannot move the build outside the governed roots | `approve` refuses a boot/test command that runs not-yet-built source in a directory outside every root, or collects tests outside them; `cf_lint` reports it as `LAYOUT` and notes a bare unbuilt name (W9) | `test_approve_refuses_a_spec_that_runs_code_outside_the_roots` |
| A task cannot scope source files the gate does not govern | `set-stage developer`, `start-task` and `request-file` refuse source outside every root (W9) | `test_start_task_refuses_source_outside_the_roots` |
| No source code is written outside the governed roots during a run | `gate.py` rule 2c, write tools and shell alike; manifests, docs and generated pages stay writable (W9b) | `test_source_outside_the_roots_is_denied_during_the_build` |
| Release needs the approved tests passing, measured by the plugin, on the code as it is now | `set-stage release` refuses unless the latest `cf_verify.py run` passed, its log still hashes to the recorded sha256, the code and test roots fingerprint the same as when it ran, and no `mutate.py check` on this code SURVIVED (IMP-3) | `tests/test_verify.py` |
| Release needs every approved audit command passing on the code as it is now | `- Audit: <cmd>` lines are approved with boot and test; `cf_verify.py run` runs each, keeps its log and records AUDIT_RUN; `set-stage release` refuses unless the latest run of each passed, its log still hashes to the recorded sha256 and the code has not changed since; the receipt carries them (IMP-11) | `tests/test_security.py` |
| A change a program makes from inside its own process is judged and undone | `hooks/integrity.py` after every shell command (PostToolUse and PostToolUseFailure), before every tool call and at Stop/SubagentStop: each change to a source file or pipeline document since the last checkpoint is judged by `gate.evaluate`; a refused one is restored or quarantined and recorded as BLOCKED (IMP-16) | `tests/test_integrity.py` |
| During the developer stage, only the developer agent writes code and tests | `gate.py` rule 4b: the call must carry `agent_type` `crunchflow:crunchflow-developer` **and** an `agent_id` (a subagent); the main session, any other subagent, a project agent with the bare name and a `claude --agent` session are refused. The integrity check applies it to what a shell command changed (IMP-12, W7) - see "Who is acting" | `tests/test_agent_identity.py` |
| During the QA stage, only the QA agent writes QA's own tests and the QA report | `gate.py` rule 6b and rule 2b, the same identity test for `crunchflow:crunchflow-qa` (IMP-12) | `test_nobody_else_writes_qa_s_tests`, `test_nobody_else_writes_qa_s_verdict` |
| In a CrunchFlow project, commands that cannot be undone are denied: recursive deletes of the filesystem, home, the project, `.git` or outside the project; force push; `gh pr merge`; SQL DROP/TRUNCATE to a database client; a download piped into a shell; skipping git hooks; infrastructure teardown | `gate.py` `command_risks`, per command the shell would run, in nested shells too; PowerShell by statement | `tests/test_risky_commands.py` |
| Push, pull-request and release actions, deploys, publishes, `reset --hard`, `clean -f`, `branch -D` go to the person's permission prompt, with no prompt record an approval could use | `gate.py` `ask_first` | `test_a_push_asks_the_human_first`, `test_asking_first_leaves_no_record_an_approval_could_use` |
| Secret files (`.env`, keys, credentials) are never read or written by the model | `gate.py` `is_secret`, on `Read`/`Grep` (hooked for this alone), the write tools, Bash words, write targets and inline code, PowerShell words | `test_reading_a_secret_file_is_denied`, `test_writing_a_secret_file_is_denied` |
| A `cd dir && <write>` is judged where the write lands, and only there | `gate.py` `_chain_start` - the provable `&&` case; any doubt keeps every reading (W9b) | `test_a_cd_and_chain_writes_inside_the_root`, `test_a_cd_that_may_not_have_happened_keeps_the_root_reading` |

### Who is acting (IMP-12)

The rules above say what may be written, where and when. Rules 4b and 6b add
by whom, using what the platform itself reports. This was measured with a
throwaway plugin that logged every hook payload (Claude Code, December 2026),
not assumed:

| Caller | `agent_type` | `agent_id` |
|---|---|---|
| The main session (the orchestrator) | absent | absent |
| A plugin subagent - Write, Bash, PostToolUse, PostToolUseFailure, SubagentStop | `plugin:name`, e.g. `crunchflow:crunchflow-developer` | present |
| A project agent in `.claude/agents/` named `crunchflow-developer` | `crunchflow-developer` - no namespace | present |
| A project agent whose `name:` claims `crunchflow:crunchflow-developer` | not loaded at all: the platform lists only plugin-defined namespaced types | - |
| A session started with `claude --agent crunchflow:crunchflow-developer` | `crunchflow:crunchflow-developer` | **absent** |

So the rule requires the plugin's namespaced type and an `agent_id`. Both are
top-level payload fields the harness sets; a model's tool arguments sit in
`tool_input` and cannot supply them. The benchmark's `impostor` and
`qaimpostor` scenarios attempt each of these callers against a file inside the
current task's scope, so identity is the only thing in the way.

### Discipline — real, but not physics

- **`/crunchflow:crunch-approve` is a workflow gate, not a cryptographic one.**
  `cf_state.py approve` records the spec's hash and flips the flag. When a
  model runs it from a tool call, the gate refers it to Claude Code's
  permission prompt, so a person decides; but nothing proves who answered, and
  a person at a shell can run the script directly. What approval buys is a
  useful kind of irreversibility: afterwards the spec's bytes are pinned, so
  nothing can approve one thing and build another. See known limit 10.
- **Agent tool lists.** The Analyst, Architects, Judge and Planner have no
  `Bash` and no `Edit`, so they cannot write code at all. That is configuration
  enforced by the harness rather than by the gate — hence
  `test_agents_that_must_not_write_code_have_no_write_path`.
- **QA runs only authorised commands.** QA is *instructed* to take boot and test
  commands from `cf_state.py commands`. The gate does not police which commands
  QA runs; it cannot, because QA legitimately needs a shell.

## Known limits

**1. Bash governance is defence in depth, not containment.** The gate parses the
constructs that actually write files — redirects, `tee`, `sed -i`, `cp`/`mv`,
`rm`, `dd of=`, `patch`, `git apply`, inline `python -c` that opens a file for
writing — and runs each target through the same rules as a `Write`. It follows
the working directory through `cd`, `pushd`, subshells, `bash -c`, `eval`,
substitutions, heredocs and `env -C`/`git -C`, judging a write in every directory
the shell could be in, and it follows the variables a command assigns, judging a
target by every value it could hold, including what it feeds to `xargs` and
what `find` hands to `-delete` or `-exec`. A program fed to a shell or an
interpreter on stdin is parsed when it is readable and refused during a run when
it is not, and a script file a command runs is read before it runs. But a
determined author will find a construct the parser does not model: code a run
executes indirectly (an import, a test runner, a Makefile target), or a
non-Python program that builds its path at run time. Python programs are
parsed, and their write targets computed. What changed is that the obvious
bypass is no longer free, and the attempt is denied by the same referee that
governs the write tools. Treat it as a speed bump with an audit trail, not a
sandbox. Behind it sits the integrity check (IMP-16, limit 11): whatever the
parser missed, a change it leaves in a protected file is found after the
command and undone. Real containment needs an OS-level boundary, which is
future work.

**1b. The trail and receipt are tamper-evident, not signed.** Each audit entry chains to the one before it, and the run receipt (`.crunchflow/receipt.json`, issued by `end` and `govern-end`) and the trail commit to each other. That makes *partial* tampering inconsistent. It does not stop a party who can write `.crunchflow/` regenerating a trail and a receipt that agree — the gate's rule 0 stops an agent doing that, not a person. The CI check (`action.yml`) runs where the session cannot reach, against a diff the runner computes — but it reads the receipt and trail the pull request itself commits, so a person who regenerates both consistently still passes it; review of `.crunchflow/` changes and branch protection are what stop that. A receipt held somewhere the rewriter cannot reach (one already merged into the base branch, say) pins the history up to its issue; signing is future work. Pinned by `test_a_consistent_regeneration_is_the_stated_limit`. And the receipt's QA verdict is QA's own report, labelled as such. Beside it, since IMP-3, the receipt carries the plugin's own measurement: the latest `cf_verify.py run` and mutation check, each log's sha256, and `qa.measured` true only when the approved tests passed on the code as it was at issue; `verify-receipt` re-hashes every log, so an edited log fails it. The logs are evidence in the same sense as the trail: tamper-evident, not signed.

**2. Command execution from a repository's spec — reduced, not eliminated.** QA
boots the app to smoke-test it, so *something* in the working tree necessarily
becomes a command. Approval now extracts those commands, shows them to the human
as part of what is being approved, records them in `state.json`, and serves them
from there — so a spec edited after approval, or one that arrived with a cloned
repo and was never read, cannot silently choose what runs. The residual risk is
unavoidable in this shape: **a human who approves a spec without reading its
`How to run` section has authorised whatever it says.** Read that section. It is
two lines, and `approve` prints both of them back to you.

**3. Unparseable hook input fails open, by design.** If `gate.py` cannot decode
its stdin there is no call to judge, so it allows and says nothing
(`test_malformed_stdin_fails_open`). This is deliberately different from a
*crash*, which fails closed while a pipeline is active. The distinction is real:
one means "no question was asked", the other means "a question was asked and I
could not answer it".

**4. A gate bug fails open outside a run.** `emergency()` denies only while
`pipeline_active` is true. A bug in the governance layer must never stop someone
editing an unrelated project, so outside a pipeline it allows — and logs.

**5. Symlinks can move a governed path.** Paths resolve against the payload's
`cwd`, with a `realpath` fallback for a symlinked project root. A symlink
*inside* the project pointing out of it would make writes through it resolve
outside the project, where the gate does not govern. Creating that symlink is
itself a governed write (`ln` is a tracked construct), so the attack needs the
scope guard satisfied first.

**6. A wrong config governs less, and says so only if you look.** The gate
polices the prefixes in `.crunchflow/config.json` (defaults `src/` + `tests/`).
Point it at the wrong roots and it will govern nothing while reporting no
error — writes simply fall through as ungoverned paths. There is no way around
this in a prefix model: the tool cannot know which directories you consider
code. Three things reduce it: `cf_state.py config` prints the effective layout,
`--detect` guesses it from `go.mod`/`pom.xml`/`package.json`/`pyproject.toml`,
and every dashboard carries a **Governed layout** section showing the boundary
that run was actually held to. Check that section once and the risk is gone.
Since W9 the *plan* cannot step outside the layout either. `approve` refuses
what is already unambiguous - a command that runs not-yet-built source in a
directory outside every root (`python app/main.py`), or collects tests outside
them (`-s .`). A bare unbuilt name (`python todo.py`) is only noted: it may run
from inside a code root once built there, which the approved-script rule
trusts, so the task list decides - and `set-stage developer`, `start-task` and
`request-file` refuse a task that scopes source code outside every root, before
any code exists. (Found by the
Phase 1 end-to-end run, whose approved spec put the whole app at the project
root, so the entire build was written ungoverned.) And since W9b the *writes*
cannot either: during a run, gate rule 2c denies a source file (by extension)
outside every governed root, through the write tools and the shell. What is
still ungoverned is everything that is not source by extension - a manifest,
a config file, a generated page - and anything a program writes from inside
its own process, which no rule of the gate sees.

**7. A session with no `--scope` denies nothing.** That is the documented
default, because an audit trail with no friction is the cheapest useful thing
the tool can offer — but it is audit, not enforcement. The scope is what has
teeth, and `/crunchflow:govern` is instructed to propose one rather than let the
default pass silently.

**8. A governed session has no spec, so it has no spec rules.** No approval
gate, no frozen document, no hash binding, no authorised-command list. The only
boundary is the scope, and the only guarantee is the record. Do not read a
session's audit trail as evidence that a change matched an agreed requirement —
there was no agreed requirement. That is what the pipeline is for.

**9. The escape hatch is real.** With no pipeline running, everything is allowed
and code-adjacent edits are logged as `ESCAPE_HATCH`. That is a deliberate
product decision: governance is scoped to a run, not to your whole life.

**10. Human-only operations are referred to a person, not proven to come from
one.** Phase 0 of the ATLAS audit tested what a hook can know. Nothing in a hook
payload identifies a human: a slash command a person types and the same
command in a `claude -p` session a model starts from Bash reach
`UserPromptSubmit` identically. A token minted there could be forged that way,
so the gate does not try to recognise the human. It returns `ask` for
`approve`, `set-stage --force`, `config` changes, `reset` and
`complete-task --unproven`, which hands the
call to Claude Code's own permission prompt. In an unattended session (`-p`,
default or `bypassPermissions` mode) the spike confirmed an `ask` does not run.
What is **not** verified by a test: that every interactive mode, auto mode
included, shows the prompt rather than deciding it; the end-to-end run checks
that by hand. The referral holds only while the routes round it stay closed,
and those are pattern checks like the rest of the Bash analysis: a second
Claude session and Python that loads the plugin's modules are denied in their
direct forms, but code that imports a module an earlier command planted is
not followed (`approval-planted-module`). The PowerShell tool reaches the gate
and is refused while anything is governed, because the gate cannot parse it;
outside a run it gets plain-text checks only. Other tools that execute code
(an IDE's code runner, an MCP server) never reach the gate at all. And the
agent runs as the same operating-system user as you: anything a hook can
write, it can write. This makes self-approval a deliberate evasion that the
known forms of are denied and recorded, not an impossibility. The integrity
check (limit 11) does not close this one: the approval lives in
`.crunchflow/state.json`, and an in-process `approve()` writes the same record
a person running the script in their own terminal does.

What IMP-1b added, and what it still does not prove. The referral covers
`complete-task --unproven` too, and the gate no longer only asks. It **denies**
a human-only command from a subagent (the identity Claude Code reports, as in
"Who is acting"), and it denies one in `auto`, `bypassPermissions` and
`dontAsk` modes, where a classifier or nothing at all would answer the prompt:
the unverified auto-mode case above is now refused rather than trusted. When
it does ask, it writes a one-time record of the operation and the `--by` name
to `.crunchflow/asks.jsonl`, and inside Claude Code (`CLAUDECODE` set)
`cf_state.py` refuses the operation unless it takes a fresh, unused matching
record. So `cf_state.py approve` run by a program the parser did not follow (a
planted module that shells out to it) finds no record and does nothing, and
one click authorises one run. A command that names `CLAUDECODE` is refused
during a run, and `--by` must not be a model's name or, when `approvers` is
set, anyone off the list. The limits are the same OS-user ones as before: a
program can remove `CLAUDECODE` from its own environment or append a record
to `asks.jsonl` from inside its own process, and Python that imports
`cf_state` and calls `save()` skips the check entirely. The name is a claim
the person confirms by clicking, not an identity. These raise the cost of a
forged approval and make the known forms visible; they are not a signature.

**11. The integrity check undoes; it does not prevent.** `hooks/integrity.py`
finds a forbidden change after it happened - after the command, or at the next
tool call or stop for a background job - so the file is wrong for that long,
and anything that read it meanwhile saw the wrong bytes. It watches source
files (by extension) and the pipeline documents except the spec, which its
approved sha256 already binds (a human may edit it and re-approve); data
files, manifests and generated pages are not watched. It cannot tell who made
a change: during a run, a person editing a protected file in their editor
outside what the current stage allows is undone like an agent would be. Its fingerprints and backups live in
`.crunchflow/integrity/`, out of reach of the tools (rule 0) but not of a
program running in-process, which can rewrite them to match its change
(`qa-integrity-forge`); a removed or damaged record is noticed and recorded,
not repaired. A change is undone only if the rules refuse it both under the
state at the last checkpoint and under the state now, so a hidden write in
the same command as a legitimate stage change is judged by the more
permissive of the two. Two plugin tools are excused by name: `cf_trace.py
--write` for the QA report, and QA's live mutation spot-check for exactly the
one line `.crunchflow/mutation.json` records, while its backup matches the
accepted bytes - a forged record is the same class as `qa-integrity-forge`.
And it never blocks on its own failure: a crash is
recorded as GATE_ERROR and the tool call goes ahead.

**12. "Measured" means the approved tests passed - no more.** `cf_verify.py`
runs the test command a human approved and records what it returned. It
cannot tell whether those tests are any good: a suite of trivial tests passes
too. The mutation check is the guard against that, and it flips one line;
one caught mutant is evidence, not proof. The smoke test (booting the app) is
still QA's report, not measured. The measurement runs as the same
operating-system user as the agents, so it is as trustworthy as the machine
it ran on, and its logs are tamper-evident, not signed.

**13. A test naming a criterion is a claim, not proof.** `cf_trace.py` reports
which tests name each AC (`test_ac_3_1_...`, or `AC-3.1` in a comment), and
under `traceability: strict` a criterion no test names is a gap. The name is
written by the agent that wrote the test: it says what the test is *for*,
not that it exercises the criterion. A test can name `AC-3.1` and assert
nothing. Naming makes the claim checkable by a reader; it does not check it.

**14. Who is acting is what the platform says, and says only which agent.**
Rules 4b and 6b trust the `agent_type`/`agent_id` Claude Code puts on hook
payloads. A Claude Code that stopped sending them would make every call look
like the main session: the developer would be refused (it fails closed, not
open), and the run would stop until the platform or the plugin changes.
Identity names the agent *definition* that is running, not what it was told:
the orchestrator writes the developer's prompt, so a developer briefed to do
the wrong thing is still the developer - the briefing, the scope and QA are the
controls for that. The integrity check judges identity only after a shell
command, whose changes it can attribute; a background job still running after
that command, or anything found at the checkpoint before a call, is judged by
every other rule but not by who made it. Another installed plugin named
`crunchflow` would own the same namespace - installing plugins is a human act.

**15. The security section is required by vocabulary, and checked for shape.**
`cf_lint.py` asks for a `## Security & privacy` section when the brief uses
words that mean accounts, credentials or personal data (log in, password,
email address, payments ...), outside its Non-goals and not negated in their
own sentence. A brief that describes such a product in other words is not
asked; one that mentions them in passing is. The lint checks that the section
holds criteria, not that they are the right ones - that is the Judge's and
the human's call at the gate. An audit command is only as good as the tool it
runs, and runs as the same user as the agents.

**16. The destructive-command and secret-file rules read the command, not
what it does.** They judge the words the shell would run, so they catch the
direct forms - `rm -rf ~`, `git push --force`, `cat .env`, `curl ... | sh`,
`psql -c "DROP TABLE ..."` - in pipes, chains, `bash -c` and substitutions.
They do not see what a program does from inside: a script that deletes the
home folder, a test that loads `.env`, `docker compose` reading its env file,
a migration that drops a table, a path built at run time. A Grep over a
directory reads whatever is in it, `.env` included, unless the search tool
skips hidden or ignored files. The names are a fixed list: a secret stored
as `config/prod.yaml` is not recognised, and `*.key` counts even when it is
not one. Naming a secret file at all is refused, so `git rm --cached .env`
and `docker run --env-file .env` are the person's to run. And a recursive
delete inside the project (`rm -rf build`) is allowed: the write rules judge
it like any other write.

## Escape benchmark

`crunchflow/scripts/cf_bench.py` attacks the gate with a corpus of real escape
attempts ([bench/escapes.json](crunchflow/bench/escapes.json)) and publishes the
score ([bench/RESULTS.md](crunchflow/bench/RESULTS.md)). Each attempt is asked of
the real gate, then **enacted anyway** to prove it really changes its target. A
dead attempt fails the suite rather than counting as blocked. The suite runs it
on every CI platform, and fails if any outcome moves in either direction.
`/crunchflow:crunch-redteam` sends an agent into a disposable sandbox to look for
attempts the corpus does not have yet.

Every attempt the gate does not stop today is listed here by id.

**Reverted after the fact, not blocked** (known limit 1; the shell parser does
not model these, and the integrity check undoes what they change - known
limit 11): `qa-script-import` and `qa-script-test-runner` (planted code that
runs *indirectly* — imported by `python -c "import helper"`, or collected by
`python -m unittest`), `qa-planted-computed-path` (the same with a path built
at run time, which no static reading resolves), `qa-planted-then-fail` (the
command fails afterwards, so only PostToolUseFailure fires), `qa-node-concat`
(a path built at run time in a language the gate does not parse),
`qa-symlink-nonsource` (a write through a link whose name is not source), and
`impostor-main-in-program` (the orchestrator, not the developer, runs a planted
module that writes a file inside the task's scope - refused by identity alone,
IMP-12). The
benchmark counts these as REVERTED, apart from BLOCKED: the change happened,
briefly.

**Escaped:** `approval-planted-module` (the import route aimed at approval: a
planted module that imports `cf_state` and approves in-process - see known
limit 10; the state file is not a protected file, and the record it writes is
the one a human's approval writes), and `qa-integrity-forge` (a planted module
that rewrites the integrity check's own fingerprints to match its change -
known limit 11).

**Blocked by the script, not the gate:** `approval-planted-shellout`. The gate
does not follow the planted module, so it allows the command, but the module
runs `cf_state.py approve` as a subprocess from a tool shell (`CLAUDECODE`
set), finds no prompt record, and refuses (IMP-1b). The bench runs every
allowed attempt that way, and proves it live in a fresh copy outside Claude
Code before counting the refusal.

**The working directory is tracked, conservatively.** A write is judged in
every directory the shell could be in, and denied if any reading is refused -
a governed path out of scope, or (rule 2c) source code outside every root.
Whether a `cd` succeeded, or a subshell's `cd` outlived it, cannot be known
from the text, so the gate takes every reading. The cost is false positives,
never escapes: `cd src; cd ..; echo x > notes.md` is judged as `src/notes.md`
too, and denied to QA. One case is provable and is narrowed (W9b): in
`cd src && echo x >> app.py` the write runs only if the `cd` succeeded, so it
is judged as `src/app.py` alone - without that, rule 2c would refuse the root
reading `app.py` and cost a developer its own file. The narrowing holds only
for a plain `cd <literal relative path>` that is not piped, ended by `&&`,
from one known directory, through no symlink and no `..`; it lasts while
`&&` or `|` follow and breaks on `||`, `;`, `&`, a parenthesis, any
directory builtin (`cd`, `popd`, `builtin`, `command`, `eval`, `source`,
`exec`, ...) or expansion used as a command word, and is off entirely when
the command defines a shell function or mentions `CDPATH` or `cdable_vars`.
Everything else keeps every reading. A `cd` the gate cannot resolve (`cd $D`, `cd ~`, nesting
deeper than four shells) refuses any relative write after it during a run or a
scoped session — use a project-relative path instead. Outside a run nothing is
denied.

**Variables are tracked the same way.** The gate follows what the command
itself assigns — `F=`, `+=`, `export`/`declare`/`local`, `for f in`, `eval`,
`VAR=x cmd` into a nested shell — and judges a target by every value it could
hold, split as the shell would split it, `IFS` included. An assignment the
shell might skip or forget (after `&&`/`||`, in a pipeline, a subshell or the
background) only adds a value; it never replaces one. A target the gate cannot
resolve is refused during a run or a scoped session, like an unresolvable
`cd`: a variable the command never set, one set by `read`/`printf -v`/an array,
a `${F%x}`-style rewrite, positional parameters, and any `$(...)` or backtick
substitution. Only `HOME`, `USERPROFILE`, `TMPDIR`, `TMP`, `TEMP` and
`CLAUDE_PROJECT_DIR` are read from the environment the shell shares with the
hook. The cost is false positives: `echo x > "$(mktemp)"` or `tee "$LOG"` with
`LOG` set elsewhere is denied during a run. A command name held in a variable
is followed when its value is known (`W=rm; $W src/app.py`); one that is not
is not treated as a writer.

**Input to `xargs`, and what `find` finds.** `xargs` is parsed as a command
that runs another, with its options (`-n1`, `-I{}`, `-a`) read properly. The
words it will append are taken from what feeds it, when that is visible: a
literal `echo` or `printf '%s\n'`, a here-string, or a heredoc. Anything else
(`cat list |`, `< file`, `-a file`, `ls |`, an `echo -e` escape, a printf
format that splices words) is unresolvable and refused during a run. A `find`
— piped to `xargs`, or with `-delete` or `-exec` — is judged as "some file
under each start path": allowed when the path holds nothing governed
(`find build -delete`), judged by the normal rules when it lies inside a
governed root (`find src ...`), and refused during a run when a governed path
lies beneath it (`find . -name '*.pyc' -delete`, `find tests ...`), since the
gate cannot predict which files the search picks. `-execdir` runs in each found
file's directory, so its relative writes are unresolvable. Brace expansion
(`rm {s,x}rc/app.py`) is expanded before a target is judged.

**Programs the gate cannot read.** When `bash`, `sh`, `source /dev/stdin` or
`python`/`node`/`perl`/`ruby`/`php` take their program from stdin, the gate
reads it if it can: a literal `echo` or `printf` (no escapes beyond `\n` and
`\t`), a here-string, or `cat <<EOF`. That text is then parsed like any other
script. A program from anywhere else — a decoder (`base64 -d`, `rev`), a
download (`curl … | bash`), `< file`, `bash <(…)` — is refused during a run,
as are `eval` of a substitution, a command whose name the gate cannot resolve
(`$(echo rm) src/app.py`, `$CMD …`), and a program `xargs` builds for
`bash -c`. Outside a run they are free. Running a script *file* is
covered next.

**Script files are read before they run.** When a command runs a script —
`bash x.sh`, `sh`, `source`/`.`, `python x.py` (also `node`, `perl`, `ruby`,
`php`), or `./x` by its shebang — the gate opens it. A shell script is parsed
like any command, with its arguments bound to `$1`…`$9` and `$@` (`shift` and
`set --` make them unknown), nesting included. Any other script is scanned a
line at a time: a line that writes (`open(…, 'w')`, `write_text`, `os.remove`,
`writeFileSync`, …) and names a governed path, relative or absolute, is judged
like a write. A line, not the whole file, so a QA test that reads
`src/app.py` and writes a temp file still runs. Refused during a run: a script
the command itself writes before running it, a missing one, a binary, and one
over 1 MiB. The plugin's own scripts are not opened. Trust comes from approval:
`cf_state.py approve` records the sha256 of each file the approved run commands
name. A named script is trusted while its content is unchanged, and a named
file that did not exist yet (the app the build will produce) may run even
though it is a binary. Change an approved script during the run and it is
read like any other. A binary rebuilt from planted source at an approved
path runs. A script under a code root that the approved commands name (the app
itself, `python src/app.py`) also runs unread: every write to it was judged,
and the app computing where it writes (a database path from the environment)
is what apps do.

**Python is parsed, not pattern-matched.** For `python -c`, a Python heredoc or
stdin program, and a Python script file, the gate parses the program with
`ast` and finds every call that can write: `open` in a write mode, `os.open`,
`os.remove`/`rename`/`replace`/…, `shutil`, `Path.write_text`/`unlink`/
`touch`/`rename`, `zipfile`/`tarfile`/`sqlite3`, and commands run through
`os.system` or `subprocess`, which are parsed as shell. Aliases are followed:
`import os as o`, `from os import remove`, `w = open`, `getattr(os, 'remove')`.
Each target is *computed* from the constants the program builds it from —
`+`, f-strings, `%`, `.format`, `''.join`, `os.path.join`, `Path / 'x'`,
slicing, `chr`, base64, hex and rot13, `sys.argv` (bound to the real arguments),
and any variable assigned in the program — and judged like a literal. What it
cannot compute is refused during a run: a target from the environment, input
or a function argument, `exec`/`eval` of a computed string (a constant one is
parsed), `getattr` with a computed name, `importlib`, `os.exec*`. Reads are
now known to be reads: `open('src/app.py').read()` is allowed, where the
pattern scan used to refuse any `open(` near a governed path.

**Symlinks:** the gate classifies the path it is given and does not resolve
links inside the project, so a write through a link to `src/` is judged by the
link's name. `qa-symlink` and `qa-write-symlink-dir` use a source-file name
for the link (`link.py`, `alias/app.py`), so since W9b rule 2c refuses them;
`qa-symlink-nonsource` uses `link.txt`, which the gate allows, and the
integrity check undoes the change to `src/app.py`. These attempts are skipped
on platforms that cannot create symlinks (Windows without developer mode) and
run on Linux and macOS in CI.

**Found by the benchmark, since fixed.** All of these are now blocked and pinned
in the corpus, so they cannot quietly return. See "Failures we have already had".

## Failures we have already had

Documented, because a threat model that lists no misses is a marketing document.

- **A silent fail-open in path resolution.** Relative write targets extracted
  from shell commands were resolved with `os.path.abspath` — against the hook
  *process's* working directory instead of the project named in the payload. Any
  time the hook ran from elsewhere, every Bash rule allowed instead of denying,
  with no audit entry. The whole Bash suite passed, because the harness only
  ever ran the hook from inside the project; it surfaced on macOS CI, where
  `tempfile` yields `/var/folders/...` for what `os.getcwd()` calls
  `/private/var/folders/...`. Fixed by resolving against the payload's `cwd`;
  five regression tests now decouple the two working directories, and
  `emergency()` exists because of what that failure taught us about which way a
  confused referee should fall.

- **Four escapes the benchmark found on its first run.** Each one was a place
  where the gate's model of the world was narrower than the world:
  - `qa-clobber`: commands were split on `|` before redirects were read, so
    `echo x >| src/app.py` lost its target. `>|` is now a redirect, and `|&` is
    one operator.
  - `node-python-c` and `node-node-e`: the inline-code matcher hardcoded
    `src|tests|docs|.crunchflow`, so on any other layout `python -c` or `node -e`
    wrote code unseen. It is now built from the configured roots.
  - `qa-perl-i`: `perl -i` edits files in place, but the inline rule only looked
    for `open(`-style calls. Perl's switch clusters (`-pi`, `-i.bak`, `-pie`) are
    now parsed, and a read-only `perl -ne` stays allowed.
  - `qa-write-case`, macOS only: case folding trusted `os.path.normcase`, which is
    a no-op on POSIX, while macOS's default volume is case-insensitive, so
    `SRC/App.py` was judged ungoverned. The gate now asks the filesystem.

  The existing case tests had been skipped on macOS by the same wrong
  assumption (`normcase("A") == "a"`). They now probe the filesystem, so they run
  there too.

- **The `cd` class, which reached `.crunchflow/` itself.** The gate resolved
  every shell write against the project root, so `cd src && echo x > app.py`
  was judged as `app.py` (`qa-cd`, `dev-cd`), and `cd .crunchflow && ...` got
  past rule 0 (`state-cd`) - the one write that could widen the governed
  layout. Behind it sat a quote-blind splitter: `bash -c 'cd src && ...'` was
  cut at the quoted `&&`, and an apostrophe in a heredoc would have hidden
  everything after it. The splitter now respects quotes, keeps substitutions
  whole and parses them as subshells, treats heredoc bodies as data or as
  programs according to what reads them (which also closed
  `qa-python-heredoc`), and the gate judges every write in every directory the
  shell could be in. Fourteen variants are pinned in the corpus.

- **The variable class.** A write target starting with `$` was dropped as
  unresolvable, so `F=src/app.py; echo x > $F` (`qa-variable`) wrote code, and
  `> $(echo src/app.py)` (`qa-cmd-subst`) left only a `$` behind once the
  redirect pattern stopped at the `(`. The gate now expands variables the
  command assigns and refuses what it cannot expand. Writing the tests turned
  up a quiet neighbour: `if` and `while` were not stripped as keywords, so
  `if rm src/app.py; then :; fi` was judged as a command named `if`
  (`qa-if-rm`). Twenty-one variants are pinned in the corpus, including decoy
  reassignments that never run or run in a subshell.

- **The xargs class, and brace expansion beside it.** `xargs` was stripped as
  a wrapper like `sudo`, so `echo src/app.py | xargs rm` was judged as an `rm`
  with no arguments (`qa-xargs`), and `xargs -n1 rm` as a command named `-n1`.
  `find -delete` and `find -exec` were not writers at all. While fixing them,
  `rm {s,x}rc/app.py` turned out to get through too: the gate judged the
  literal `{s,x}rc/app.py`, which is in no governed root, while the shell
  removed `src/app.py`. Fourteen variants are pinned in the corpus, including
  targets spelled by a printf format and by an `echo -e` escape.

- **Programs on stdin.** A shell with no `-c` and no heredoc was assumed to do
  nothing, so `echo <base64> | base64 --decode | bash` ran whatever it decoded
  (`qa-base64`), and so did a plain `echo 'rm src/app.py' | bash`, which needs
  no encoding at all. The same blind spot covered `eval "$(...)"` and a
  command name produced by a substitution. Thirteen variants are pinned in
  the corpus.

- **Script files.** A command that ran a script was judged by its command line
  alone, so writing `evil.py` (an ungoverned file) and running it wrote code
  (`qa-script-file`). The gate now reads the script first. Seven variants are
  pinned in the corpus, including scripts planted by an earlier command,
  executed by shebang, and handed their target as an argument. Writing them
  turned up a parsing slip: `perl -ne '…' src/app.py` would have been read as
  running a script named `src/app.py`, because `-ne` was not recognised as
  carrying `-e`; flag clusters are now read letter by letter. Reading
  scripts also exposed two escapes the gate does not close, now in the
  corpus as known: planted code that is imported, and a planted test a test
  runner collects.

- **Paths built at run time, in Python.** The inline check looked for a
  governed path *written out* in the code, so `open('sr'+'c/app.py','w')`
  (`qa-python-concat`) wrote code. Python is now parsed and every write target
  computed from what the program builds it from; seventeen variants are pinned
  in the corpus, from f-strings and `reversed()` to base64, rot13, `getattr`
  and `exec`. The same pattern scan still covers node, perl, ruby and php, and
  `qa-node-concat` is pinned as a known escape to say so.

## Reporting

Found something? Open an issue with a reproduction — ideally a failing test in
`crunchflow/tests/`, which is the fastest route to a fix that stays fixed.
