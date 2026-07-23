#!/usr/bin/env python3
"""dashboard.py — Mission Control: render .crunchflow/state.json -> dashboard.html.

Static HTML, no server. Regenerate any time:  python dashboard.py [--out dashboard.html]
"""
import argparse
import html
import json
import os
import sys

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


def esc(v):
    return html.escape(str(v if v is not None else ""))


def stage_lights(state):
    stage = state.get("stage", "idle")
    failed = stage == "failed"
    done_all = stage == "done"
    idx = PIPELINE.index(stage) if stage in PIPELINE else (len(PIPELINE) if done_all else -1)
    cells = []
    for i, s in enumerate(PIPELINE):
        cls = "done" if (done_all or i < idx) else ("current" if i == idx else "")
        if failed and s == "qa":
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


def metrics_table(state):
    rows = []
    for stage, m in (state.get("metrics") or {}).items():
        rows.append("<tr><td>%s</td><td>%ss</td><td>%s</td></tr>"
                    % (esc(stage), esc(m.get("seconds")), esc(m.get("model"))))
    if not rows:
        rows = ["<tr><td colspan='3'>no metrics yet</td></tr>"]
    return "<table><tr><th>Stage</th><th>Time</th><th>Model</th></tr>%s</table>" % "".join(rows)


def audit_table(state):
    rows = []
    for e in reversed(state.get("audit", [])):
        rows.append(
            "<tr><td>%s</td><td>%s</td><td class='evt-%s'>%s</td><td>%s</td></tr>"
            % (esc(e.get("ts")), esc(e.get("actor")), esc(e.get("event")),
               esc(e.get("event")), esc(e.get("detail")))
        )
    if not rows:
        rows = ["<tr><td colspan='4'>empty</td></tr>"]
    return ("<div class='audit'><table><tr><th>When</th><th>Actor</th><th>Event</th>"
            "<th>Detail</th></tr>%s</table></div>" % "".join(rows))


def render(state):
    blocked = sum(1 for e in state.get("audit", []) if e.get("event") == "BLOCKED")
    done_tasks = sum(1 for t in state.get("tasks", []) if t.get("status") == "done")
    cards = [
        ("Stage", state.get("stage", "idle")),
        ("Spec score", "%s/10" % state.get("spec_score") if state.get("spec_score") is not None else "—"),
        ("Spec approved", "✅ yes" if state.get("spec_approved") else "⏸ not yet"),
        ("Tasks done", "%d/%d" % (done_tasks, len(state.get("tasks", [])))),
        ("QA heal loops", "%s/3" % state.get("qa_loops", 0)),
        ("Hook blocks", blocked),
    ]
    cards_html = "".join(
        "<div class='card'><div class='k'>%s</div><div class='v'>%s</div></div>"
        % (esc(k), esc(v)) for k, v in cards
    )
    return """<!doctype html><html><head><meta charset="utf-8">
<title>CrunchFlow Mission Control</title><style>%s</style></head><body>
<h1>📡 CrunchFlow Mission Control</h1>
<div class="sub">idea: <b>%s</b> &nbsp;·&nbsp; mode: %s &nbsp;·&nbsp; started: %s</div>
<h2>Pipeline</h2>%s
<h2>Vitals</h2><div class="cards">%s</div>
<h2>Tasks &amp; traceability</h2>%s
<h2>Per-stage metrics (time / model = token cost control)</h2>%s
<h2>Audit trail (every gate decision, newest first)</h2>%s
<p class="sub" style="margin-top:20px">generated from .crunchflow/state.json — the single source of truth</p>
</body></html>""" % (CSS, esc(state.get("idea", "?")), esc(state.get("mode", "full")),
                     esc(state.get("started", "?")), stage_lights(state), cards_html,
                     tasks_table(state), metrics_table(state), audit_table(state))


def main():
    p = argparse.ArgumentParser(prog="dashboard.py")
    p.add_argument("--out", default="dashboard.html")
    args = p.parse_args()

    path = os.path.join(os.getcwd(), ".crunchflow", "state.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        sys.exit("dashboard: no .crunchflow/state.json found — run /crunch first.")

    with open(args.out, "w", encoding="utf-8") as f:
        f.write(render(state))
    print("dashboard written: %s" % args.out)


if __name__ == "__main__":
    main()
