#!/usr/bin/env python3
"""dashboard.py — Mission Control: render the run -> dashboard.html.

Static HTML, no server. Regenerate any time:  python dashboard.py [--out dashboard.html]

Reads two files: .crunchflow/state.json (what is true now) and
.crunchflow/audit.jsonl (everything that happened, append-only). Every number
shown here is measured - stage durations come from the audit trail's own
timestamps and token counts from the harness transcript. Nothing on this page
is a figure a model reported about itself.

The page is a record rather than a dashboard, so it follows cf_ui.py's rules:
sans for anything a human wrote, mono for anything somebody measured, colour
only ever for state, and an em-rule - never a zero - where nobody measured.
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
.wrap{max-width:1100px;margin:0 auto;padding:var(--s-7) var(--gutter) var(--s-7)}

/* The hero is the idea somebody typed. Everything below is what it became. */
.masthead{border-bottom:1px solid var(--border);padding-bottom:var(--s-5)}
.kicker{margin:0 0 var(--s-3);font-size:var(--f-2);color:var(--muted)}
.masthead h1{max-width:22ch}
.byline{margin:var(--s-3) 0 0;font-size:var(--f-2);color:var(--muted)}

/* Vitals are a ruled band. A statistic is not an object, so it is not a box. */
.cards{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));
  gap:var(--s-4) var(--s-5);margin-top:var(--s-5);
}
.cards .v{
  font-family:var(--mono);font-size:var(--f-5);font-weight:500;
  letter-spacing:-.02em;line-height:1.2;margin-top:3px;
}

.block{margin-top:var(--s-7)}
.block > h2{font-size:var(--f-5)}
.block > .scroller,.block > .spine,.block > .audit{margin-top:var(--s-4)}

/* A governed session has no stages, so it gets a state line, not a pipeline. */
.session{
  display:flex;align-items:center;gap:var(--s-3);margin-top:var(--s-4);
  padding:var(--s-4);border:1px solid var(--border);border-radius:var(--r-md);
  background:var(--surface);
}
.session i{width:8px;height:8px;border-radius:50%;background:var(--muted);flex:none}
.session[data-live=true] i{background:var(--ok)}
.session .what{font-weight:600}
.session .intent{color:var(--muted);font-size:var(--f-2);min-width:0}

.audit{max-height:min(60vh,520px);overflow:auto;overscroll-behavior:contain;
  border:1px solid var(--border);border-radius:var(--r-md)}
.badge{
  display:inline-block;padding:2px 9px;border-radius:var(--r-pill);
  font-size:var(--f-1);font-weight:600;border:1px solid var(--border);
  color:var(--muted);white-space:nowrap;
}
.badge.done{color:var(--ok);border-color:var(--ok-soft)}
.badge.in_progress{color:var(--live);border-color:var(--live-soft)}
.evt-BLOCKED,.evt-QA_LOOP_LIMIT{color:var(--danger);font-weight:600}
.evt-SPEC_APPROVED{color:var(--ok);font-weight:600}
.evt-ESCAPE_HATCH,.evt-REQUEST_FILE{color:var(--warn);font-weight:600}
td.when,td.evt{white-space:nowrap}
.colophon{
  margin:var(--s-7) 0 0;padding-top:var(--s-4);border-top:1px solid var(--border);
  font-size:var(--f-2);color:var(--muted);max-width:var(--measure);
}
"""

