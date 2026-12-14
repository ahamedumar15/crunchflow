---
description: Close the current governed session and report exactly what was written, what was denied, and what it cost
---

Close the governed session and give the human the record.

Setup: resolve the Python launcher (`python`, `python3`, `py -3` — on Windows fall through to `py -3`), then `CF = PY "${CLAUDE_PLUGIN_ROOT}/scripts/cf_state.py"`.

## Steps

1. **If a mutation is live** (`PY "${CLAUDE_PLUGIN_ROOT}/scripts/mutate.py" status` reports one), restore it first: a sabotaged file must never survive a session.

2. **Close the session.** Run `CF govern-end`. It reports files written, writes denied, scope grants used and measured token cost. Relay those numbers exactly — do not round them, and do not add any you were not given.

3. **Render the trail.** `PY "${CLAUDE_PLUGIN_ROOT}/scripts/dashboard.py"` → `dashboard.html`, which shows the session, its scope, every gate decision and the real token usage.

4. **Summarise honestly:**
   - what the session set out to do (its intent),
   - what actually changed, file by file,
   - **every denied write, and why** — if the hook refused something, the human should hear about it rather than discover it later,
   - any scope grants used, with the reason given at the time,
   - a pointer to `dashboard.html` and `.crunchflow/audit.jsonl`,
   - the receipt line `govern-end` printed: `.crunchflow/receipt.json` binds the session's scope to the trail's hash-chain head, and `cf_state.py verify-receipt` checks it.

5. **Archive when asked.** `CF reset --by "<the human's name>"` (their permission prompt, their name — ask for it, never invent one) files the state and its trail under `.crunchflow/archive/` so the next session starts clean. The audit trail is archived beside the state it explains, never discarded.

## Rules

- Report failures and denials plainly. A session where the gate blocked three writes is a session that worked.
- If tests exist, say whether you ran them and what happened. Do not claim a change is verified if nothing verified it.
