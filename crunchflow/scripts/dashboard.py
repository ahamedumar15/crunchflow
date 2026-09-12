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
import cf_events  # noqa: E402  (sys.path must be set before this import)
import cf_ui  # noqa: E402  (sys.path must be set before this import)

PIPELINE = ["analyst", "architects", "judge", "awaiting_approval",
            "planner", "developer", "qa", "release"]

DASH_CSS = """
.wrap{max-width:1080px;margin:0 auto;padding:var(--s-6) var(--s-5) var(--s-7)}
h1{font-size:24px;letter-spacing:-.02em}
h2{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);
   margin:var(--s-7) 0 var(--s-4);font-weight:600}
.sub{color:var(--muted);margin:6px 0 var(--s-6);font-size:13px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(168px,1fr));
       gap:var(--s-3)}
.cards .card{padding:var(--s-4)}
.cards .k{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.cards .v{font-size:22px;font-weight:650;margin-top:5px;letter-spacing:-.02em}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:9px 11px;border-bottom:1px solid var(--border)}
th{color:var(--muted);font-weight:600;font-size:11px;letter-spacing:.06em;
   text-transform:uppercase}
td code{background:var(--surface-2);padding:2px 7px;border-radius:var(--r-sm);
        font-size:12px;font-family:var(--mono)}
.badge{padding:3px 10px;border-radius:999px;font-size:11px;font-weight:600;
       border:1px solid var(--border);color:var(--muted)}
.badge.done{color:var(--ok);border-color:rgba(34,197,94,.4)}
.badge.in_progress{color:var(--warn);border-color:rgba(245,158,11,.45)}
.badge.pending{color:var(--muted)}
.evt-BLOCKED,.evt-QA_LOOP_LIMIT{color:var(--danger);font-weight:700}
.evt-SPEC_APPROVED{color:var(--ok);font-weight:700}
.evt-ESCAPE_HATCH,.evt-REQUEST_FILE{color:var(--warn);font-weight:600}
.audit{max-height:440px;overflow-y:auto;border:1px solid var(--border);
       border-radius:var(--r-lg)}
.growth{display:flex;gap:var(--s-6);flex-wrap:wrap;margin-top:var(--s-4)}
.growth div{display:flex;flex-direction:column;gap:2px}
.growth .n{font-size:19px;font-weight:650;letter-spacing:-.02em}
.growth .l{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
"""

CSS = cf_ui.journey_css() + DASH_CSS


TEMPLATE = """<!doctype html><html><head><meta charset="utf-8">
<title>CrunchFlow Storyboard &mdash; run report</title><style>%s</style></head><body>
<div class="wrap"><h1>CrunchFlow &mdash; run report</h1>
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
</div></body></html>"""


def esc(v):
    return html.escape(str(v if v is not None else ""))


def _slot_html(slot):
    """One fact, or a dash that says nobody measured it."""
    if slot["v"] is None or slot["v"] == "":
        value = ('<span class="unmeasured" title="not measured - nothing '
                 'recorded this">--</span>')
    else:
        value = esc(slot["v"])
    return ('<div class="slot"><div class="k">%s</div>'
            '<div class="v%s"%s>%s</div></div>'
            % (esc(slot["k"]), " mono" if slot.get("mono") else "",
               ' title="%s"' % esc(slot["hint"]) if slot.get("hint") else "",
               value))


def _moment_html(moment):
    rows = "".join(
        '<li data-ev="%s"><span class="verb">%s</span>'
        '<span class="tgt">%s</span>%s</li>'
        % (esc(entry["event"]),
           "GRANTED" if entry["event"] == "REQUEST_FILE" else "DENIED",
           esc(entry["target"]),
           '<span class="why">%s</span>' % esc(entry["reason"])
           if entry["reason"] else "")
        for entry in moment["entries"])
    tone = "warn" if moment["denied"] == 0 and moment["granted"] else "deny"
    return ('<div class="moment" data-tone="%s"><div class="mnode">%s</div>'
            '<h4>%s</h4><ul>%s</ul></div>'
            % (tone, "!" if tone == "warn" else "&#9940;",
               esc(moment["headline"]), rows))


def journey(cwd=None):
    """The build journey, finished - the same spine the live storyboard draws.

    Rendered from cf_events.storyboard(), which is the function the live page
    renders too, so the two cannot disagree about what happened. The report is
    the storyboard in the past tense, and it is built from the same board.
    """
    board = cf_events.storyboard(cwd)
    spans = {row["stage"]: row["seconds"] for row in board["clock"]["spans"]}
    labels = {"running": "running", "complete": "done",
              "blocked": "waiting on you", "failed": "failed", "waiting": ""}
    out = []
    for card in board["stages"]:
        slots = "".join(_slot_html(slot) for slot in card["slots"])
        body = '<div class="slots">%s</div>' % slots if slots else ""
        if card["id"] == "architects" and card.get("lenses"):
            settled = any(row["winner"] for row in card["lenses"])
            body += '<div class="lenses">%s</div>' % "".join(
                '<div class="lens" data-winner="%s" data-dim="%s">'
                '<div class="n">%s%s</div><div class="s">%s</div></div>'
                % (str(bool(row["winner"])).lower(),
                   str(bool(settled and not row["winner"])).lower(),
                   esc(row["lens"]),
                   ' <span class="star">*</span>' if row["winner"] else "",
                   ("%d lines" % row["lines"]) if row["lines"]
                   else ("delivered" if row["saved"] else "not started"))
                for row in card["lenses"])
        if card["id"] == "judge" and card.get("merged"):
            body += '<div class="note">Merged in: %s</div>' % esc(card["merged"])
        seconds = spans.get(card["id"])
        label = labels.get(card["state"], "")
        out.append(
            '<section class="stage" data-state="%s">'
            '<div class="node"><svg viewBox="0 0 24 24">'
            '<path d="%s" fill="none" stroke-width="2.6" stroke-linecap="round" '
            'stroke-linejoin="round"/></svg></div>'
            '<div class="card"><div class="hd"><h3>%s</h3>'
            '<span class="role">%s</span><span class="right">'
            '<span class="dur">%s</span>'
            '<span class="pill" data-tone="%s">%s</span></span></div>'
            '<div class="body">%s</div></div></section>'
            % (card["state"], cf_ui.ICONS["check"], esc(card["label"]),
               esc(card["role"]),
               "%02d:%02d" % (seconds // 60, seconds % 60) if seconds else "",
               card["state"] if label else "", label, body))
        for moment in board["moments"]:
            if moment["stage"] == card["id"]:
                out.append(_moment_html(moment))
    growth = "".join(
        '<div><span class="n">%s</span><span class="l">%s</span></div>'
        % ("--" if board["growth"][key] is None else board["growth"][key], name)
        for key, name in (("requirements", "Requirements"),
                          ("criteria", "Criteria"), ("tasks_done", "Tasks"),
                          ("files", "Files"), ("tests", "Tests"),
                          ("denials", "Denied")))
    return ('<div class="spine">%s</div><div class="growth">%s</div>'
            % ("".join(out), growth))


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
        first = ("The build journey", journey())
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