CSS = cf_ui.journey_css() + DASH_CSS


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CrunchFlow run report</title>
<style>%s</style>
</head>
<body>
<div class="wrap">
<header class="masthead">
<p class="kicker">CrunchFlow run report</p>
<h1>%s</h1>
%s
<div class="cards">%s</div>
</header>
%s
<p class="colophon">Everything above was read from
<code>.crunchflow/state.json</code> and <code>.crunchflow/audit.jsonl</code>,
which is append-only and never truncated.</p>
</div>
</body>
</html>"""


def esc(v):
    return html.escape(str(v if v is not None else ""))


UNMEASURED = ('<span class="unmeasured" title="not measured - nothing '
              'recorded this">--</span>')


def value(v):
    """A fact, or an em-rule that says nobody measured it. Never a zero."""
    return UNMEASURED if v is None or v == "" else esc(v)


def pair(label, v):
    """One labelled fact: sans label above, mono value below."""
    return ('<div><div class="k">%s</div><div class="v">%s</div></div>'
            % (esc(label), value(v)))


def byline(state):
    """What kind of run this was, and when it started."""
    started = state.get("started")
    when = (' started <span class="mono">%s</span>' % esc(started)
            if started else "")
    return ('<p class="byline">%s run%s</p>'
            % (esc(state.get("mode") or "full"),
               ("," + when) if when else ""))


def block(title, note, body):
    """A section of the record: a ruled heading, a line of why, the evidence."""
    return ('<section class="block"><h2>%s</h2>%s%s</section>'
            % (esc(title),
               '<p class="note">%s</p>' % esc(note) if note else "", body))


def scroller(table_html):
    """A wide table scrolls in its own rail, never against the page."""
    return '<div class="scroller">%s</div>' % table_html


def table(head, rows, empty="nothing recorded yet"):
    """A table with a real thead, so its header stays put while rows move."""
    if not rows:
        return ("<table><tbody><tr><td>%s</td></tr></tbody></table>"
                % esc(empty))
    header = ("<thead><tr>%s</tr></thead>"
              % "".join("<th>%s</th>" % h for h in head)) if head else ""
    return "<table>%s<tbody>%s</tbody></table>" % (header, "".join(rows))


def _slot_html(slot):
    """One fact, or a dash that says nobody measured it."""
    return ('<div class="slot"><div class="k">%s</div>'
            '<div class="v%s"%s>%s</div></div>'
            % (esc(slot["k"]), " mono" if slot.get("mono") else "",
               ' title="%s"' % esc(slot["hint"]) if slot.get("hint") else "",
               value(slot["v"])))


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
        % (value(board["growth"][key]), esc(name))
        for key, name in (("requirements", "Requirements"),
                          ("criteria", "Criteria"), ("tasks_done", "Tasks"),
                          ("files", "Files"), ("tests", "Tests"),
                          ("denials", "Denied")))
    return ('<div class="spine">%s</div><div class="growth">%s</div>'
            % ("".join(out), growth))


def tasks_table(state):
    rows = []
    for t in state.get("tasks", []):
        files = "".join("<code>%s</code> " % esc(f)
                        for f in t.get("allowed_files", []))
        status = t.get("status", "pending")
        rows.append(
            "<tr><td><code>%s</code></td><td>%s</td>"
            "<td><span class='badge %s'>%s</span></td><td>%s</td></tr>"
            % (esc(t.get("id")), esc(t.get("title")), esc(status),
               esc(status.replace("_", " ")), files))
    return scroller(table(["Task", "Title", "Status", "Allowed files"], rows,
                          "no tasks yet"))


def usage_table(state):
    """Real token counts, summed from the harness transcript by cf_state.py."""
    usage = state.get("usage") or {}
    if not usage:
        return scroller(table([], [], "nothing summed yet — the Stop hook runs "
                                     "cf_state.py usage after each turn"))
    rows, billed = [], 0
    for model, u in sorted(usage.items()):
        billed += u.get("input", 0) + u.get("output", 0)
        rows.append("<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td>"
                    "<td>%s</td><td>%s</td></tr>"
                    % (esc(model), esc(u.get("messages")), esc(u.get("input")),
                       esc(u.get("output")), esc(u.get("cache_read")),
                       esc(u.get("cache_write"))))
    rows.append("<tr><th>billed in+out</th><th colspan='5'>%s tokens</th></tr>"
                % esc("{:,}".format(billed)))
    return scroller(table(["Model", "Msgs", "Input", "Output", "Cache read",
                           "Cache write"], rows))


def session_panel(session):
    """A governed session has no stages - showing pipeline lights would lie."""
    live = bool(session.get("active"))
    return ("<div class='session' data-live='%s'><i></i>"
            "<span class='what'>%s</span>"
            "<span class='intent'>%s</span></div>"
            % (str(live).lower(),
               "Live" if live else "Closed",
               esc(session.get("intent", ""))))


def scope_table(session):
    scope = session.get("scope") or []
    rows = ["<tr><td><code>%s</code></td></tr>" % esc(path) for path in scope]
    return scroller(table(["Writable path"], rows,
                          "no scope restriction — audit only, so nothing was "
                          "denied for being out of scope"))


def layout_table(state):
    """Which paths this run was governed under - the boundary itself."""
    config = state.get("config") or common.load_config()
    rows = [
        ("Code roots", ", ".join(config.get("code_roots") or [])),
        ("Test roots", ", ".join(config.get("test_roots") or [])),
        ("QA tests", config.get("qa_test_root") or ""),
        ("Docs", config.get("docs_root") or ""),
    ]
    return scroller(table([], [
        "<tr><th>%s</th><td>%s</td></tr>"
        % (esc(k), ("<code>%s</code>" % esc(v)) if v else UNMEASURED)
        for k, v in rows]))


def commands_table(state):
    """What approving the spec authorised to be executed."""
    commands = state.get("approved_commands") or {}
    if not state.get("spec_approved"):
        return scroller(table([], [], "nothing authorised yet — the spec is "
                                      "not approved"))
    rows = []
    for kind in ("boot", "test") + tuple(common.audit_keys(commands)):
        v = commands.get(kind)
        rows.append("<tr><th>%s</th><td>%s</td></tr>"
                    % (esc(kind), ("<code>%s</code>" % esc(v)) if v
                       else "<span class='muted'>none named in the spec</span>"))
    return scroller(table([], rows))


def audit_table(entries):
    rows = [
        "<tr><td class='when'><code>%s</code></td><td>%s</td>"
        "<td class='evt evt-%s'>%s</td><td>%s</td></tr>"
        % (esc(e.get("ts")), esc(e.get("actor")), esc(e.get("event")),
           esc(e.get("event")), esc(e.get("detail")))
        for e in reversed(entries)]
    return ('<div class="audit">%s</div>'
            % table(["When", "Actor", "Event", "Detail"], rows,
                    "nothing has happened yet"))


# -- run intelligence -------------------------------------------------------
# The same deck the live storyboard draws, in the past tense. Both read the
# same branches of the same model and import the same rules from cf_ui, so the
# two pages cannot drift into disagreeing about a measured figure.


def slot(label, v, hint=None):
    """One labelled measurement: sans label, mono value beneath it."""
    return ('<div class="slot"><div class="k">%s</div>'
            '<div class="v mono"%s>%s</div></div>'
            % (esc(label),
               ' title="%s"' % esc(hint) if hint else "",
               value(v)))


def tone_pill(text, tone):
    return '<span class="pill" data-tone="%s">%s</span>' % (tone, esc(text))


def panel(title, why, body, pill=None):
    return ('<section class="panel"><h3><span>%s</span>%s</h3>'
            '<p class="why">%s</p>%s</section>'
            % (esc(title), pill or "", esc(why), body))


def affinity_panel(twin):
    """The plan's shape, drawn as a task-by-task overlap matrix."""
    affinity = twin.get("affinity") or {}
    pairs = affinity.get("overlapping_pairs") or []
    groups = affinity.get("identical_scopes") or []
    measured = bool(pairs or groups or affinity.get("task_pairs") is not None)

    ids = []
    for row in pairs:
        for task in row.get("tasks") or []:
            if task not in ids:
                ids.append(task)
    for group in groups:
        for task in group:
            if task not in ids:
                ids.append(task)
    ids.sort()

    shared, identical = {}, set()
    for row in pairs:
        key = tuple(sorted(row["tasks"][:2]))
        shared[key] = len(row.get("files") or [])
    for group in groups:
        for i, left in enumerate(group):
            for right in group[i + 1:]:
                identical.add(tuple(sorted((left, right))))

    ratio = affinity.get("overlap_ratio")
    body = ('<div class="slots">%s%s%s</div>'
            % (slot("Overlap",
                    "%d%%" % round(ratio * 100) if ratio is not None else None,
                    "share of task pairs that share at least one file"),
               slot("Task pairs", affinity.get("task_pairs")),
               slot("Identical scopes", len(groups) if measured else None)))

    if len(ids) > 1:
        cells = ['<div class="hd"></div>']
        cells += ['<div class="hd">%s</div>' % esc(i) for i in ids]
        for left in ids:
            cells.append('<div class="hd">%s</div>' % esc(left))
            for right in ids:
                if left == right:
                    cells.append('<div class="self">/</div>')
                    continue
                key = tuple(sorted((left, right)))
                n = shared.get(key, 0)
                level = 3 if key in identical else (2 if n >= 2 else (1 if n else 0))
                if n:
                    hint = ("%s and %s share %d file%s%s"
                            % (left, right, n, "" if n == 1 else "s",
                               " - identical scopes" if key in identical else ""))
                else:
                    hint = "%s and %s share no files" % (left, right)
                cells.append('<div data-level="%d" title="%s">%s</div>'
                             % (level, esc(hint), n or "."))
        body += ('<div class="matrix" style="grid-template-columns:'
                 'auto repeat(%d,minmax(26px,1fr))">%s</div>'
                 % (len(ids), "".join(cells)))

        # task_pairs is n(n-1)/2, so it names the plan's task count. A task that
        # overlaps nothing never appears in a pair and cannot be drawn here, so
        # say how many are missing rather than imply the matrix is all of them.
        total = (1 + (1 + 8 * (affinity.get("task_pairs") or 0)) ** 0.5) / 2
        absent = int(round(total)) - len(ids) if total == int(total) else 0
        if absent > 0:
            body += ('<p class="why">%d task%s share no files with any other '
                     'and are not drawn.</p>'
                     % (absent, "" if absent == 1 else "s"))

    if groups:
        body += ('<ul class="checks">%s</ul>'
                 % "".join('<li><span class="mk">!</span><span>%s have the same '
                           'allowed-files list - usually one task written '
                           'twice.</span></li>' % esc(" and ".join(g))
                           for g in groups))

    label = "identical scopes" if groups else ("overlapping" if pairs else "disjoint")
    tone = "failed" if groups else ("blocked" if pairs else "complete")
    return panel("Task affinity",
                 "Two tasks sharing a mutable file are two developer contexts "
                 "reading it cold. Measured, never enforced.",
                 body, tone_pill(label, tone) if measured else None)


