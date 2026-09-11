#!/usr/bin/env python3
"""cf_events.py - the Command Center's event model.

The audit trail is already a complete, timestamped, append-only record of
everything that happened in a run. It was built to prove governance, not to
drive a UI, but it turns out to be exactly the right shape for one: every gate
decision, stage transition, task boundary, approval and scope grant is in there
with an actor and a timestamp. Replay is therefore not a feature anyone has to
build - it is a rendering of a recording that already exists.

This module turns that trail into a normalised event stream a front end can
consume, and derives the views the Command Center needs:

    events()      one flat stream, ordered, with stage attribution and severity
    graph()       the war-room node states, from real stage transitions
    governance()  every intercept, with actor / action / target / reason
    timeline()    stage spans with measured durations
    resources()   token usage per model and per stage
    twin()        the project digital twin, from the derived context indices

Two rules this module will not break, because they are what the dashboard
exists to demonstrate:

  * **Nothing is invented.** If a number was never measured, it is absent and
    the UI says so. A confidence score nobody recorded would be a figure a model
    reported about itself, which is the precise thing CrunchFlow claims not to
    put on a dashboard.
  * **Nothing is written.** This is a reader. It opens state.json, audit.jsonl
    and the context indices, and it opens nothing for writing - so it cannot be
    a route around the gate, and it is safe to run at any stage by any actor.

Usage:
  python cf_events.py                 # human summary
  python cf_events.py --json          # the whole model, for a renderer
  python cf_events.py --since 42      # only events after seq 42 (live polling)
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

SCHEMA = 1

# The pipeline as the war room draws it. `lane` groups the three architects so
# the graph can render them side by side without hard-coding their names.
PIPELINE = [
    {"id": "analyst", "label": "Analyst", "role": "Requirements", "lane": 0},
    {"id": "architects", "label": "Architects", "role": "Compete ×3", "lane": 1},
    {"id": "judge", "label": "Judge", "role": "Merge + score", "lane": 2},
    {"id": "awaiting_approval", "label": "Human Gate", "role": "Approval", "lane": 3},
    {"id": "planner", "label": "Planner", "role": "Shard + scope", "lane": 4},
    {"id": "developer", "label": "Developer", "role": "TDD", "lane": 5},
    {"id": "qa", "label": "QA", "role": "Adversarial", "lane": 6},
    {"id": "release", "label": "Release", "role": "Report", "lane": 7},
]
STAGE_IDS = [node["id"] for node in PIPELINE]

# event -> (kind, severity, human title). Severity drives colour, kind drives
# which panel an event lands in.
EVENT_MAP = {
    "PIPELINE_STARTED": ("meta", "info", "Run started"),
    "PIPELINE_ENDED": ("meta", "ok", "Run ended"),
    "SESSION_STARTED": ("session", "info", "Governed session started"),
    "SESSION_ENDED": ("session", "ok", "Governed session closed"),
    "STAGE": ("stage", "info", "Stage"),
    "STAGE_FORCED": ("stage", "warn", "Stage forced"),
    "REQUIREMENTS": ("human", "info", "Requirements captured"),
    "DESIGNS_SAVED": ("stage", "ok", "Designs saved"),
    "SPEC_SCORE": ("spec", "info", "Spec scored"),
    "SPEC_LINT": ("spec", "info", "Spec linted"),
    "SPEC_APPROVED": ("spec", "ok", "Spec approved by human"),
    "APPROVED_COMMANDS": ("spec", "ok", "Commands authorised"),
    "TASK_STARTED": ("task", "info", "Task started"),
    "TASK_DONE": ("task", "ok", "Task complete"),
    "REQUEST_FILE": ("governance", "warn", "Scope extended"),
    "ALLOWED": ("governance", "ok", "Write allowed"),
    "BLOCKED": ("governance", "deny", "Write DENIED"),
    "ESCAPE_HATCH": ("governance", "warn", "Ungoverned write (logged)"),
    "GATE_ERROR": ("governance", "critical", "Gate could not evaluate"),
    "QA_LOOP": ("qa", "warn", "QA heal loop"),
    "QA_AUTHORED": ("qa", "info", "QA tests authored"),
    "VERDICT": ("qa", "info", "QA verdict"),
    "USAGE": ("usage", "info", "Usage refreshed"),
    "MUTATION": ("qa", "warn", "Mutation applied"),
    "MUTATION_RESULT": ("qa", "info", "Mutation outcome"),
    "TDD": ("task", "info", "TDD phase"),
}

# "Write src/app.py (task T1)"  /  "Write src/app.py - no approved spec"
# "Bash redirect src/app.py - ..."  /  "session Write src/api/x.py"
TOOL_TARGET_RE = re.compile(
    r"^(?:session\s+)?(?P<tool>Write|Edit|MultiEdit|NotebookEdit|Bash)\s+"
    r"(?:(?P<construct>[\w :>-]+?)\s+)?(?P<target>[^\s]+?)"
    r"(?:\s+\((?P<context>[^)]*)\))?(?:\s+-\s+(?P<reason>.*))?$")
STAGE_ARROW_RE = re.compile(r"^(?P<src>\S+)\s*->\s*(?P<dst>\S+)$")
VERDICT_RE = re.compile(r"^(PASS|FAIL)\b\s*-?\s*(?P<rest>.*)$", re.IGNORECASE)
GRANT_RE = re.compile(r"^(?P<path>\S+) added to (?P<task>\S+) allowed_files "
                      r"\(grant (?P<n>\d+/\d+)\)\s*-\s*reason:\s*(?P<reason>.*)$")


def _seconds(a, b):
    start, end = common._ts(a), common._ts(b)
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds()))


def load(cwd=None):
    """(state, audit entries). Neither is required to exist."""
    base = cwd or os.getcwd()
    try:
        with open(common.state_path(base), "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    return state, common.read_audit(base, state=state)


def classify(entry, stage):
    """One audit line -> one normalised event."""
    event = entry.get("event") or "UNKNOWN"
    kind, severity, title = EVENT_MAP.get(event, ("meta", "info", event.title()))
    detail = entry.get("detail") or ""
    out = {
        "ts": entry.get("ts"),
        "event": event,
        "actor": entry.get("actor") or "system",
        "kind": kind,
        "severity": severity,
        "title": title,
        "detail": detail,
        "stage": stage,
        "target": None,
        "reason": None,
        "tool": None,
        "context": None,
    }

    if kind == "governance":
        match = TOOL_TARGET_RE.match(detail)
        if match:
            out["tool"] = match.group("tool")
            out["target"] = match.group("target")
            out["reason"] = match.group("reason")
            out["context"] = match.group("context")
            construct = match.group("construct")
            if construct:
                out["tool"] = "%s %s" % (out["tool"], construct.strip())
        if event == "REQUEST_FILE":
            grant = GRANT_RE.match(detail)
            if grant:
                out["target"] = grant.group("path")
                out["reason"] = grant.group("reason")
                out["context"] = "%s · grant %s" % (grant.group("task"),
                                                    grant.group("n"))
        if event == "BLOCKED":
            out["title"] = "GOVERNANCE INTERCEPT"
    elif event in ("STAGE", "STAGE_FORCED"):
        arrow = STAGE_ARROW_RE.match(detail.strip())
        if arrow:
            out["target"] = arrow.group("dst")
            out["context"] = arrow.group("src")
            out["title"] = "%s → %s" % (arrow.group("src"), arrow.group("dst"))
    elif event == "VERDICT":
        verdict = VERDICT_RE.match(detail.strip())
        if verdict:
            passed = verdict.group(1).upper() == "PASS"
            out["severity"] = "ok" if passed else "deny"
            out["title"] = "QA verdict: %s" % verdict.group(1).upper()
            out["reason"] = verdict.group("rest")
    elif event in ("TASK_STARTED", "TASK_DONE"):
        out["target"] = detail.split(":")[0].split("|")[0].strip()
    return out


def events(cwd=None, since=0):
    """The whole run as one ordered stream, with stage attribution."""
    state, entries = load(cwd)
    stage, started, out = "idle", None, []
    for index, entry in enumerate(entries):
        if entry.get("event") == "PIPELINE_STARTED":
            started = entry.get("ts")
        event = classify(entry, stage)
        event["seq"] = index + 1
        event["elapsed"] = _seconds(started, entry.get("ts")) if started else None
        out.append(event)
        # The stage an event belongs to is the stage in effect when it happened,
        # so a transition's own event still reads as part of the stage it left.
        if entry.get("event") in ("STAGE", "STAGE_FORCED") and event["target"]:
            stage = event["target"]
    del state
    return [e for e in out if e["seq"] > since]


def graph(cwd=None):
    """War-room nodes. State comes from real transitions, never from guesses."""
    state, entries = load(cwd)
    current = state.get("stage", "idle")
    failed = current == "failed"
    visited, entered = [], {}
    for entry in entries:
        if entry.get("event") not in ("STAGE", "STAGE_FORCED"):
            continue
        arrow = STAGE_ARROW_RE.match((entry.get("detail") or "").strip())
        if not arrow:
            continue
        stage = arrow.group("dst")
        entered.setdefault(stage, entry.get("ts"))
        if stage not in visited:
            visited.append(stage)

    order = STAGE_IDS.index(current) if current in STAGE_IDS else -1
    nodes = []
    for node in PIPELINE:
        position = STAGE_IDS.index(node["id"])
        if node["id"] == current:
            status = "failed" if failed else "active"
        elif node["id"] in entered or (order >= 0 and position < order):
            status = "done"
        elif node["id"] == "awaiting_approval" and not state.get("spec_approved") \
                and current == "awaiting_approval":
            status = "blocked"
        else:
            status = "waiting"
        nodes.append(dict(node, status=status, entered=entered.get(node["id"])))

    # The architect lane is three parallel agents; the graph draws them as such.
    designs = []
    for entry in entries:
        if entry.get("event") == "DESIGNS_SAVED":
            designs = [p.strip() for p in (entry.get("detail") or "").split(",")
                       if p.strip()]
    lenses = []
    for path in designs:
        name = os.path.basename(path)
        lens = name[len("design-"):-len(".md")] if name.startswith("design-") else name
        lenses.append({"lens": lens, "design": path})
    return {"nodes": nodes, "current": current, "architects": lenses,
            "pipeline_active": bool(state.get("pipeline_active")),
            "spec_approved": bool(state.get("spec_approved"))}


def governance(cwd=None):
    """Every gate decision, plus the counts that make the story legible."""
    stream = [e for e in events(cwd) if e["kind"] == "governance"]
    counts = {}
    for event in stream:
        counts[event["event"]] = counts.get(event["event"], 0) + 1
    return {
        "events": stream,
        "counts": counts,
        "denied": counts.get("BLOCKED", 0),
        "allowed": counts.get("ALLOWED", 0),
        "grants": counts.get("REQUEST_FILE", 0),
        "escape_hatch": counts.get("ESCAPE_HATCH", 0),
        "gate_errors": counts.get("GATE_ERROR", 0),
    }


def timeline(cwd=None):
    """Stage spans with measured durations, plus turns where they were recorded."""
    state, entries = load(cwd)
    rows = common.stage_timings(entries)
    history = state.get("usage_history") or []
    turns = {}
    for previous, current in zip(history, history[1:]):
        delta = current.get("messages", 0) - previous.get("messages", 0)
        tokens = current.get("tokens", 0) - previous.get("tokens", 0)
        if delta <= 0 and tokens <= 0:
            continue
        stage = previous.get("stage", "idle")
        seen_turns, seen_tokens = turns.get(stage, (0, 0))
        turns[stage] = (seen_turns + max(0, delta), seen_tokens + max(0, tokens))
    total = sum(row[1] for row in rows) or 1
    return {
        "spans": [{"stage": stage, "seconds": seconds, "visits": visits,
                   "share": round(100.0 * seconds / total, 1),
                   "turns": turns.get(stage, (0, 0))[0] or None,
                   "tokens": turns.get(stage, (0, 0))[1] or None}
                  for stage, seconds, visits in rows],
        "total_seconds": sum(row[1] for row in rows),
        "measured": bool(rows),
        "turns_measured": bool(turns),
    }


def resources(cwd=None):
    """Token usage. Per MODEL, because that is what the transcript records.

    Per-AGENT attribution does not exist: the harness transcript does not say
    which subagent produced a message. usage_history gives per-STAGE deltas,
    which is the closest honest thing, and it is reported as such.
    """
    state, _entries = load(cwd)
    usage = state.get("usage") or {}
    models = []
    for name, counters in sorted(usage.items()):
        models.append({
            "model": name,
            "messages": counters.get("messages", 0),
            "input": counters.get("input", 0),
            "output": counters.get("output", 0),
            "cache_read": counters.get("cache_read", 0),
            "cache_write": counters.get("cache_write", 0),
            "billed": counters.get("input", 0) + counters.get("output", 0),
        })
    cached = sum(m["cache_read"] for m in models)
    billed = sum(m["billed"] for m in models)
    return {
        "models": models,
        "billed": billed,
        "messages": sum(m["messages"] for m in models),
        "cache_read": cached,
        # Share of prompt tokens served from cache, which is the only cache
        # statement the transcript actually supports.
        "cache_share": round(100.0 * cached / (cached + sum(m["input"] for m in models)), 1)
        if (cached or billed) else None,
        "by_stage": timeline(cwd)["spans"],
        "measured": bool(models),
        "source": state.get("usage_source"),
    }


def twin(cwd=None):
    """The project digital twin, from the derived context indices."""
    base = cwd or os.getcwd()
    state, _entries = load(base)
    context = os.path.join(common.state_dir(base), "context")

    def index(name):
        try:
            with open(os.path.join(context, name), "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    requirements = index("requirements.json")
    tasks = index("tasks.json")
    symbols = index("symbols.json")

    files = symbols.get("files") or []
    code = [f for f in files if f.get("kind") == "code"]
    tests = [f for f in files if f.get("kind") in ("test", "qa_test")]
    qa_tests = [f for f in files if f.get("kind") == "qa_test"]
    task_rows = tasks.get("tasks") or state.get("tasks") or []
    done = [t for t in task_rows
            if (t.get("state", {}) or {}).get("status", t.get("status")) == "done"]

    criteria = requirements.get("acceptance_criteria") or []
    covered = set()
    for ac_id, owners in ((tasks.get("relationships") or {})
                          .get("ac_to_task") or {}).items():
        if owners:
            covered.add(ac_id)

    return {
        "available": bool(files or task_rows or criteria),
        "requirements": len(requirements.get("requirements") or []),
        "criteria": len(criteria),
        "criteria_covered": len(covered),
        "coverage": round(100.0 * len(covered) / len(criteria), 1) if criteria else None,
        "tasks": len(task_rows),
        "tasks_done": len(done),
        "code_files": len(code),
        "test_files": len(tests),
        "qa_test_files": len(qa_tests),
        "lines": sum(f.get("lines") or 0 for f in code),
        "test_lines": sum(f.get("lines") or 0 for f in tests),
        "symbols": sum(len(f.get("signatures") or []) for f in files),
        "shared_files": (tasks.get("relationships") or {}).get("shared_files") or [],
        "affinity": tasks.get("affinity") or {},
        "files": [{"path": f["path"], "kind": f.get("kind"),
                   "lines": f.get("lines"),
                   "symbols": len(f.get("signatures") or [])}
                  for f in sorted(files, key=lambda f: f["path"])],
    }


def arena(cwd=None):
    """The architect tournament, from what was actually recorded.

    Confidence, progress and self-assessed trade-offs are NOT here, because
    nothing records them. Inventing them would put a number on the dashboard
    that a model reported about itself, which is the one thing this project
    says it does not do. The panel shows the designs, the measured spec lint
    and the score - and says plainly what is not measured.
    """
    state, _entries = load(cwd)
    lint = state.get("spec_lint") or {}
    return {
        "lenses": graph(cwd)["architects"],
        "spec_score": state.get("spec_score"),
        "measured_score": lint.get("measured_score"),
        "measured_max": lint.get("measured_max"),
        "judged_points": lint.get("judged_points"),
        "failed_checks": lint.get("failed_checks") or [],
        "traceability": lint.get("traceability"),
        "unmeasured": ["confidence", "progress", "self-assessed trade-offs"],
    }


def model(cwd=None, since=0):
    """Everything the Command Center renders, in one payload."""
    state, entries = load(cwd)
    session = state.get("governed") or {}
    return {
        "schema": SCHEMA,
        "generated_from": {"audit_entries": len(entries),
                           "state": bool(state)},
        "run": {
            "idea": state.get("idea"),
            "mode": state.get("mode"),
            "stage": state.get("stage", "idle"),
            "active": bool(state.get("pipeline_active")),
            "started": state.get("started"),
            "finished": state.get("finished"),
            "spec_approved": bool(state.get("spec_approved")),
            "spec_sha256": state.get("spec_sha256"),
            "spec_score": state.get("spec_score"),
            "qa_loops": state.get("qa_loops", 0),
            "session": {"active": bool(session.get("active")),
                        "intent": session.get("intent"),
                        "scope": session.get("scope") or []} if session else None,
        },
        "events": events(cwd, since=since),
        "graph": graph(cwd),
        "governance": governance(cwd),
        "timeline": timeline(cwd),
        "resources": resources(cwd),
        "twin": twin(cwd),
        "arena": arena(cwd),
    }


def main():
    parser = argparse.ArgumentParser(
        prog="cf_events.py",
        description="Normalise the audit trail into the Command Center event model.")
    parser.add_argument("--json", action="store_true", help="the whole model")
    parser.add_argument("--since", type=int, default=0,
                        help="only events after this seq (live polling)")
    args = parser.parse_args()

    data = model(since=args.since)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0

    run, gov = data["run"], data["governance"]
    print("run        %s (%s) - stage %s"
          % (run["idea"] or "(none)", run["mode"] or "-", run["stage"]))
    print("events     %d" % len(data["events"]))
    print("governance %d allowed, %d DENIED, %d grants, %d escape-hatch"
          % (gov["allowed"], gov["denied"], gov["grants"], gov["escape_hatch"]))
    print("timeline   %ds across %d stages%s"
          % (data["timeline"]["total_seconds"], len(data["timeline"]["spans"]),
             "" if data["timeline"]["turns_measured"] else " (no turn counts yet)"))
    print("resources  %d billed tokens across %d model(s)"
          % (data["resources"]["billed"], len(data["resources"]["models"])))
    twin_data = data["twin"]
    if twin_data["available"]:
        print("twin       %d code / %d test files, %d tasks (%d done), coverage %s"
              % (twin_data["code_files"], twin_data["test_files"],
                 twin_data["tasks"], twin_data["tasks_done"],
                 "%s%%" % twin_data["coverage"] if twin_data["coverage"] is not None
                 else "n/a"))
    else:
        print("twin       no context index yet - run cf_index.py build")
    return 0


if __name__ == "__main__":
    sys.exit(main())
