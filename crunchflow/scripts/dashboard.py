#!/usr/bin/env python3
"""dashboard.py — Mission Control: render the run -> dashboard.html.

Static HTML, no server. Regenerate any time:  python dashboard.py [--out dashboard.html]

Reads two files: .crunchflow/state.json (what is true now) and
.crunchflow/audit.jsonl (everything that happened, append-only). Every number
shown here is measured - stage durations come from the audit trail's own
timestamps and token counts from the harness transcript. Nothing on this page
is a figure a model reported about itself.
"""
import argparse
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

PIPELINE = ["analyst", "architects", "judge", "awaiting_approval",
            "planner", "developer", "qa", "release"]

CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; margin: 0; }
body { font-family: 'Segoe UI', system-ui, sans-serif; background: #0d1117;
       color: #e6edf3; padding: 32px; max-width: 1100px; margin: 0 auto; }
h1 { font-size: 26px; margin-bottom: 4px; }
h2 { font-size: 15px; text-transform: uppercase; letter-spacing: .08em;
     color: #8b949e; margin: 34px 0 12px; }
.sub { color: #8b949e; margin-bottom: 26px; }
.lights { display: flex; gap: 8px; flex-wrap: wrap; }
.light { padding: 10px 14px; border-radius: 8px; font-size: 13px; font-weight: 600;
         background: #161b22; border: 1px solid #30363d; color: #8b949e; }
.light.done    { background: #12261e; border-color: #238636; color: #3fb950; }
.light.current { background: #251a06; border-color: #d29922; color: #e3b341;
                 box-shadow: 0 0 12px #d2992255; }
.light.failed  { background: #2d1215; border-color: #da3633; color: #f85149; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.card { background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 16px; }
.card .k { font-size: 12px; color: #8b949e; text-transform: uppercase; letter-spacing: .06em; }
.card .v { font-size: 24px; font-weight: 700; margin-top: 6px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #21262d; }
th { color: #8b949e; font-weight: 600; }
td code { background: #21262d; padding: 2px 6px; border-radius: 4px; font-size: 12px; }
.badge { padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.badge.done { background: #12261e; color: #3fb950; }
.badge.in_progress { background: #251a06; color: #e3b341; }
.badge.pending { background: #21262d; color: #8b949e; }
.evt-BLOCKED, .evt-QA_LOOP_LIMIT { color: #f85149; font-weight: 700; }
.evt-SPEC_APPROVED { color: #3fb950; font-weight: 700; }
.evt-ESCAPE_HATCH, .evt-REQUEST_FILE { color: #e3b341; font-weight: 600; }
.audit { max-height: 420px; overflow-y: auto; border: 1px solid #30363d; border-radius: 10px; }
"""

TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>CrunchFlow Mission Control</title><style>%s</style></head><body>
<h1>📡 CrunchFlow Mission Control</h1>
<div class="sub">idea: <b>%s</b> &nbsp;·&nbsp; mode: %s &nbsp;·&nbsp; started: %s</div>
<h2>%s</h2>%s
<h2>Vitals</h2><div class="cards">%s</div>
<h2>%s</h2>%s
<h2>Governed layout (the paths the gate policed for this run)</h2>%s
<h2>Approved commands (the only strings QA is authorised to execute)</h2>%s
<h2>Measured stage durations (from the audit trail’s own timestamps)</h2>%s
<h2>Token usage (summed from the harness transcript, not self-reported)</h2>%s
<h2>Audit trail (every gate decision, newest first — %d entries)</h2>%s
<p class="sub" style="margin-top:20px">state: .crunchflow/state.json · trail:
.crunchflow/audit.jsonl (append-only, never truncated)</p>
</body></html>"""


def esc(v):
    return html.escape(str(v if v is not None else ""))


def stage_lights(state):
    stage = state.get("stage", "idle")
    failed = stage == "failed"
    done_all = stage == "done"
    # On failure, light up the stage it ACTUALLY failed at - not always QA.
    failed_at = state.get("failed_at") if failed else None
    if failed and failed_at in PIPELINE:
        idx = PIPELINE.index(failed_at)
    elif stage in PIPELINE:
        idx = PIPELINE.index(stage)
    else:
        idx = len(PIPELINE) if done_all else -1
    cells = []
    for i, s in enumerate(PIPELINE):
        cls = "done" if (done_all or i < idx) else ("current" if i == idx else "")
        if failed and s == failed_at:
            cls = "failed"
        label = "⏸ human gate" if s == "awaiting_approval" else s
        cells.append('<div class="light %s">%s</div>' % (cls, esc(label)))
    tail = ('<div class="light failed">⛔ FAILED</div>' if failed
            else '<div class="light done">🎉 done</div>' if done_all else "")
    return '<div class="lights">%s%s</div>' % ("".join(cells), tail)


def tasks_table(state):
    rows = []
    for t in state.get("tasks", []):
        files = "".join("<code>%s</code> " % esc(f) for f in t.get("allowed_files", []))
        rows.append(
            "<tr><td>%s</td><td>%s</td><td><span class='badge %s'>%s</span></td><td>%s</td></tr>"
            % (esc(t.get("id")), esc(t.get("title")), esc(t.get("status", "pending")),
               esc(t.get("status", "pending")), files)
        )
    if not rows:
        rows = ["<tr><td colspan='4'>no tasks yet</td></tr>"]
    return ("<table><tr><th>Task</th><th>Title</th><th>Status</th>"
            "<th>Allowed files (traceability: task → code → test)</th></tr>%s</table>"
            % "".join(rows))


def timings_table(entries):
    """Durations derived from the audit trail, not self-reported by an agent."""
    rows = []
    total = 0
    for stage, seconds, visits in common.stage_timings(entries):
        total += seconds
        rows.append("<tr><td>%s</td><td>%ss</td><td>%s</td></tr>"
                    % (esc(stage), esc(seconds), esc(visits)))
    if not rows:
        return "<table><tr><td>no stage transitions recorded yet</td></tr></table>"
    rows.append("<tr><th>total</th><th>%ss</th><th></th></tr>" % esc(total))
    return ("<table><tr><th>Stage</th><th>Measured time</th><th>Visits</th></tr>%s"
            "</table>" % "".join(rows))


def usage_table(state):
    """Real token counts, summed from the harness transcript by cf_state.py."""
    usage = state.get("usage") or {}
    if not usage:
        return ("<table><tr><td>no usage recorded yet - run "
                "<code>cf_state.py usage</code> (the Stop hook does this "
                "automatically)</td></tr></table>")
    rows, billed = [], 0
    for model, u in sorted(usage.items()):
        billed += u.get("input", 0) + u.get("output", 0)
        rows.append("<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td>"
                    "<td>%s</td><td>%s</td></tr>"
                    % (esc(model), esc(u.get("messages")), esc(u.get("input")),
                       esc(u.get("output")), esc(u.get("cache_read")),
                       esc(u.get("cache_write"))))
    rows.append("<tr><th>billed in+out</th><th colspan='5'>%s tokens</th></tr>" % esc(billed))
    return ("<table><tr><th>Model</th><th>Msgs</th><th>Input</th><th>Output</th>"
            "<th>Cache read</th><th>Cache write</th></tr>%s</table>" % "".join(rows))


def session_panel(session):
    """A governed session has no stages - showing pipeline lights would lie."""
    live = bool(session.get("active"))
    cell = "<div class='light %s'>%s</div>" % (
        "current" if live else "done",
        "▶ governed session — live" if live
        else "✓ governed session — closed")
    return ("<div class='lights'>%s</div><p class='sub' style='margin-top:12px'>"
            "intent: <b>%s</b></p>" % (cell, esc(session.get("intent", ""))))


def scope_table(session):
    scope = session.get("scope") or []
    if not scope:
        return ("<table><tr><td>no scope restriction — audit only, nothing was "
                "denied for being out of scope</td></tr></table>")
    rows = "".join("<tr><td><code>%s</code></td></tr>" % esc(path) for path in scope)
    return ("<table><tr><th>Writable paths (everything else in code or tests was "
            "denied)</th></tr>%s</table>" % rows)


def layout_table(state):
    """Which paths this run was governed under - the boundary itself."""
    config = state.get("config") or common.load_config()
    rows = [
        ("Code roots", ", ".join(config.get("code_roots") or [])),
        ("Test roots", ", ".join(config.get("test_roots") or [])),
        ("QA tests", config.get("qa_test_root") or ""),
        ("Docs", config.get("docs_root") or ""),
    ]
    return "<table>%s</table>" % "".join(
        "<tr><th>%s</th><td><code>%s</code></td></tr>" % (esc(k), esc(v))
        for k, v in rows)


def commands_table(state):
    """What approving the spec authorised to be executed."""
    commands = state.get("approved_commands") or {}
    if not state.get("spec_approved"):
        return "<table><tr><td>nothing authorised yet - the spec is not approved</td></tr></table>"
    rows = []
    for kind in ("boot", "test"):
        value = commands.get(kind)
        rows.append("<tr><th>%s</th><td>%s</td></tr>"
                    % (esc(kind), ("<code>%s</code>" % esc(value)) if value
                       else "(none named in the spec)"))
    return "<table>%s</table>" % "".join(rows)


def audit_table(entries):
    rows = []
    for e in reversed(entries):
        rows.append(
            "<tr><td>%s</td><td>%s</td><td class='evt-%s'>%s</td><td>%s</td></tr>"
            % (esc(e.get("ts")), esc(e.get("actor")), esc(e.get("event")),
               esc(e.get("event")), esc(e.get("detail")))
        )
    if not rows:
        rows = ["<tr><td colspan='4'>empty</td></tr>"]
    return ("<div class='audit'><table><tr><th>When</th><th>Actor</th><th>Event</th>"
            "<th>Detail</th></tr>%s</table></div>" % "".join(rows))


def render(state, entries):
    blocked = sum(1 for e in entries if e.get("event") == "BLOCKED")
    billed = sum(u.get("input", 0) + u.get("output", 0)
                 for u in (state.get("usage") or {}).values())
    done_tasks = sum(1 for t in state.get("tasks", []) if t.get("status") == "done")
    session = state.get("governed") or {}
    if session:
        allowed = sum(1 for e in entries
                      if e.get("event") == "ALLOWED"
                      and (e.get("detail") or "").startswith("session "))
        cards = [
            ("Session", "live" if session.get("active") else "closed"),
            ("Writes allowed", allowed),
            ("Writes denied", blocked),
            ("Scope entries", len(session.get("scope") or []) or "unrestricted"),
            ("Scope grants", "%s" % session.get("file_requests", 0)),
            ("Billed tokens", "{:,}".format(billed) if billed else "—"),
        ]
        first = ("Governed session", session_panel(session))
        second = ("Session scope", scope_table(session))
    else:
        cards = pipeline_cards(state, blocked, billed, done_tasks)
        first = ("Pipeline", stage_lights(state))
        second = ("Tasks &amp; traceability", tasks_table(state))
    cards_html = "".join(
        "<div class='card'><div class='k'>%s</div><div class='v'>%s</div></div>"
        % (esc(k), esc(v)) for k, v in cards
    )
    return TEMPLATE % (CSS, esc(state.get("idea", "?")), esc(state.get("mode", "full")),
                       esc(state.get("started", "?")),
                       esc(first[0]), first[1], cards_html,
                       second[0], second[1],
                       layout_table(state), commands_table(state),
                       timings_table(entries), usage_table(state),
                       len(entries), audit_table(entries))


def spec_score_card(score):
    """Render a spec score, and say so when it is not on the scale.

    cf_state.py refuses a score outside 0-10 at the argparse layer, so nothing
    written from now on can be off-scale. This is for the runs that came
    before: an archived state.json holding 93 should read as a number the
    dashboard does not believe, rather than as a confident '93/10'. Reporting
    honestly includes reporting that a recorded number is wrong.
    """
    if score is None:
        return "—"
    if isinstance(score, int) and 0 <= score <= 10:
        return "%d/10" % score
    return "%s ⚠ off-scale" % score


def pipeline_cards(state, blocked, billed, done_tasks):
    spec_hash = state.get("spec_sha256")
    return [
        ("Stage", state.get("stage", "idle")),
        ("Spec score", spec_score_card(state.get("spec_score"))),
        ("Spec approved", "✅ yes" if state.get("spec_approved") else "⏸ not yet"),
        ("Tasks done", "%d/%d" % (done_tasks, len(state.get("tasks", [])))),
        ("QA heal loops", "%s/3" % state.get("qa_loops", 0)),
        ("Hook blocks", blocked),
        ("Spec hash", (spec_hash[:10] + "…") if spec_hash else "—"),
        ("Billed tokens", "{:,}".format(billed) if billed else "—"),
    ]


def main():
    p = argparse.ArgumentParser(prog="dashboard.py")
    p.add_argument("--out", default="dashboard.html")
    args = p.parse_args()

    try:
        with open(common.state_path(), "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        sys.exit("dashboard: no .crunchflow/state.json found — run /crunch first.")

    entries = common.read_audit(state=state)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(render(state, entries))
    print("dashboard written: %s" % args.out)


if __name__ == "__main__":
    main()