def lint_panel(arena):
    """The spec score, split into the half measured and the half judged."""
    measured = arena.get("measured_score")
    maximum = arena.get("measured_max")
    judged = arena.get("judged_points") or 0
    failed = arena.get("failed_checks") or []
    score = arena.get("spec_score")

    body = ('<div class="slots">%s%s%s</div>'
            % (slot("Spec score", "%s/10" % score if score is not None else None),
               slot("Measured",
                    "%s/%s" % (measured, maximum)
                    if measured is not None and maximum else None,
                    "decided mechanically by cf_lint.py"),
               slot("Judged", arena.get("judged_points"), "awarded by the Judge")))

    if measured is not None and maximum:
        rest = max(0, 10 - measured - judged)
        body += ('<div class="bar">'
                 '<span data-tone="ok" style="flex:%d"></span>'
                 '<span data-tone="live" style="flex:%d"></span>%s</div>'
                 '<div class="legend">'
                 '<span><i data-tone="ok"></i><b>%d</b>measured</span>'
                 '<span><i data-tone="live"></i><b>%d</b>judged</span>%s</div>'
                 % (measured, judged,
                    '<span style="flex:%d"></span>' % rest if rest else "",
                    measured, judged,
                    '<span><i></i><b>%d</b>not awarded</span>' % rest if rest else ""))

    if failed:
        body += ('<ul class="checks">%s</ul>'
                 % "".join('<li><span class="mk">x</span><span>%s</span></li>'
                           % esc(c) for c in failed))
    elif maximum:
        body += ('<ul class="checks" data-tone="ok"><li><span class="mk">+</span>'
                 '<span>All %s measured checks passed.</span></li></ul>' % maximum)

    traceability = arena.get("traceability")
    if traceability:
        body += ('<div class="status" data-tone="%s"><i></i>'
                 '<span>Traceability <b>%s</b></span></div>'
                 % ("ok" if traceability == "pass" else "warn", esc(traceability)))

    return panel("Spec lint",
                 "Six of the ten points are decided by a script. The Judge may "
                 "not award one of them.", body,
                 tone_pill("%d failed" % len(failed), "failed") if failed else None)


