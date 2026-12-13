---
name: spec-writing
description: How to write a CrunchFlow spec well — the habits behind a spec that passes the linter, for anyone editing docs/02-spec.md by hand at the approval gate.
---

# Spec writing — the CrunchFlow bar

A spec exists so that (1) a **human can approve it in two minutes** and (2) a **machine can verify the build against it**. Every habit below serves one of those two readers.

## Where the rules live

The ten-point SPEC SCORE is **not restated here**, on purpose. It has exactly one home each:

- **Six checks are measured** by `scripts/cf_lint.py` — FR/AC coverage, an edge-case criterion per requirement, the boot command, the test command, non-goals restated, and the 150-line budget. Run it to see the current verdict: `python scripts/cf_lint.py`.
- **Four checks are judged** by the Judge, and `agents/judge.md` defines them: whether every AC is measurable, whether every interface entry lists error cases, whether data model fields carry concrete types, and whether the stack is boring.

A rubric copied into two files is two rubrics as soon as one of them is edited. The linter is executable and the Judge's prompt is what actually runs, so both of those are authoritative and this document is not.

## Writing habits

These are the things that make a spec score well, and none of them is mechanically checkable — which is exactly why they are written down rather than enforced.

- **IDs everywhere.** `FR-n` for requirements, `AC-n.m` for criteria. Traceability (requirement → criterion → task → code → test) hangs off these, and `cf_trace.py` resolves it by ID alone. Never renumber: an AC that changes ID silently detaches from the task that implements it.
- **Non-functional requirements get their own IDs.** `NFR-n`, with criteria `AC-Nn.m`, and every one of those says how it is checked: `Measured by: benchmark`, `automated scan` or `manual`, then what exactly (the script, the tool, who looks). "Fast" has no failing test until someone decides what to time. `cf_lint.py` fails an NFR with no criterion and a criterion with no method; the edge-case check stays a functional-requirement check.
- **Accounts and personal data get a `## Security & privacy` section.** When the brief has log-in, passwords, payments or personal data, `cf_lint.py` fails a spec without that section, or with no criterion in it. Write what protects them as criteria a test or scan can check ("a password is stored only as a salted hash"), and name any audit the build can run as `- Audit: <cmd>` under How to run: approval authorises it, `cf_verify.py run` runs it, and release needs it to pass.
- **One decision, not three options.** A spec that says "either SQLite or Postgres" has not decided, and the Judge exists to decide. Options belong in the design documents the Judge read; the spec is what survived them.
- **Acceptance criteria are behavior, never implementation.** "Stores in a dict" is not a criterion — nothing observable fails when it stops being true. "Returns 400 for a negative amount" is.
- **Write the edge case as its own criterion.** Bundling "and rejects bad input" into a happy-path AC makes it unmeasurable and invisible to the linter, which checks for an edge-case criterion *per requirement*.
- **If two readers could disagree about what a sentence requires, rewrite it.** The next reader is a human deciding whether to authorise a build, and after them a developer who gets only the criteria for its own task — neither has the conversation you had while writing it.
- **Name the boot and test commands exactly.** `approve` lifts those two strings out and records them; they become the only commands QA is authorised to execute. A spec that gestures at "run the tests" is refused approval outright.

## Editing a spec at the gate

A human may edit `docs/02-spec.md` before approving it — that is the point of the gate. Two consequences worth knowing:

- Approval records `sha256` of the file. Editing it **after** approval blocks every code write until a human re-approves; `cf_state.py verify-spec` shows the mismatch.
- Re-run `python scripts/cf_lint.py` after any edit. It is cheap, it is the same parser `approve` uses to find the commands, and it will tell you if an edit broke coverage.
