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
    "RECEIPT_ISSUED": ("meta", "ok", "Run receipt issued"),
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
    "TDD_RED": ("task", "ok", "Red for the right reason - tests frozen"),
    "TDD_RED_REFUSED": ("task", "deny", "Red refused"),
    "TDD_PROVEN": ("task", "ok", "TDD proven - green, and red again on revert"),
    "TDD_PROOF_REFUSED": ("task", "deny", "TDD proof refused"),
    "TDD_UNPROVEN": ("task", "warn", "Task completed without a TDD proof"),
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

# The Judge's template writes "Base design: <lens> - merged with: <what>".
# Three dash characters are in play because the template uses an em dash and a
# hand-edited spec carries whatever its author typed.
BASE_DESIGN_RE = re.compile(
    r"^Base design:\s*(?P<lens>[A-Za-z][\w-]*)"
    r"(?:\s*[-—–]\s*merged with:\s*(?P<merged>.*?))?\s*$",
    re.IGNORECASE | re.MULTILINE)

LENSES = ("speed", "simplicity", "scalability")

# Events that interrupt the story. ALLOWED is the normal case and belongs in
# the rail; these are the ones the spine stops for.
MOMENT_EVENTS = ("BLOCKED", "REQUEST_FILE", "ESCAPE_HATCH", "GATE_ERROR")

# TOOL_TARGET_RE models the common shapes and returns nothing for the rest -
# "Write docs/02-spec.md frozen (approved=True, stage=planner)" is one it does
# not match, because a bare word follows the path. A moment that cannot name
# the file the gate protected is not worth showing, so this reads the first
# token after the tool name as a last resort. Deliberately separate from
# TOOL_TARGET_RE: that expression is shared with the governance panel and its
# precision is the reason its reasons are trustworthy.
FALLBACK_TARGET_RE = re.compile(
    r"^(?:session\s+)?(?:Write|Edit|MultiEdit|NotebookEdit|Bash)\s+(?P<target>\S+)")


def _seconds(a, b):
    start, end = common._ts(a), common._ts(b)
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds()))