def gate_panel(gov):
    """Every gate decision, and the actor it was made against."""
    seen = bool(gov.get("events"))
    allowed = gov.get("allowed") or 0
    denied = gov.get("denied") or 0
    grants = gov.get("grants") or 0
    hatch = gov.get("escape_hatch") or 0

    body = ('<div class="slots">%s%s%s%s</div>'
            % (slot("Allowed", allowed if seen else None),
               slot("Denied", denied if seen else None),
               slot("Grants", grants if seen else None),
               slot("Escape hatch", hatch if seen else None,
                    "edits outside a run - permitted, but logged")))

    if allowed + denied + grants + hatch:
        body += ('<div class="bar">'
                 '<span data-tone="ok" style="flex:%d"></span>'
                 '<span data-tone="danger" style="flex:%d"></span>'
                 '<span data-tone="warn" style="flex:%d"></span></div>'
                 '<div class="legend">'
                 '<span><i data-tone="ok"></i><b>%d</b>allowed</span>'
                 '<span><i data-tone="danger"></i><b>%d</b>denied</span>'
                 '<span><i data-tone="warn"></i><b>%d</b>exceptions</span></div>'
                 % (allowed, denied, grants + hatch,
                    allowed, denied, grants + hatch))

    # Where the gate bound. The hook logs itself as the actor on every decision,
    # so grouping by actor collapses the run into one row - the stage names who
    # was acting. QA reaching for src/ is the design working; a developer doing
    # it means the task was cut wrong.
    by_stage = {}
    for event in gov.get("events") or []:
        where = event.get("stage") or "idle"
        row = by_stage.setdefault(where, {"denied": 0, "other": 0, "actors": set()})
        row["denied" if event.get("event") == "BLOCKED" else "other"] += 1
        row["actors"].add((event.get("actor") or "system").split("(")[0])
    if by_stage:
        order = sorted(by_stage, key=lambda s: (-by_stage[s]["denied"], s))
        rows = ['<tr title="%s"><td><code>%s</code></td><td><code>%d</code></td>'
                "<td><code>%d</code></td></tr>"
                % (esc(", ".join(sorted(by_stage[where]["actors"]))), esc(where),
                   by_stage[where]["denied"], by_stage[where]["other"])
                for where in order]
        body += scroller(table(["Stage", "Denied", "Other"], rows))

    return panel("Gate decisions",
                 "Every write the hook judged, and the stage it was judged in.",
                 body,
                 tone_pill("%d denied" % denied,
                           "failed" if denied else "complete") if seen else None)


