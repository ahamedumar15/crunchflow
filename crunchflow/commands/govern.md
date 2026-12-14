---
description: Start a governed session — scope + audit + real telemetry around ordinary work in an existing repo, with no pipeline, spec or stages
argument-hint: '"<what you are about to do>" [--scope src/api,tests/api]'
---

You are starting a **governed session**. This is not the pipeline: there is no analyst, no architect tournament, no spec and no approval gate. It is for the other 90% of real work — an existing repository, a change the human already understands — with the same deterministic referee watching every write and the same append-only trail recording what happened.

Setup facts:
- **Python launcher (`PY`)** — resolve ONCE: the first of `python`, `python3`, `py -3` that actually runs (`PY --version` succeeds). On Windows `python`/`python3` may be a non-functional Store shim, so fall through to `py -3`.
- `CF = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_state.py"`

## Steps

1. **Check the layout.** Run `CF config`. If this repo does not keep code in `src/` and tests in `tests/`, say so and offer the one-line fix (`CF config --detect --by "<their name>"`, or `--preset`, or explicit `--code-roots`; a layout change is human-only and needs their name). **Do not set it yourself** — the layout is the boundary the session will be held to, and choosing it is the human's call. Stop and wait if it looks wrong.

2. **Read `$ARGUMENTS`.** The quoted text is the session's intent. A `--scope` flag, if present, lists the paths you may write.
   - If no `--scope` was given, say plainly: *"No scope given — this session will audit every write but deny nothing. Want me to scope it to <the paths this change plausibly touches>?"* Suggest concrete paths from the repo, and wait for one round of confirmation. A scope you agree in advance is the whole point; a scope invented after the fact is decoration.

3. **Start it.** `CF govern --intent "<intent>" [--scope "<paths>"]`. Relay its output verbatim — it states what is writable and what is not.

   Then: `PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_center.py" --launch` — opens the live storyboard so the human can watch the gate decide in real time, which is the whole point of a governed session. Exits 0 whatever happens; never block on it.

4. **Then just work.** Make the change the human asked for, normally. Two things are different:
   - A write outside the scope is **denied by the hook**, not by you. When that happens, do not work around it: either the file genuinely belongs to this change — then run `CF request-file <path> --reason "..."`, which grants and logs it — or the scope was right and the write was wrong.
   - Every write is recorded. That is a feature, not surveillance: at the end the human gets a list of exactly what changed and what was refused.

5. **Close it** when the work is done, or tell the human to: `/crunchflow:govern-end`.

## Rules

- Never edit `.crunchflow/` directly — the hook blocks it. All state goes through `cf_state.py`.
- Do not run pipeline commands (`set-stage`, `approve`, `start-task`) during a session; `cf_state.py` refuses them, because a session has no stages to be in.
- If the human's request grows beyond the agreed scope, say so and ask — do not spend scope grants to quietly widen it.