def load(cwd=None, data=None):
    """(state, audit entries). Neither is required to exist.

    `data` is an already-loaded (state, entries) pair, handed in whole instead
    of read from `cwd`. It is how an archived run becomes readable without the
    archive changing shape: `reset` files a run away as `state-<stamp>.json`
    beside `state-<stamp>-audit.jsonl`, and no value of `cwd` can make
    `common.state_path()` resolve to those names. The caller resolves them -
    `archived()` below does it - and every derivation downstream runs on the
    pair exactly as it runs on a live one.

    The rule that keeps this honest: when `data` is given, NOTHING on disk is
    consulted, here or in any reader that threads it. A derivation that fell
    back to the live project would quietly mix this project's documents into
    another run's figures, and a wrong number is worse than a missing one.
    """
    if data is not None:
        state, entries = data
        return (state if isinstance(state, dict) else {}), list(entries or [])
    base = cwd or os.getcwd()
    try:
        with open(common.state_path(base), "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    return state, common.read_audit(base, state=state)


def _config_for(base, data, state):
    """The layout this run was actually held to.

    A live run reads `.crunchflow/config.json`; an archived one carries its own
    config inside the state it was filed away with, which is the layout that run
    was governed under rather than whatever the project uses now.
    """
    if data is None:
        return common.load_config(base)
    config = dict(common.DEFAULT_CONFIG)
    carried = state.get("config")
    if isinstance(carried, dict):
        config.update({k: v for k, v in carried.items() if v is not None})
    return config


def archive_dir(cwd=None):
    """Where `cf_state.py reset` files completed runs."""
    return os.path.join(common.state_dir(cwd or os.getcwd()), "archive")


def archives(cwd=None):
    """Archived runs, newest first: {stamp, state_path, audit_path, audit}.

    Reads the layout `reset` already writes and renames nothing. `audit` is
    False when a run was filed without its trail - three separate replaces mean
    a crash between them leaves exactly that, and it is reported rather than
    smoothed over.
    """
    base = archive_dir(cwd)
    try:
        names = sorted(os.listdir(base), reverse=True)
    except OSError:
        return []
    out = []
    for name in names:
        if not (name.startswith("state-") and name.endswith(".json")):
            continue
        if name.endswith("-receipt.json"):
            continue      # the run's receipt, filed beside it - not a run
        stem = name[:-len(".json")]
        trail = os.path.join(base, stem + "-audit.jsonl")
        out.append({"stamp": stem[len("state-"):],
                    "state_path": os.path.join(base, name),
                    "audit_path": trail,
                    "audit": os.path.isfile(trail)})
    return out


def archived(state_path):
    """(state, entries) for one archived run, ready to hand to any reader.

    The trail is the sibling `-audit.jsonl` the same `reset` wrote. A run filed
    without one still loads: its state is real, and the derivations that need
    the trail will report nothing rather than inventing a run with no events.
    """
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    entries = []
    stem = state_path[:-len(".json")] if state_path.endswith(".json") else state_path
    try:
        with open(stem + "-audit.jsonl", "r", encoding="utf-8",
                  errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue      # a torn line loses one event, never the trail
                if isinstance(entry, dict):
                    entries.append(common.display_entry(entry))
    except OSError:
        entries = list(state.get("audit") or [])
    return state, entries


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
    elif event in ("TASK_STARTED", "TASK_DONE", "TDD_RED", "TDD_RED_REFUSED", "TDD_PROVEN",
                   "TDD_PROOF_REFUSED", "TDD_UNPROVEN"):
        out["target"] = detail.split(":")[0].split("|")[0].strip()
    return out


def events(cwd=None, since=0, data=None):
    """The whole run as one ordered stream, with stage attribution."""
    state, entries = load(cwd, data)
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


def graph(cwd=None, data=None):
    """War-room nodes. State comes from real transitions, never from guesses."""
    state, entries = load(cwd, data)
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


def governance(cwd=None, data=None):
    """Every gate decision, plus the counts that make the story legible."""
    stream = [e for e in events(cwd, data=data) if e["kind"] == "governance"]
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


def timeline(cwd=None, data=None):
    """Stage spans with measured durations, plus turns where they were recorded."""
    state, entries = load(cwd, data)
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


def resources(cwd=None, data=None):
    """Token usage. Per MODEL, because that is what the transcript records.

    Per-AGENT attribution does not exist: the harness transcript does not say
    which subagent produced a message. usage_history gives per-STAGE deltas,
    which is the closest honest thing, and it is reported as such.
    """
    state, _entries = load(cwd, data)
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
        "by_stage": timeline(cwd, data)["spans"],
        "measured": bool(models),
        "source": state.get("usage_source"),
    }


def twin(cwd=None, data=None):
    """The project digital twin, from the derived context indices.

    The indices are the one part of a run that injection cannot carry: `reset`
    files them under `state-<stamp>-context/`, and the injected pair is state
    and trail. An archived run therefore reports an empty twin rather than the
    live project's index, and every slot fed from it reads as not measured.
    """
    base = cwd or os.getcwd()
    state, _entries = load(base, data)
    context = os.path.join(common.state_dir(base), "context")
    # Captured outside the closure on purpose: `index` binds its own `data` from
    # json.load, so reading the parameter by that name inside it would shadow.
    injected = data is not None

    def index(name):
        if injected:
            return {}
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


def arena(cwd=None, data=None):
    """The architect tournament, from what was actually recorded.

    Confidence, progress and self-assessed trade-offs are NOT here, because
    nothing records them. Inventing them would put a number on the dashboard
    that a model reported about itself, which is the one thing this project
    says it does not do. The panel shows the designs, the measured spec lint
    and the score - and says plainly what is not measured.
    """
    state, _entries = load(cwd, data)
    lint = state.get("spec_lint") or {}
    return {
        "lenses": graph(cwd, data)["architects"],
        "spec_score": state.get("spec_score"),
        "measured_score": lint.get("measured_score"),
        "measured_max": lint.get("measured_max"),
        "judged_points": lint.get("judged_points"),
        "failed_checks": lint.get("failed_checks") or [],
        "traceability": lint.get("traceability"),
        "unmeasured": ["confidence", "progress", "self-assessed trade-offs"],
    }


def _doc_text(base, key, data=None):
    """One of the pipeline's documents, or None if it has not been written.

    None for every injected run: `reset` archives state, trail and context, and
    leaves `docs/` where it is, so an archived run's documents are not
    addressable. Reading the live project's copy here would report this
    project's requirement count as that run's, which is the failure this whole
    read path is arranged to avoid.
    """
    if data is not None:
        return None
    rel = common.doc_paths(common.load_config(base)).get(key)
    if not rel:
        return None
    return common.read_text(os.path.join(base, *rel.split("/")))


def _count_bullets(text, heading):
    """Bullets under a `## <heading>` section. The scope fence, counted."""
    total, inside = 0, False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            inside = heading.lower() in stripped.lower()
            continue
        if inside and stripped[:1] in ("-", "*"):
            total += 1
    return total


def brief_stats(cwd=None, data=None):
    """What the Analyst wrote down, counted from the brief itself.

    The brief carries requirements, not acceptance criteria, so "edge cases"
    here means requirements whose own text exercises an edge - FR-2 "rejects a
    non-positive amount with HTTP 400" does, FR-1 "stores an expense" does not.
    That is a real property of the brief rather than a number about it.
    """
    text = _doc_text(cwd or os.getcwd(), "brief", data)
    if text is None:
        return {"requirements": None, "edge_requirements": None,
                "non_goals": None}
    requirements = common.fr_entries(text)
    return {
        "requirements": len(requirements),
        "edge_requirements": sum(1 for body in requirements.values()
                                 if common.is_edge(body)),
        "non_goals": _count_bullets(text, "Non-goals"),
    }


def spec_stats(cwd=None, data=None):
    """The merged spec's acceptance criteria, and how many exercise an edge."""
    text = _doc_text(cwd or os.getcwd(), "spec", data)
    if text is None:
        return {"criteria": None, "edge_criteria": None, "lines": None}
    criteria = common.ac_entries(text)
    return {
        "criteria": len(criteria),
        "edge_criteria": sum(1 for body in criteria.values()
                             if common.is_edge(body)),
        "lines": len(text.splitlines()),
    }


def merge_decision(cwd=None, data=None):
    """Which design won and what was grafted in - the Judge's own sentence.

    Read from the spec rather than recorded in state, because the Judge already
    writes it there and a second copy is a second thing that can disagree.
    """
    match = BASE_DESIGN_RE.search(
        _doc_text(cwd or os.getcwd(), "spec", data) or "")
    if not match:
        return {"winner": None, "merged": None}
    merged = (match.group("merged") or "").strip()
    return {"winner": match.group("lens").lower(), "merged": merged or None}


def designs(cwd=None, data=None):
    """The three tournament artifacts, as they exist on disk.

    An injected run reports all three as unsaved: the files are not archived,
    and the live project's copies belong to a different run.
    """
    base = cwd or os.getcwd()
    state, _entries = load(base, data)
    docs_root = _config_for(base, data, state).get("docs_root") or "docs"
    out = []
    for lens in LENSES:
        rel = "%s/design-%s.md" % (docs_root, lens)
        path = os.path.join(base, *rel.split("/"))
        saved = data is None and os.path.isfile(path)
        out.append({"lens": lens, "path": rel, "saved": saved,
                    "lines": common.count_lines(path) if saved else None})
    return out


def _headline(stage, denied, granted):
    """One sentence a viewer reads in a second, in the story's own terms."""
    opening = {
        "awaiting_approval": "A write was attempted before approval",
        "planner": "The approved spec is frozen",
        "developer": "A write landed outside the task's scope",
        "qa": "QA tried to edit the code it was grading",
    }.get(stage, "The gate intervened")
    parts = [opening]
    if denied:
        parts.append("%d denied" % denied)
    if granted:
        parts.append("%d granted" % granted)
    return " · ".join(parts)


def moments(cwd=None, upto=None, data=None):
    """Governance intercepts, grouped into the beats they actually form.

    Consecutive entries within the same STAGE collapse into one moment. Neither
    the actor nor the reason can be the key, and the audit trail is the reason
    why: QA's four attempts arrive as three different actors, because the gate
    names the construct it caught ("hook", "hook(bash:sed -i)",
    "hook(bash:python -c)"), and the developer's out-of-scope write is denied by
    "hook" while the exception it then requests is recorded against
    "developer". Those are four actor strings and three reasons describing two
    beats. The stage is what a viewer is actually watching, so the stage is what
    groups them; every actor, tool and reason survives on the entries.
    """
    out = []
    for event in events(cwd, data=data):
        if upto is not None and event["seq"] > upto:
            break
        if event["event"] not in MOMENT_EVENTS:
            continue
        target = event["target"]
        if target is None:
            fallback = FALLBACK_TARGET_RE.match(event["detail"] or "")
            target = fallback.group("target") if fallback else None
        entry = {"event": event["event"], "target": target,
                 "reason": event["reason"], "tool": event["tool"],
                 "actor": event["actor"], "context": event["context"],
                 "detail": event["detail"], "seq": event["seq"],
                 "ts": event["ts"]}
        last = out[-1] if out else None
        if last and last["stage"] == event["stage"]:
            last["entries"].append(entry)
        else:
            out.append({"stage": event["stage"], "seq": event["seq"],
                        "ts": event["ts"], "entries": [entry]})
    for moment in out:
        moment["actors"] = sorted({e["actor"] for e in moment["entries"]})
        moment["denied"] = sum(1 for e in moment["entries"]
                               if e["event"] in ("BLOCKED", "GATE_ERROR"))
        moment["granted"] = sum(1 for e in moment["entries"]
                                if e["event"] == "REQUEST_FILE")
        moment["headline"] = _headline(moment["stage"], moment["denied"],
                                       moment["granted"])
    return out


# The journey as the storyboard tells it. `idea` and `complete` are not stages
# the state machine knows about - they are the story's opening and closing
# frames, derived from PIPELINE_STARTED and PIPELINE_ENDED.
STORY = [
    {"id": "idea", "label": "Idea", "role": "The request"},
    {"id": "analyst", "label": "Analyst", "role": "Requirements"},
    {"id": "architects", "label": "Architects", "role": "Three designs compete"},
    {"id": "judge", "label": "Judge", "role": "Merge and score"},
    {"id": "awaiting_approval", "label": "Human Gate", "role": "Approval"},
    {"id": "planner", "label": "Planner", "role": "Shard and scope"},
    {"id": "developer", "label": "Developer", "role": "Test-first"},
    {"id": "qa", "label": "QA", "role": "Adversarial"},
    {"id": "release", "label": "Release", "role": "Report"},
    {"id": "complete", "label": "Complete", "role": "Shipped"},
]
STORY_IDS = [node["id"] for node in STORY]

# A board is a few kilobytes; a real run is tens of events. This caps a
# pathological trail so the embedded page stays openable.
FRAME_BUDGET = 1200

SHA_RE = re.compile(r"sha256=([0-9a-f]{64})")
COMMANDS_RE = re.compile(r"boot=(?P<boot>.*?);\s*test=(?P<test>.*)$")
LOOP_RE = re.compile(r"heal loop (?P<n>\d+)/(?P<max>\d+)")


def _slot(key, value, hint=None, mono=False):
    """One readable fact. `value` of None means nobody measured it.

    `mono` marks a value that is an identifier rather than a quantity - a
    sha256, a command, a task id. They are set in the monospace face at text
    size, because a 64-character hash rendered as a headline number is a
    headline number nobody can read.
    """
    return {"k": key, "v": value, "hint": hint, "mono": mono}


class _Fold(object):
    """What the event prefix has announced, and nothing it has not.

    state.json is always "now". A replay frame at event N that read it would
    show a viewer the future - an approved spec before the approval, a task
    count before the planner ran. So everything the prefix can announce is
    taken from the prefix, and state.json is consulted only once the prefix has
    said the corresponding thing happened.
    """

    def __init__(self):
        self.entered = {}
        self.current = "idle"
        self.started = None
        self.ended = None
        self.failed = False
        self.last_ts = None
        self.clarifications = None
        self.designs_saved = False
        self.spec_score = None
        self.spec_sha = None
        self.approved_at = None
        self.commands = {}
        self.tasks_started = []
        self.tasks_done = []
        self.current_task = None
        self.writes = {"code": [], "test": [], "qa_test": []}
        self.denied = 0
        self.grants = 0
        self.qa_loops = 0
        self.qa_loop_max = None
        self.qa_authored = 0
        self.mutations = 0
        self.mutations_caught = 0
        self.verdict = None
        self.usage_seen = False

    def feed(self, event, config):
        name, detail = event["event"], event["detail"] or ""
        self.last_ts = event["ts"] or self.last_ts
        if name == "PIPELINE_STARTED":
            self.started = event["ts"]
        elif name == "PIPELINE_ENDED":
            self.ended = event["ts"]
            self.failed = "fail" in detail.lower()
        elif name in ("STAGE", "STAGE_FORCED") and event["target"]:
            self.current = event["target"]
            self.entered.setdefault(event["target"], event["ts"])
        elif name == "REQUIREMENTS":
            self.clarifications = detail
        elif name == "DESIGNS_SAVED":
            self.designs_saved = True
        elif name == "SPEC_SCORE":
            self.spec_score = common._int(detail.strip())
        elif name == "SPEC_APPROVED":
            match = SHA_RE.search(detail)
            self.spec_sha = match.group(1) if match else None
            self.approved_at = event["ts"]
        elif name == "APPROVED_COMMANDS":
            match = COMMANDS_RE.search(detail)
            if match:
                self.commands = {"boot": match.group("boot").strip(),
                                 "test": match.group("test").strip()}
        elif name == "TASK_STARTED":
            task = event["target"]
            self.current_task = task
            if task and task not in self.tasks_started:
                self.tasks_started.append(task)
        elif name == "TASK_DONE":
            task = event["target"]
            if task and task not in self.tasks_done:
                self.tasks_done.append(task)
            self.current_task = None
        elif name == "ALLOWED":
            kind = common.classify_path(event["target"] or "", config)
            if kind in self.writes and event["target"] not in self.writes[kind]:
                self.writes[kind].append(event["target"])
        elif name in ("BLOCKED", "GATE_ERROR"):
            self.denied += 1
        elif name == "REQUEST_FILE":
            self.grants += 1
        elif name == "QA_LOOP":
            match = LOOP_RE.search(detail)
            if match:
                self.qa_loops = max(self.qa_loops, int(match.group("n")))
                self.qa_loop_max = int(match.group("max"))
            else:
                self.qa_loops += 1
        elif name == "QA_AUTHORED":
            self.qa_authored += 1
        elif name == "MUTATION":
            self.mutations += 1
        elif name == "MUTATION_RESULT":
            self.mutations_caught += 1 if "caught" in detail.lower() else 0
        elif name == "VERDICT":
            self.verdict = event
        elif name == "USAGE":
            self.usage_seen = True

    def index(self):
        """Where the story has got to, on STORY's own ordering."""
        if self.current == "done" or self.ended:
            return STORY_IDS.index("complete")
        if self.current in STORY_IDS:
            return STORY_IDS.index(self.current)
        return 0 if self.started else -1

    def passed(self, stage):
        return self.index() > STORY_IDS.index(stage)

    def last_stage(self):
        """The real stage the run was in last - where a failure belongs."""
        entered = [s for s in STORY_IDS if s in self.entered]
        return entered[-1] if entered else "idea"


def _card_state(node, fold, spec_approved):
    """waiting | running | complete | failed | blocked - never a guess."""
    stage = node["id"]
    if stage == "idea":
        return "complete" if fold.started else "waiting"
    if stage == "complete":
        if fold.failed:
            return "failed"
        return "complete" if fold.ended else "waiting"
    reached = stage in fold.entered or fold.passed(stage)
    # Once the run has stopped nothing is still running. The stage it stopped
    # in wears the failure; everything it got through stands as complete.
    if fold.ended or fold.current == "failed":
        if fold.failed and stage == fold.last_stage():
            return "failed"
        return "complete" if reached else "waiting"
    if fold.current == stage:
        # The gate is the one stage whose running state is a held breath: it is
        # waiting on a human, which is a different thing from working.
        if stage == "awaiting_approval" and not spec_approved:
            return "blocked"
        return "running"
    return "complete" if fold.passed(stage) else "waiting"


def storyboard(cwd=None, upto=None, data=None):
    """The whole story as of event `upto`: stages, moments, growth, clock.

    Pure: the same audit trail and the same `upto` always produce the same
    board, with no wall-clock and no randomness. That is what lets a replay
    frame be the very frame the live view passed through.
    """
    base = cwd or os.getcwd()
    state, entries = load(base, data)
    config = _config_for(base, data, state)

    stream = [e for e in events(base, data=data)
              if upto is None or e["seq"] <= upto]
    fold = _Fold()
    for event in stream:
        fold.feed(event, config)

    spec_approved = fold.spec_sha is not None
    # A document's numbers appear at the moment the trail says it was finished,
    # never before: the files are on disk now, but the story has not got there.
    brief = (brief_stats(base, data) if fold.passed("analyst")
             else {"requirements": None, "edge_requirements": None,
                   "non_goals": None})
    spec = (spec_stats(base, data) if fold.passed("judge")
            else {"criteria": None, "edge_criteria": None, "lines": None})
    decision = (merge_decision(base, data) if fold.passed("judge")
                else {"winner": None, "merged": None})
    lenses = [dict(row, saved=row["saved"] and fold.designs_saved,
                   lines=row["lines"] if fold.designs_saved else None,
                   winner=(row["lens"] == decision["winner"]))
              for row in designs(base, data)]
    lint = state.get("spec_lint") or {}
    tasks_total = len(state.get("tasks") or []) if fold.passed("planner") else None
    # The only coverage figure CrunchFlow measures: acceptance criteria a task
    # claims, resolved by ID in the context index. Line coverage is measured
    # nowhere, so it is reported nowhere.
    twin_now = twin(base, data) if fold.passed("planner") else {}
    covered = ("%d/%d" % (twin_now["criteria_covered"], twin_now["criteria"])
               if twin_now.get("criteria") else None)
    files = fold.writes["code"]
    tests = fold.writes["test"]
    qa_tests = fold.writes["qa_test"]

    slots = {
        "idea": [_slot("Idea", state.get("idea"), mono=True),
                 _slot("Mode", state.get("mode"))],
        "analyst": [_slot("Requirements", brief["requirements"]),
                    _slot("Edge-case requirements", brief["edge_requirements"],
                          "requirements whose own text exercises an edge"),
                    _slot("Non-goals", brief["non_goals"])],
        "architects": [_slot("Designs", sum(1 for row in lenses if row["saved"])
                             if fold.designs_saved else None),
                       _slot("Winner", (decision["winner"] or "").title() or None)],
        "judge": [_slot("Spec score",
                        "%d/10" % fold.spec_score if fold.spec_score is not None
                        else None),
                  _slot("Measured",
                        "%s/%s" % (lint.get("measured_score"), lint.get("measured_max"))
                        if lint.get("measured_max") else None,
                        "the half a script decided, not the Judge"),
                  _slot("Acceptance criteria", spec["criteria"]),
                  _slot("Edge criteria", spec["edge_criteria"])],
        "awaiting_approval": [
            _slot("Spec sha256", fold.spec_sha, mono=True),
            _slot("Approved", "yes" if spec_approved else None),
            _slot("Boot command", fold.commands.get("boot"), mono=True),
            _slot("Test command", fold.commands.get("test"), mono=True)],
        "planner": [_slot("Tasks", tasks_total)],
        "developer": [_slot("Current task", fold.current_task, mono=True),
                      _slot("Tasks done",
                            "%d/%d" % (len(fold.tasks_done), tasks_total)
                            if tasks_total else None),
                      _slot("Files written", len(files) or None),
                      _slot("Tests written", len(tests) or None),
                      _slot("Scope exceptions", fold.grants or None)],
        "qa": [_slot("Criteria covered", covered,
                     "acceptance criteria a task claims - not line coverage, "
                     "which CrunchFlow does not measure"),
               _slot("QA tests", len(qa_tests) or None),
               _slot("Heal loops",
                     "%d/%d" % (fold.qa_loops, fold.qa_loop_max)
                     if fold.qa_loop_max else (fold.qa_loops or None)),
               _slot("Mutation",
                     "%d/%d caught" % (fold.mutations_caught, fold.mutations)
                     if fold.mutations else None),
               _slot("Verdict",
                     fold.verdict["title"].replace("QA verdict: ", "")
                     if fold.verdict else None)],
        "release": [_slot("Denied writes", fold.denied or None),
                    _slot("Billed tokens",
                          resources(base)["billed"] if fold.usage_seen else None)],
        "complete": [_slot("Finished", fold.ended, mono=True)],
    }

    stages = []
    for node in STORY:
        card = dict(node)
        card["state"] = _card_state(node, fold, spec_approved)
        card["entered"] = fold.entered.get(node["id"])
        card["slots"] = slots.get(node["id"], [])
        if node["id"] == "architects":
            card["lenses"] = lenses
        if node["id"] == "judge":
            card["merged"] = decision["merged"]
            card["failed_checks"] = lint.get("failed_checks") or []
        if node["id"] == "awaiting_approval":
            card["clarifications"] = fold.clarifications
        stages.append(card)

    spans = common.stage_timings(entries[:upto] if upto is not None else entries)
    return {
        "stages": stages,
        "moments": moments(base, upto=upto),
        "growth": {
            "requirements": brief["requirements"],
            "criteria": spec["criteria"],
            "tasks_done": len(fold.tasks_done),
            "tasks": tasks_total,
            "files": len(files),
            "tests": len(tests) + len(qa_tests),
            "denials": fold.denied,
        },
        "clock": {
            "started": fold.started,
            "now": fold.last_ts,
            "finished": fold.ended,
            "elapsed": _seconds(fold.started, fold.last_ts),
            "spans": [{"stage": stage, "seconds": seconds, "visits": visits}
                      for stage, seconds, visits in spans],
        },
        "run": {"idea": state.get("idea"), "mode": state.get("mode"),
                "stage": fold.current, "approved": spec_approved,
                "seq": stream[-1]["seq"] if stream else 0},
    }


def frames(cwd=None, budget=FRAME_BUDGET, data=None):
    """One board per event, so replay is the frames live already passed through.

    A board is a few kilobytes and a real run is tens of events, so frames are
    kept whole rather than diffed - the fidelity is worth more than the bytes,
    and a diff chain is a second way for replay to disagree with live. `budget`
    caps a pathological trail by dropping the OLDEST frames: a replay that
    starts late is a smaller lie than a page that will not load.
    """
    total = len(events(cwd, data=data))
    first = max(1, total - budget + 1)
    out = []
    for seq in range(first, total + 1):
        board = storyboard(cwd, upto=seq, data=data)
        out.append({"seq": seq, "ts": board["clock"]["now"], "board": board})
    return out


def model(cwd=None, since=0, with_frames=False, data=None):
    """Everything the page renders, in one payload.

    `frames` is opt-in: it is the largest thing here and a live poll wants
    the delta, not the whole recording. The page embeds it once at render
    time and the server offers it on its own route.
    """
    state, entries = load(cwd, data)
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
        "events": events(cwd, since=since, data=data),
        "graph": graph(cwd, data),
        "governance": governance(cwd, data),
        "timeline": timeline(cwd, data),
        "resources": resources(cwd, data),
        "twin": twin(cwd, data),
        "arena": arena(cwd, data),
        "storyboard": storyboard(cwd, data=data),
        "frames": frames(cwd, data=data) if with_frames else None,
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