def gate_health_panel(gov):
    """Whether the referee itself stayed up."""
    errors = gov.get("gate_errors")
    seen = bool(gov.get("events")) or errors is not None
    failed = bool(errors)

    body = ('<div class="slots">%s%s</div>'
            % (slot("Gate errors", (errors or 0) if seen else None,
                    "the hook could not judge, and denied rather than shrugging"),
               slot("Escape hatch",
                    (gov.get("escape_hatch") or 0) if seen else None)))
    body += ('<div class="status" data-tone="%s"><i></i><span>%s</span></div>'
             % ("danger" if failed else "ok",
                ("The referee failed <b>%d</b> time%s and denied rather than "
                 "allowing an unevaluated write."
                 % (errors, "" if errors == 1 else "s"))
                if failed else "The referee judged every call it was given."))

    rows = [e for e in (gov.get("events") or []) if e.get("event") == "GATE_ERROR"]
    if rows:
        body += ('<ul class="checks">%s</ul>'
                 % "".join('<li><span class="mk">!</span>'
                           '<span class="mono">%s</span></li>'
                           % esc(e.get("detail") or e.get("title"))
                           for e in rows))

    return panel("Gate reliability",
                 "A gate that cannot judge denies and logs GATE_ERROR. Silence "
                 "here is the good outcome.", body,
                 tone_pill("degraded" if failed else "healthy",
                           "failed" if failed else "complete") if seen else None)


def intel_deck(twin, arena, gov):
    """The four panels that have no table of their own elsewhere."""
    return ('<div class="intel">%s%s%s%s</div>'
            % (affinity_panel(twin), lint_panel(arena),
               gate_panel(gov), gate_health_panel(gov)))


def meter(share, tone=None):
    """A magnitude drawn beside its own number, never instead of it."""
    return ('<span class="meter"%s><i style="width:%d%%"></i></span>'
            % (' data-tone="%s"' % tone if tone else "",
               max(2, int(round(share * 100)))))


