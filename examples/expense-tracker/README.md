# Worked example — Expense Tracker API

This is what a CrunchFlow run leaves behind. Open **[`dashboard.html`](dashboard.html)**
in a browser first; the docs below are the artefacts it indexes.

| Artefact | What it is |
|---|---|
| [`docs/01-brief.md`](docs/01-brief.md) | Analyst — 7 testable requirements (`FR-1`…`FR-7`) and 4 non-goals |
| [`docs/design-speed.md`](docs/design-speed.md) · [`-simplicity`](docs/design-simplicity.md) · [`-scalability`](docs/design-scalability.md) | The three competing architects, one lens each |
| [`docs/02-spec.md`](docs/02-spec.md) | Judge — merged spec, `SPEC SCORE: 9/10`, one verdict per candidate |
| [`docs/03-tasks.md`](docs/03-tasks.md) | Planner — 4 tasks, each with an **allowed files** list the hook enforces |
| [`docs/04-qa-report.md`](docs/04-qa-report.md) | QA — own tests, a caught mutation, a verbatim smoke test, full FR→test traceability |
| `.crunchflow/audit.jsonl` | 48 audit entries: every gate decision, append-only |
| `.crunchflow/state.json` | the run's final state, including the approved spec's sha256 |

## What the audit trail actually shows

Eight `BLOCKED` entries, each one a real decision by
[`hooks/gate.py`](../../crunchflow/hooks/gate.py):

- **2 before approval** — a `Write` to `src/app.py`, and `echo "just ship it" > src/app.py`.
  Both refused: no approved spec, no code.
- **1 after approval** — an attempt to edit `docs/02-spec.md`. A human approved
  those exact bytes, so the file is frozen and the gate holds its sha256.
- **1 out of scope** — task T3 reaching for `src/secrets.py`, which is not in its
  allowed files. The genuinely-needed `src/dates.py` went through `request-file`
  instead and is logged as grant 1 of 3.
- **4 from QA** — the examiner trying to edit `src/store.py`, trying to edit the
  developer's tests, and twice trying to get there through a shell
  (`sed -i`, then inline `python -c`). The `hook(bash:…)` actors in the trail are
  those shell attempts being denied.

Stage durations on the dashboard are computed from the trail's own timestamps.

## Honesty about how this was made

Run [`regenerate.py`](regenerate.py) to rebuild every generated file here.

The seven `docs/*.md` files are **hand-written stand-ins** for agent output — no
model was run to produce them, because a committed example should not depend on
an API key to stay reproducible. Everything else is genuine: `regenerate.py`
drives the real `cf_state.py`, feeds real hook payloads to the real `gate.py`,
and renders with the real `dashboard.py`. Every ALLOW and DENY above was decided
by the shipped code, and the script fails loudly if any decision changes.

`sample-transcript.jsonl` is a synthetic Claude Code transcript. The token
counts on the dashboard are parsed from it for real — from invented input.