def stage_profile_table(timeline):
    """Stage durations, and the turns and tokens spent inside each one.

    Supersedes the duration-only table: the audit trail gives the seconds and
    the visits, the transcript snapshots give the turns and the tokens, and a
    stage is the one row where all four belong together.
    """
    spans = timeline.get("spans") or []
    if not spans:
        return scroller(table([], [], "no stage transitions recorded yet"))
    top_turns = max([s.get("turns") or 0 for s in spans]) or 1
    top_tokens = max([s.get("tokens") or 0 for s in spans]) or 1
    rows, total = [], 0
    for span in spans:
        total += span["seconds"]
        turns, tokens = span.get("turns"), span.get("tokens")
        rows.append(
            "<tr><td>%s</td><td><code>%ss</code></td><td>%s</td><td>%s</td>"
            "<td>%s%s</td><td>%s%s</td></tr>"
            % (esc(span["stage"]), esc(span["seconds"]),
               value("%s%%" % span["share"] if span.get("share") is not None else None),
               esc(span.get("visits") or 1),
               value("{:,}".format(turns) if turns else None),
               meter(turns / float(top_turns)) if turns else "",
               value("{:,}".format(tokens) if tokens else None),
               meter(tokens / float(top_tokens), "warn") if tokens else ""))
    rows.append("<tr><th>total</th><th><code>%ss</code></th><th></th><th></th>"
                "<th></th><th></th></tr>" % esc(total))
    out = scroller(table(["Stage", "Measured time", "Share", "Visits", "Turns",
                          "Tokens"], rows))
    if not timeline.get("turns_measured"):
        out += ('<p class="note">Turns and tokens stay unmeasured until the Stop '
                'hook has written two usage snapshots.</p>')
    return out


def resource_summary(resources):
    """What the run cost, above the per-model table that details it."""
    share = resources.get("cache_share")
    measured = resources.get("measured")
    return ('<div class="slots">%s%s%s</div>'
            % (slot("Billed",
                    "{:,}".format(resources["billed"]) if measured else None,
                    "input + output tokens"),
               slot("Messages",
                    "{:,}".format(resources["messages"]) if measured else None),
               slot("From cache", "%s%%" % share if share is not None else None,
                    "share of prompt tokens served from cache - the only cache "
                    "claim the transcript supports")))


def render(state, entries):
    # One model call rather than five: each deck panel reads a different branch
    # of the same derivation, and cf_events reloads per reader.
    derived = cf_events.model()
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
            ("Scope grants", session.get("file_requests", 0)),
            ("Billed tokens", "{:,}".format(billed) if billed else None),
        ]
        blocks = [
            block("Governed session", "No stages and no spec gate: the "
                                      "session's own scope is the boundary.",
                  session_panel(session)),
            block("Session scope",
                  "Everything else in code or tests was denied.",
                  scope_table(session)),
        ]
    else:
        cards = pipeline_cards(state, blocked, billed, done_tasks)
        blocks = [
            block("The build journey", None, journey()),
            block("Tasks", "Which files each task was allowed to touch — the "
                           "chain from task to code to test.",
                  tasks_table(state)),
        ]
    blocks += [
        block("Governed layout", "The paths the gate policed for this run.",
              layout_table(state)),
        block("Approved commands",
              "The only strings QA is authorised to execute.",
              commands_table(state)),
        block("Run intelligence",
              "Derived in cf_events.py during the run - the same figures the "
              "live storyboard draws, in the past tense.",
              intel_deck(derived.get("twin") or {}, derived.get("arena") or {},
                         derived.get("governance") or {})),
        block("Stage profile",
              "Durations from the audit trail's own timestamps; turns and "
              "tokens from the harness transcript.",
              stage_profile_table(derived.get("timeline") or {})),
        block("Token usage",
              "Summed from the harness transcript, not self-reported.",
              resource_summary(derived.get("resources") or {})
              + usage_table(state)),
        block("Audit trail",
              "Every gate decision, newest first. %d entries." % len(entries),
              audit_table(entries)),
    ]
    return TEMPLATE % (CSS, value(state.get("idea")), byline(state),
                       "".join(pair(k, v) for k, v in cards),
                       "".join(blocks))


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
    score = state.get("spec_score")
    return [
        ("Stage", state.get("stage", "idle")),
        ("Spec score", None if score is None else spec_score_card(score)),
        ("Spec approved", "yes" if state.get("spec_approved") else "not yet"),
        ("Tasks done", "%d/%d" % (done_tasks, len(state.get("tasks", [])))),
        ("QA heal loops", "%s/3" % state.get("qa_loops", 0)),
        ("Hook blocks", blocked),
        ("Spec hash", (spec_hash[:10] + "…") if spec_hash else None),
        ("Billed tokens", "{:,}".format(billed) if billed else None),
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
