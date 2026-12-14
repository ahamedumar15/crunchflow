#!/usr/bin/env python3
"""cf_state.py — the ONLY writer of .crunchflow/state.json.

Every pipeline actor (orchestrator command, agents via Bash, the human via
/crunch-approve) mutates state through this CLI, so the gate hook and the
dashboard always read one consistent source of truth, and every mutation
lands in the audit trail.

Three things make this a state machine rather than a notepad:

  * **Legal transitions only.** `set-stage` refuses an edge that isn't in
    TRANSITIONS, so the pipeline's order lives in code, not in a prompt.
  * **Artifact preconditions.** A stage cannot start until the previous
    stage's artifact is actually on disk (no spec, no approval).
  * **Hash-bound approval.** `approve` records sha256(docs/02-spec.md); the
    gate denies code writes if that file later changes, so the build can only
    ever proceed against the exact bytes a human approved.

`set-stage --force` exists for human recovery and is audited as STAGE_FORCED.

All mutating commands run under .crunchflow/state.lock, so parallel agents —
e.g. the three architects — cannot lose each other's updates. The audit trail
itself is append-only (.crunchflow/audit.jsonl), never truncated, and
hash-chained: `verify-trail` names any entry that was edited, inserted or removed.

Usage:
  python cf_state.py init --idea "expense tracker" [--quick]
  python cf_state.py govern --intent "..." [--scope src/api,tests/api]
  python cf_state.py govern-end                   # close a governed session
  python cf_state.py show [--key stage]
  python cf_state.py show --projection orchestrator|status [--audit-tail N]
  python cf_state.py budgets                      # artifacts vs their budgets
  python cf_state.py config [--preset node|java|go|python] [--detect]
                            [--code-roots a,b] [--test-roots c] ...
  python cf_state.py set-stage <stage> [--force --by NAME]
  python cf_state.py spec-score <n>
  python cf_state.py approve --by NAME            # HUMAN gate - hash-binds the spec
  python cf_state.py verify-spec                  # does the spec still match approval?
  python cf_state.py verify-trail [--file P]      # is the audit hash chain unbroken?
  python cf_state.py receipt                      # (re)issue the run receipt
  python cf_state.py verify-receipt [--file R] [--trail T]  # receipt vs trail vs spec
  python cf_state.py commands [--key boot|test]    # what approval authorised QA to run
  python cf_state.py start-task --id T1 --title "..." --files "src/a.py,tests/test_a.py"
  python cf_state.py complete-task [--unproven "<reason>" --by NAME]  # needs prove;
                                                  # --unproven is a human's call
  python cf_state.py request-file <path> --reason "..."   # max 3 grants per task
  python cf_state.py qa-loop                      # increments; fails pipeline after 3
  python cf_state.py timings                      # measured stage durations
  python cf_state.py usage [--transcript P | --from-hook]  # real token counts
  python cf_state.py log <actor> <event> [--detail "..."]
  python cf_state.py end --status done|failed     # also issues the run receipt
  python cf_state.py reset [--force] --by NAME    # archive a finished/failed run

Human-only operations (approve, set-stage --force, config changes, reset,
complete-task --unproven) name the person with --by. Inside Claude Code each
also needs the gate's one-time record of the permission prompt it showed for
that command (.crunchflow/asks.jsonl); a model-like name, or one missing from
`config --approvers`, is refused everywhere.
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)
import cf_receipt  # noqa: E402

STAGES = [
    "idle", "analyst", "architects", "judge", "awaiting_approval",
    "planner", "developer", "qa", "release", "done", "failed",
]

# The pipeline's shape, in code. Every stage may additionally go to "failed".
TRANSITIONS = {
    "idle": ("analyst",),
    "analyst": ("architects",),
    "architects": ("judge",),
    "judge": ("awaiting_approval",),
    "awaiting_approval": ("planner",),   # traversed only by `approve`
    "planner": ("developer",),
    "developer": ("developer", "qa"),    # one task each, then hand to QA
    "qa": ("developer", "release"),      # heal loop, or ship
    "release": ("done",),
    "done": (),
    "failed": (),
}

# A stage may not start until the previous stage's artifact exists on disk.
# The paths follow the project's configured docs_root.
PRECONDITION_ARTIFACTS = {
    "architects": ("brief", "the Analyst's brief"),
    "judge": ("designs", "at least one Architect design"),
    "awaiting_approval": ("spec", "the merged spec"),
    "developer": ("tasks", "the Planner's task list"),
    "release": ("qa_report", "the QA report"),
}


def spec_doc():
    return common.doc_paths(common.load_config())["spec"]
UNRUNNABLE_SPEC = """cf_state: cannot approve - no runnable command found in the
'## How to run' section of %s.

QA executes those commands verbatim, so they are recorded at approval time and
never re-read from the file afterwards - a spec that arrives with a cloned
repository is untrusted input. The spec must therefore name them explicitly:

  ## How to run
  - Boot: `python src/app.py`
  - Tests: `python -m unittest discover -s tests`

(This is checks 6 and 7 of the spec linter - an unrunnable spec was never
approvable in the first place.)"""
MIN_SPEC_LINES = 10     # a spec a human can meaningfully approve
MAX_QA_LOOPS = 3
MAX_AUDIT = 500         # display window in state.json; the real trail is audit.jsonl
MAX_USAGE_HISTORY = 200  # usage snapshots kept for per-stage turn accounting
MAX_FILE_REQUESTS = 3   # scope extensions per task before a human must step in
MAX_SESSION_REQUESTS = 5  # a session is longer-lived than a task, so slightly looser
LOCK_TIMEOUT = 10.0
LOCK_STALE = 30.0       # a lock file older than this belongs to a dead process


def state_dir():
    return common.state_dir()


def state_path():
    return common.state_path()


def lock_path():
    return os.path.join(state_dir(), "state.lock")


def now():
    return common.now()


def acquire_lock(path, timeout=LOCK_TIMEOUT):
    """Portable exclusive lock: atomic O_CREAT|O_EXCL, retry until timeout."""
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > LOCK_STALE:
                    os.unlink(path)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                return False
            time.sleep(0.05)
        except OSError:
            return False


def release_lock(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def load():
    try:
        with open(state_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(state):
    path = state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a reader briefly holds the file
            time.sleep(0.05)
    os.replace(tmp, path)


def audit(state, actor, event, detail=""):
    """Append to the permanent trail, and keep a display window in state.json.

    audit.jsonl is the record; state["audit"] is a convenience cache for
    `show` and the dashboard. Truncating a cache is fine. Truncating an audit
    trail is not, which is why the trail is a separate append-only file.
    """
    entry = {"ts": now(), "actor": actor, "event": event, "detail": detail}
    common.append_audit(entry)
    state.setdefault("audit", []).append(entry)
    state["audit"] = state["audit"][-MAX_AUDIT:]


def require_state():
    state = load()
    if state is None:
        sys.exit("cf_state: no active pipeline (.crunchflow/state.json missing). Run init first.")
    return state


def session_of(state):
    return (state or {}).get("governed") or {}


def require_pipeline():
    """A governed session has no stages, spec or tasks - refuse the machinery.

    Without this, `set-stage developer` during a governed session would drive
    a state machine that was never started, and the gate would then apply
    pipeline rules to a session that has no approved spec.
    """
    state = require_state()
    if session_of(state).get("active"):
        sys.exit("cf_state: a governed session is running (%s). It has no stages or "
                 "spec - that is the point. Close it with 'govern-end' before "
                 "starting a pipeline." % session_of(state).get("intent", "?"))
    if not state.get("pipeline_active"):
        sys.exit("cf_state: no active pipeline. Run 'init' (or '/crunchflow:crunch') "
                 "first.")
    return state


def check_precondition(stage):
    """None if the stage may start, else the reason it may not.

    Two gates, in order: the previous stage's artifact must EXIST, and it must
    be inside its budget. Existence stops a stage building on an intention;
    the budget stops one document inflating every stage downstream of it, since
    each of them re-reads it once per agent turn.
    """
    rule = PRECONDITION_ARTIFACTS.get(stage)
    if not rule:
        return None
    key, description = rule
    config = common.load_config()
    pattern = common.doc_paths(config)[key]
    if not glob.glob(os.path.join(os.getcwd(), *pattern.split("/"))):
        return ("stage '%s' needs %s first - %s does not exist. The pipeline builds "
                "on artifacts, not on intentions." % (stage, description, pattern))
    if stage == "developer":
        tasks_file = os.path.join(os.getcwd(), *common.doc_paths(config)["tasks"].split("/"))
        tasks = [(t["id"], t["allowed_files"])
                 for t in common.parse_tasks(common.read_text(tasks_file) or "")]
        outside = common.layout_findings(tasks=tasks, config=config)
        if outside:
            return ("stage 'developer' would build outside the governed roots: %s. %s"
                    % ("; ".join(outside), common.LAYOUT_REMEDY))
    overruns = common.check_budget(key, config=config)
    if overruns:
        return ("stage '%s' is blocked by an artifact budget: %s. Every downstream "
                "agent re-reads this document, so an oversized one inflates the whole "
                "run, not just this stage. Trim it - or if the size is genuinely "
                "justified, 'set-stage %s --force' proceeds and is audited."
                % (stage, "; ".join(overruns), stage))
    return None


def normalize_rel(raw):
    """A project-relative POSIX path, or None if it points outside the project.

    Traversal is rejected, never rewritten: '../../src/a.py' is not 'src/a.py',
    and a scope grant must never quietly come to mean a different file.
    """
    candidate = (raw or "").replace("\\", "/").strip()
    if not candidate:
        return None
    if os.path.isabs(candidate) or (len(candidate) > 1 and candidate[1] == ":"):
        try:
            candidate = os.path.relpath(candidate, os.getcwd()).replace("\\", "/")
        except ValueError:
            return None
    normalized = os.path.normpath(candidate).replace("\\", "/")
    if normalized.startswith("..") or normalized == ".":
        return None
    return normalized


def validate_config(config):
    """Problems that would make the gate govern the wrong thing, or nothing."""
    problems = []
    code = list(config.get("code_roots") or [])
    tests = list(config.get("test_roots") or [])
    qa = config.get("qa_test_root")
    docs = config.get("docs_root")
    if not code:
        problems.append("code_roots is empty - the gate would govern no code at all")
    for root in code + tests + [qa, docs]:
        if root and common.normalize_root(root) != root:
            problems.append("'%s' is not a clean project-relative prefix" % root)
        if root and root.split("/")[0] == ".crunchflow":
            problems.append("'%s' is inside .crunchflow, which is never code" % root)
    overlap = sorted(set(code) & set(tests))
    if overlap:
        problems.append("%s listed as both code and tests - a path must be one or the "
                        "other" % ", ".join(overlap))
    if qa and qa in code + tests:
        problems.append("qa_test_root '%s' is also a code/test root, which would let QA "
                        "write the developer's tests" % qa)
    for root in code + tests:
        if docs and (docs == root or docs.startswith(root + "/")):
            problems.append("docs_root '%s' sits inside '%s', so the pipeline could not "
                            "write its own documents" % (docs, root))
        if docs and root.startswith(docs + "/"):
            problems.append("'%s' sits inside docs_root '%s'" % (root, docs))
    return problems


def detect_layout():
    """(preset name, marker file) guessed from what is in the project, or None."""
    for name, markers in common.DETECT_MARKERS:
        for marker in markers:
            if os.path.exists(os.path.join(os.getcwd(), marker)):
                return name, marker
    return None, None


def show_config(config, source):
    print("governed layout (%s):" % source)
    print("  code roots    %s" % ", ".join(config["code_roots"]))
    print("  test roots    %s" % ", ".join(config["test_roots"]))
    print("  QA tests      %s" % config["qa_test_root"])
    print("  docs root     %s" % config["docs_root"])
    paths = common.doc_paths(config)
    print("  artefacts     %s" % ", ".join(paths[k] for k in ("brief", "spec", "tasks")))
    print("  traceability  %s" % config.get("traceability", "standard"))
    print("  approvers     %s" % (", ".join(config.get("approvers") or [])
                                  or "any person (no list set)"))
    center = config.get("command_center") or {}
    print("  cmd center    %s" % (
        "autostart on  -> http://127.0.0.1:%d" % center.get("port", 7717)
        if center.get("autostart") else "autostart off"))


def cmd_govern(args):
    """Start a governed session: scope + audit around ordinary work.

    No analyst, no spec, no stages. The point is the other 90% of real work -
    an existing repository, a change you already understand - with the same
    referee watching the write paths and the same append-only trail recording
    what happened.
    """
    state = load()
    if state and state.get("pipeline_active"):
        sys.exit("cf_state: a pipeline is active (stage: %s). Finish it, or abandon "
                 "it with 'end --status failed' then 'reset', before starting a "
                 "governed session." % state.get("stage"))
    if session_of(state).get("active"):
        sys.exit("cf_state: a governed session is already running: %s. Close it with "
                 "'govern-end' first." % session_of(state).get("intent", "?"))

    scope = []
    if args.scope:
        for piece in args.scope.split(","):
            root = common.normalize_root(piece)
            if piece.strip() and not root:
                sys.exit("cf_state: --scope got '%s', which is not a path inside this "
                         "project." % piece.strip())
            if root:
                scope.append(root)

    config = common.load_config()
    state = {
        "schema": 2,
        "pipeline_active": False,
        "mode": "govern",
        "idea": args.intent,
        "governed": {
            "active": True,
            "intent": args.intent,
            "scope": scope,
            "started": now(),
            "file_requests": 0,
        },
        "spec_approved": False,
        "tasks": [],
        "started": now(),
        "config": config,
        "usage": {},
        "audit": [],
    }
    audit(state, "human", "SESSION_STARTED",
          "%s | scope: %s" % (args.intent, scope or "whole project (audit only)"))
    save(state)
    print("governed session started: %s" % args.intent)
    if scope:
        print("scope locked to: %s" % ", ".join(scope))
        print("Writes to code or tests outside that scope will be DENIED by the gate.")
    else:
        print("scope: the whole project - audit only, nothing will be denied.")
        print("Tighten it with: govern --scope <paths> (after govern-end).")
    print("Governed roots: code=%s tests=%s"
          % (", ".join(config["code_roots"]), ", ".join(config["test_roots"])))
    print("Every write the AI makes is now recorded in .crunchflow/audit.jsonl.")


def cmd_govern_end(_args):
    state = require_state()
    session = session_of(state)
    if not session.get("active"):
        sys.exit("cf_state: no governed session is running.")
    entries = common.read_audit(state=state)
    touched, blocked = [], 0
    for entry in entries:
        detail = entry.get("detail") or ""
        if not detail.startswith("session "):
            continue
        if entry.get("event") == "BLOCKED":
            blocked += 1
        elif entry.get("event") == "ALLOWED":
            parts = detail.split()
            if len(parts) >= 3 and parts[2] not in touched:
                touched.append(parts[2])
    session["active"] = False
    session["finished"] = now()
    session["files_touched"] = touched
    session["blocked"] = blocked
    state["finished"] = now()
    audit(state, "human", "SESSION_ENDED",
          "%d file(s) written, %d write(s) denied" % (len(touched), blocked))
    receipt, sha = issue_receipt(state)
    save(state)
    print("governed session closed: %s" % session.get("intent"))
    print("  files written   %d%s" % (len(touched),
                                      ("  (%s)" % ", ".join(touched[:6])) if touched else ""))
    print("  writes denied   %d" % blocked)
    print("  grants used     %d/%d" % (session.get("file_requests", 0), MAX_SESSION_REQUESTS))
    tokens = sum(v.get("input", 0) + v.get("output", 0)
                 for v in (state.get("usage") or {}).values())
    if tokens:
        print("  billed tokens   %d (measured from the transcript)" % tokens)
    print("Full trail: .crunchflow/audit.jsonl - render it with dashboard.py.")
    print_receipt(receipt, sha)


def cmd_config(args):
    """Show or set which paths the gate governs.

    Lives in .crunchflow/config.json, so rule 0 stops any agent editing it:
    a model that could widen its own scope would not be governed at all. It
    also cannot change mid-run - the layout a build started under is the
    layout it finishes under.
    """
    layout = any([args.preset, args.detect, args.code_roots, args.test_roots,
                  args.qa_test_root, args.docs_root])
    setting = layout or bool(args.traceability) or args.approvers is not None
    if not setting:
        if os.path.exists(common.config_path()):
            source = common.config_path()
        else:
            source = "defaults - no .crunchflow/config.json"
        show_config(common.load_config(), source)
        if not os.path.exists(common.config_path()):
            name, marker = detect_layout()
            if name and name != "python":
                print("")
                print("This looks like a %s project (%s). Consider:" % (name, marker))
                print("  cf_state.py config --preset %s" % name)
        return

    state = load()
    if state and state.get("pipeline_active") and not args.force:
        sys.exit("cf_state: a pipeline is active (stage: %s). Changing the governed "
                 "layout mid-run would move the boundary the build is being held to. "
                 "Finish or reset the run first (--force overrides; it is audited)."
                 % state.get("stage"))

    current = common.load_config()
    # Only --traceability: change that and nothing else. A layout flag starts
    # from the defaults, as it always has.
    config = dict(current) if not layout else dict(common.DEFAULT_CONFIG)
    # The Command Center setting is not part of the governed layout, and this
    # rewrites the whole file: carry it across, or a --preset would silently
    # switch off a dashboard somebody turned on. The same for traceability.
    config["command_center"] = dict(current["command_center"])
    config["traceability"] = args.traceability or current["traceability"]
    config["approvers"] = list(current.get("approvers") or [])
    if args.approvers is not None:
        names = [n.strip() for n in args.approvers.split(",") if n.strip()]
        if args.approvers.strip().lower() == "none":
            names = []
        for name in names:
            problem = common.name_problem(name)
            if problem:
                sys.exit("cf_state: --approvers: %s." % problem.replace("--by", "name"))
        config["approvers"] = names
    if args.detect:
        name, marker = detect_layout()
        if not name:
            sys.exit("cf_state: could not detect a layout - no go.mod, pom.xml, "
                     "package.json or pyproject.toml here. Set the roots explicitly "
                     "with --code-roots / --test-roots.")
        print("detected %s (%s)" % (name, marker))
        config.update(common.PRESETS[name])
    if args.preset:
        config.update(common.PRESETS[args.preset])
    if args.code_roots:
        config["code_roots"] = split_roots(args.code_roots, "--code-roots")
    if args.test_roots:
        config["test_roots"] = split_roots(args.test_roots, "--test-roots")
    if args.qa_test_root:
        config["qa_test_root"] = split_roots(args.qa_test_root, "--qa-test-root")[0]
    if args.docs_root:
        config["docs_root"] = split_roots(args.docs_root, "--docs-root")[0]

    problems = validate_config(config)
    if problems:
        report = ["cf_state: this layout would not govern correctly:"]
        report += ["  - " + problem for problem in problems]
        sys.exit(os.linesep.join(report))

    who = authorise("config", args.by)
    os.makedirs(state_dir(), exist_ok=True)
    with open(common.config_path(), "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
    if state:
        log_authorised(state, "config", who)
        audit(state, "human", "CONFIG_SET",
              "code=%s tests=%s qa=%s docs=%s traceability=%s approvers=%s"
              % (config["code_roots"], config["test_roots"],
                 config["qa_test_root"], config["docs_root"], config["traceability"],
                 config["approvers"] or "any person"))
        save(state)
    show_config(config, "written to %s" % common.config_path())


def split_roots(raw, flag):
    roots = []
    for piece in str(raw).split(","):
        root = common.normalize_root(piece)
        if piece.strip() and not root:
            sys.exit("cf_state: %s got '%s', which is not a project-relative path "
                     "inside this repo." % (flag, piece.strip()))
        if root:
            roots.append(root)
    if not roots:
        sys.exit("cf_state: %s is empty." % flag)
    return roots


def cmd_init(args):
    existing = load()
    if session_of(existing).get("active"):
        sys.exit("cf_state: a governed session is running (%s). Close it with "
                 "'govern-end' before starting a pipeline."
                 % session_of(existing).get("intent", "?"))
    if existing and existing.get("pipeline_active"):
        sys.exit(
            "cf_state: a pipeline is already active (stage: %s). Finish it, or run "
            "'end --status failed' then 'reset' to abandon it." % existing.get("stage")
        )
    state = {
        "schema": 2,
        "pipeline_active": True,
        "mode": "quick" if args.quick else "full",
        "idea": args.idea,
        "stage": "idle",
        "spec_approved": False,
        "spec_sha256": None,
        "spec_score": None,
        "current_task": None,
        "tasks": [],
        "qa_loops": 0,
        "started": now(),
        "config": common.load_config(),
        "usage": {},
        "audit": [],
    }
    audit(state, "orchestrator", "PIPELINE_STARTED",
          "%s mode: %s" % (state["mode"], args.idea))
    save(state)
    print("pipeline initialized (%s mode): %s" % (state["mode"], args.idea))


# --- state projections -----------------------------------------------------
# `show` used to have exactly one shape: the whole of state.json, audit window
# and all. state["audit"] holds up to MAX_AUDIT entries at ~150 bytes each, so
# a status check late in a run injected roughly 19k tokens of trail into a
# prompt in order to display the last ten lines of it - and it landed in the
# orchestrator's context, which is re-sent on every turn that follows.
#
# The trail is not the problem; loading all of it to read the end of it is. So
# `show` now answers three named questions as well as the unbounded one. The
# full dump stays exactly as it was (bare `show`, and `show --key`) because
# scripts and older prompts depend on it: a projection is an additional way in,
# never a removed one. Nothing here changes what is recorded - only what is
# handed to a model that asked a narrow question.

PROJECTIONS = ("orchestrator", "status")
DEFAULT_AUDIT_TAIL = 10


def task_summary(task):
    """The fields an orchestrator actually dispatches on."""
    if not isinstance(task, dict):
        return None
    return {key: task.get(key) for key in ("id", "title", "status", "allowed_files")}


def session_summary(state):
    """A governed session without its per-write bookkeeping."""
    session = session_of(state)
    if not session:
        return None
    return {key: session.get(key)
            for key in ("active", "intent", "scope", "file_requests", "started")}


def project(state, name, audit_tail=DEFAULT_AUDIT_TAIL):
    """One named view of the state. Never includes the audit unless asked."""
    common_fields = {
        "stage": state.get("stage", "idle"),
        "pipeline_active": bool(state.get("pipeline_active")),
        "current_task": task_summary(state.get("current_task")),
    }
    view = dict(common_fields)
    view.update({
        "mode": state.get("mode"),
        "idea": state.get("idea"),
        "spec_approved": bool(state.get("spec_approved")),
        "spec_sha256": state.get("spec_sha256"),
        "spec_score": state.get("spec_score"),
        "spec_lint": state.get("spec_lint"),
        "qa_loops": state.get("qa_loops", 0),
        "tasks": [task_summary(t) for t in (state.get("tasks") or [])],
        "governed": session_summary(state),
        "started": state.get("started"),
        "finished": state.get("finished"),
    })
    if name == "orchestrator":
        return view

    # status - the human-facing view: the tail of the trail, plus what it cost.
    #
    # Read from audit.jsonl, not from state["audit"]. The gate appends its own
    # decisions straight to the trail and never opens state.json, so the
    # display window in state is missing every BLOCKED entry - which is to say,
    # missing the governance story. Reading the real trail costs this
    # subprocess a file read and costs a prompt nothing, because what is
    # emitted is bounded either way.
    #
    # The histogram is counted here rather than handed over as rows for a model
    # to count. "8 writes were blocked" survives a bounded tail intact: the
    # reader still learns something was denied, and audit.jsonl is one command
    # away when they want to read the entries themselves.
    entries = common.read_audit(state=state)
    tail = entries[-audit_tail:] if audit_tail > 0 else []
    counts = {}
    for entry in entries:
        event = (entry or {}).get("event")
        if event:
            counts[event] = counts.get(event, 0) + 1
    view["audit_tail"] = tail
    view["audit_shown"] = len(tail)
    view["audit_total"] = len(entries)
    view["audit_counts"] = counts
    view["audit_trail"] = common.audit_path()
    view["usage"] = state.get("usage")
    return view


def cmd_show(args):
    state = load() or {"pipeline_active": False, "stage": "idle"}
    if args.key:
        print(json.dumps(state.get(args.key)))
    elif getattr(args, "projection", None):
        print(json.dumps(project(state, args.projection, args.audit_tail), indent=2))
    else:
        print(json.dumps(state, indent=2))


def cmd_budgets(_args):
    """Every artifact against its budget - measured, not asserted.

    Read-only and safe at any stage: it reports what set-stage would enforce,
    so a stage boundary is never the first time anyone hears about a problem.
    """
    config = common.load_config()
    print("artifact budgets (enforced by set-stage, at the stage that consumes each):")
    over = []
    for key in ("brief", "designs", "spec", "tasks", "qa_report"):
        budget = common.ARTIFACT_BUDGETS[key]
        targets = common.budget_targets(key, config=config)
        if not targets:
            print("  %-10s %-30s not written yet"
                  % (key, common.doc_paths(config)[key]))
            continue
        unit = "lines" if "lines" in budget else "tasks"
        limit = budget.get("lines", budget.get("tasks"))
        for path, shown in targets:
            measured = (common.count_lines(path) if unit == "lines"
                        else common.count_tasks(path))
            if measured is None:
                print("  %-10s %-30s not written yet" % (key, shown))
                continue
            if measured > limit:
                over.append(shown)
            print("  %-10s %-30s %4d/%-4d %-5s %s"
                  % (key, shown, measured, limit, unit,
                     "OVER BUDGET" if measured > limit else "ok"))
    if over:
        print("")
        print("Over budget: %s" % ", ".join(over))
        print("The stage that consumes an over-budget document refuses to start. "
              "Trim it, or 'set-stage <stage> --force' to proceed deliberately "
              "(audited as STAGE_FORCED).")


def authorise(kind, by):
    """A human-only operation: the name is a person's, and inside Claude Code
    the gate put this command in front of them (IMP-1b). Returns
    (name, how) or exits - before anything is changed.

    Called after the operation's own checks, so a refusal for some other
    reason does not use up the person's prompt record."""
    problem = common.name_problem(by, common.load_config().get("approvers"))
    if problem:
        sys.exit("cf_state: %s refused - %s." % (kind, problem))
    if os.environ.get("CLAUDECODE"):
        record = common.consume_ask(kind, by)
        if not record:
            sys.exit(
                "cf_state: %s refused - no permission prompt was shown for it. Inside "
                "Claude Code a human-only operation runs only after the gate has put "
                "this exact command, with --by %r, in front of the person in the last "
                "%d minutes; each prompt authorises one run. Run it as a plain Bash "
                "call from the main session, in the default permission mode."
                % (kind, by.strip(), common.ASK_TTL_SECONDS // 60))
        return by.strip(), "permission prompt %s" % record
    return by.strip(), "own terminal (outside Claude Code)"


def log_authorised(state, kind, who):
    audit(state, "human", "HUMAN_AUTHORISED", "%s by %s - %s" % (kind, who[0], who[1]))


def cmd_set_stage(args):
    if args.stage not in STAGES:
        sys.exit("cf_state: unknown stage '%s' (valid: %s)" % (args.stage, ", ".join(STAGES)))
    state = require_pipeline()
    prev = state.get("stage", "idle")
    if args.force:
        log_authorised(state, "set-stage --force", authorise("set-stage --force", args.by))
    if not args.force:
        legal = TRANSITIONS.get(prev, ()) + ("failed",)
        if args.stage not in legal:
            sys.exit(
                "cf_state: illegal transition %s -> %s. Legal from '%s': %s. The "
                "pipeline order is enforced here, not suggested in a prompt (use "
                "--force only to recover a stuck run; it is audited)."
                % (prev, args.stage, prev, ", ".join(legal))
            )
        problem = check_precondition(args.stage)
        if problem:
            sys.exit("cf_state: " + problem)
        if args.stage == "release":
            # IMP-3: QA's PASS is a report. Release needs the approved tests run
            # by the plugin itself, passing, on the code as it is now.
            import cf_verify
            problem = cf_verify.release_problem(state)
            if problem:
                sys.exit("cf_state: stage 'release' needs measured evidence: %s." % problem)
    state["stage"] = args.stage
    audit(state, "orchestrator", "STAGE_FORCED" if args.force else "STAGE",
          "%s -> %s" % (prev, args.stage))
    save(state)
    print("stage: %s%s" % (args.stage, " (FORCED - audited)" if args.force else ""))


def spec_score_arg(raw):
    """The SPEC SCORE is 10 checks at 1 point each, so 0-10 and nothing else.

    Validated at the argparse layer on purpose: it runs before require_pipeline,
    so a nonsense score is refused everywhere rather than only inside an active
    run, and the refusal is testable without standing a pipeline up. A Judge
    that scored out of 100 used to write 93 straight into state.json, where the
    dashboard faithfully rendered it as 93/10.
    """
    try:
        n = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "spec score must be an integer 0-10; got %r" % raw)
    if not 0 <= n <= 10:
        raise argparse.ArgumentTypeError(
            "spec score must be 0-10 (the linter is 10 checks, 1 point each); "
            "got %d. If you scored out of 100, divide by 10 and re-run." % n)
    return n


def cmd_spec_score(args):
    state = require_pipeline()
    state["spec_score"] = args.score
    audit(state, "judge", "SPEC_SCORE", str(args.score))
    save(state)
    print("spec score: %s/10" % args.score)


def measured_lint():
    """cf_lint's report, or None if the linter could not run.

    Imported lazily and defensively on purpose. The linter is EVIDENCE for the
    human at the gate, not a dependency of the gate: a broken linter must never
    become the reason a good spec cannot be approved, and must never quietly
    approve one either - so a failure here records nothing rather than guessing.
    """
    try:
        import cf_lint
        report = cf_lint.lint()
    except Exception:  # noqa: BLE001 - evidence is optional, approval is not
        return None
    return report if report.get("readable") else None


def cmd_approve(args):
    state = require_pipeline()
    if state.get("stage") != "awaiting_approval":
        sys.exit(
            "cf_state: nothing to approve - stage is '%s', not 'awaiting_approval'."
            % state.get("stage")
        )
    spec = spec_doc()
    spec_file = os.path.join(os.getcwd(), *spec.split("/"))
    try:
        with open(spec_file, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        sys.exit("cf_state: cannot approve - %s does not exist. There is nothing to "
                 "approve until the Judge has written a spec." % spec)
    if len(lines) < MIN_SPEC_LINES:
        sys.exit(
            "cf_state: cannot approve - %s has only %d non-blank lines (minimum %d). "
            "An empty spec waved through by a human is worse than no gate at all."
            % (spec, len(lines), MIN_SPEC_LINES)
        )
    commands = common.extract_run_commands(rel=spec)
    if not commands:
        sys.exit(UNRUNNABLE_SPEC % spec)
    outside = common.layout_findings(commands, config=common.load_config())
    if outside:
        sys.exit("cf_state: cannot approve - %s puts the build outside the governed "
                 "roots: %s. %s" % (spec, "; ".join(outside), common.LAYOUT_REMEDY))
    who = authorise("approve", args.by)
    report = measured_lint()
    digest = common.spec_sha256(rel=spec)
    state["spec_approved"] = True
    state["spec_approved_by"] = who[0]
    state["spec_sha256"] = digest
    state["spec_approved_at"] = now()
    state["approved_commands"] = commands
    state["approved_scripts"] = common.approved_files(commands)
    state["stage"] = "planner"
    if report:
        failed = [c["name"] for c in report["checks"] if not c["pass"]]
        state["spec_lint"] = {
            "measured_score": report["measured_score"],
            "measured_max": report["measured_max"],
            "judged_points": report["judged_points"],
            "failed_checks": failed,
            "traceability": report["traceability"]["status"],
            "nfr": (report.get("nfr") or {}).get("status", "n/a"),
            "security": (report.get("security") or {}).get("status", "n/a"),
            "at": now(),
        }
        audit(state, "harness", "SPEC_LINT",
              "%d/%d measured checks passed%s"
              % (report["measured_score"], report["measured_max"],
                 "; failed: " + ", ".join(failed) if failed else "")
              + ("; NFR: fail" if state["spec_lint"]["nfr"] == "fail" else "")
              + ("; SECURITY: fail" if state["spec_lint"]["security"] == "fail" else ""))
    log_authorised(state, "approve", who)
    audit(state, "human", "SPEC_APPROVED", "%s sha256=%s by %s" % (spec, digest, who[0]))
    audit(state, "human", "APPROVED_COMMANDS",
          "; ".join("%s=%s" % (k, v) for k, v in sorted(commands.items())))
    audit(state, "human", "STAGE", "awaiting_approval -> planner")
    save(state)
    print("spec approved by %s (sha256 %s...). Stage -> planner." % (who[0], digest[:12]))
    print("The gate now denies code and test writes if %s changes by a single byte."
          % spec)
    if state.get("spec_lint"):
        lint_state = state["spec_lint"]
        print("")
        print("Measured spec lint: %d/%d checks passed (+%d judged by the Judge)."
              % (lint_state["measured_score"], lint_state["measured_max"],
                 lint_state["judged_points"]))
        if lint_state["failed_checks"]:
            print("  FAILED: %s" % ", ".join(lint_state["failed_checks"]))
            print("  Approved anyway - a human overrides the linter, not the reverse. "
                  "Recorded in the audit trail as SPEC_LINT.")
    print("")
    print("Authorised to execute (recorded in state; QA uses these, not the file):")
    for kind in ("boot", "test"):
        if commands.get(kind):
            print("  %-6s %s" % (kind + ":", commands[kind]))
        else:
            print("  %-6s none named in the spec - QA must report that it could not %s"
                  % (kind + ":", "boot the app" if kind == "boot" else "run the tests"))
    for kind in common.audit_keys(commands):
        print("  %-8s %s   (run and recorded by cf_verify.py; release needs it to pass)"
              % (kind + ":", commands[kind]))


def cmd_verify_spec(_args):
    state = load()
    if not state or not state.get("spec_approved"):
        print("no approved spec - nothing to verify.")
        return
    spec = spec_doc()
    approved = state.get("spec_sha256")
    current = common.spec_sha256(rel=spec)
    if current is None:
        sys.exit("cf_state: %s is MISSING but was approved (sha256 %s). The gate is "
                 "blocking code writes." % (spec, approved))
    if current != approved:
        sys.exit("cf_state: %s NO LONGER MATCHES the approved spec.\n  approved: %s\n"
                 "  on disk:  %s\nThe gate is blocking code writes until the approved "
                 "bytes are restored, or a human re-approves."
                 % (spec, approved, current))
    print("%s matches approval (sha256 %s...)." % (spec, current[:12]))


def cmd_verify_trail(args):
    """Check every link of the audit trail's hash chain. Reads only.

    Exit 0: every chained entry links to the one before it. Exit 1: a break,
    or no trail at all - nothing to verify is not the same as verified.
    Entries written before chaining existed are counted and named as not
    covered, rather than passed or failed.
    """
    path = args.file or common.audit_path()
    r = common.verify_chain(path)
    if not r["exists"] or r["entries"] == 0:
        sys.exit("cf_state: no audit trail at %s - nothing to verify." % path)
    if r["breaks"]:
        lines = ["cf_state: audit trail BROKEN - %d problem(s) in %s:"
                 % (len(r["breaks"]), path)]
        lines += ["  line %d: %s" % (no, why) for no, why in r["breaks"]]
        sys.exit("\n".join(lines))
    print("audit trail intact: %d chained entr%s in %s"
          % (r["chained"], "y" if r["chained"] == 1 else "ies", path))
    if r["legacy"]:
        print("  %d earlier entr%s predate chaining and are NOT covered - only the "
              "last of them is committed to by the chain."
              % (r["legacy"], "y" if r["legacy"] == 1 else "ies"))
    print("  head %s" % r["head"])
    print("  A chain shows edits, insertions and deletions, but not entries cut "
          "off the end: compare this head with one recorded elsewhere for that.")


def cmd_commands(args):
    """The commands a human authorised at the approval gate.

    Agents take boot/test commands from here, never by parsing
    docs/02-spec.md: the file can change after approval, and a spec that
    arrives with a cloned repository is untrusted input.
    """
    state = load()
    if not state or not state.get("spec_approved"):
        sys.exit("cf_state: no approved spec - no command has been authorised yet.")
    commands = state.get("approved_commands") or {}
    if args.key:
        value = commands.get(args.key)
        if not value:
            sys.exit("cf_state: the approved spec names no %s command. Report that "
                     "rather than inventing one." % args.key)
        print(value)
        return
    for kind in ("boot", "test"):
        print("%-6s %s" % (kind + ":", commands.get(kind) or "(none authorised)"))
    for kind in common.audit_keys(commands):
        print("%-8s %s" % (kind + ":", commands[kind]))


def cmd_start_task(args):
    state = require_pipeline()
    files = []
    for raw in args.files.split(","):
        if not raw.strip():
            continue
        rel = normalize_rel(raw)
        if rel is None:
            sys.exit("cf_state: '%s' is not a path inside this project - a task's "
                     "allowed files must be project-relative." % raw.strip())
        files.append(rel)
    if not files:
        sys.exit("cf_state: --files is empty; a task with no allowed files is "
                 "unimplementable under the scope guard.")
    outside = common.layout_findings(tasks=[(args.id, files)], config=common.load_config())
    if outside:
        sys.exit("cf_state: cannot start %s - %s. %s"
                 % (args.id, "; ".join(outside), common.LAYOUT_REMEDY))
    task = {"id": args.id, "title": args.title, "allowed_files": files, "file_requests": 0}
    state["current_task"] = task
    existing = next((t for t in state["tasks"] if t["id"] == args.id), None)
    if existing:
        existing["status"] = "in_progress"
        existing["allowed_files"] = list(files)
        existing["file_requests"] = 0
        # A new cycle (a heal loop, or a human restarting a task whose test was
        # wrong): red is recorded again, and nothing stays frozen from the last.
        existing.pop("tdd", None)
    else:
        state["tasks"].append({"id": args.id, "title": args.title, "status": "in_progress",
                               "allowed_files": files, "file_requests": 0})
    audit(state, "orchestrator", "TASK_STARTED",
          "%s: %s | files: %s" % (args.id, args.title, files))
    save(state)
    print("task %s started; developer scope locked to: %s" % (args.id, files))


def tdd_problem(task):
    """Why this task's TDD is not proven on the code as it is now, or None."""
    tdd = task.get("tdd") or {}
    if not tdd.get("red"):
        return ("no red was recorded - the developer writes the tests and stubs, then "
                "runs 'cf_verify.py red' before any implementation")
    proof = tdd.get("proven")
    if not proof:
        return ("red was recorded but never proven - run 'cf_verify.py prove' once "
                "the suite is green")
    if proof.get("code_fingerprint") != common.code_fingerprint():
        return ("the code or tests changed after the proof (%s) - run "
                "'cf_verify.py prove' again" % proof.get("at"))
    return None


def cmd_complete_task(args):
    state = require_pipeline()
    task = state.get("current_task")
    if not task:
        sys.exit("cf_state: no current task.")
    reason = (args.unproven or "").strip()
    if args.unproven is not None and not reason:
        sys.exit("cf_state: --unproven needs a reason - it is recorded in the trail.")
    if reason:
        log_authorised(state, "complete-task --unproven",
                       authorise("complete-task --unproven", args.by))
    if not reason:
        problem = tdd_problem(task)
        if problem:
            sys.exit("cf_state: cannot complete %s - %s. (Completing without a proof "
                     "is a human's call: complete-task --unproven \"<reason>\".)"
                     % (task["id"], problem))
    for t in state["tasks"]:
        if t["id"] == task["id"]:
            t["status"] = "done"
            if reason:          # the receipt carries the human's reason
                t.setdefault("tdd", {})["unproven"] = reason
    if reason:
        audit(state, "orchestrator", "TDD_UNPROVEN",
              "%s completed without a TDD proof - reason: %s" % (task["id"], reason))
    audit(state, "developer", "TASK_DONE",
          task["id"] + (": unproven" if reason else ": TDD proven"))
    state["current_task"] = None
    save(state)
    print("task %s complete." % task["id"])


def cmd_request_file(args):
    state = require_state()
    session = session_of(state)
    if session.get("active"):
        return request_file_for_session(state, session, args)
    task = state.get("current_task")
    if not task:
        sys.exit("cf_state: no current task - request-file only works mid-task, or "
                 "inside a governed session.")
    rel = normalize_rel(args.path)
    if rel is None:
        sys.exit("cf_state: '%s' is not a path inside this project. Scope grants are "
                 "project-relative; traversal is refused, not rewritten." % args.path)
    if rel in task.get("allowed_files", []):
        print("'%s' is already in task %s scope - nothing to do." % (rel, task["id"]))
        return
    outside = common.layout_findings(tasks=[(task["id"], [rel])], config=common.load_config())
    if outside:
        sys.exit("cf_state: cannot grant '%s' - %s. %s"
                 % (rel, "; ".join(outside), common.LAYOUT_REMEDY))
    used = task.get("file_requests", 0)
    if used >= MAX_FILE_REQUESTS:
        audit(state, "hook", "REQUEST_FILE_DENIED",
              "%s refused for task %s - budget %d/%d already spent"
              % (rel, task["id"], used, MAX_FILE_REQUESTS))
        save(state)
        sys.exit(
            "cf_state: request-file budget spent (%d/%d) for task %s. A scope this far "
            "off needs a human: re-run start-task with the corrected --files list."
            % (used, MAX_FILE_REQUESTS, task["id"])
        )
    task["file_requests"] = used + 1
    task["allowed_files"].append(rel)
    for t in state["tasks"]:
        if t["id"] == task["id"]:
            t.setdefault("allowed_files", []).append(rel)
            t["file_requests"] = task["file_requests"]
    audit(state, "developer", "REQUEST_FILE",
          "%s added to %s allowed_files (grant %d/%d) - reason: %s"
          % (rel, task["id"], task["file_requests"], MAX_FILE_REQUESTS, args.reason))
    save(state)
    print("granted (%d/%d): %s added to task %s scope (logged in audit trail)."
          % (task["file_requests"], MAX_FILE_REQUESTS, rel, task["id"]))


def request_file_for_session(state, session, args):
    """Widen a governed session's scope, logged and budgeted.

    A session has no plan to be wrong, so a grant only ever means the scope
    was drawn too tight. Past the budget that is a judgement call for a
    human, not another grant.
    """
    rel = normalize_rel(args.path)
    if rel is None:
        sys.exit("cf_state: '%s' is not a path inside this project." % args.path)
    scope = session.setdefault("scope", [])
    if not scope:
        print("this session has no scope restriction - '%s' is already writable." % rel)
        return
    if any(rel == entry or rel.startswith(entry + "/") for entry in scope):
        print("'%s' is already inside the session scope - nothing to do." % rel)
        return
    used = session.get("file_requests", 0)
    if used >= MAX_SESSION_REQUESTS:
        audit(state, "hook", "REQUEST_FILE_DENIED",
              "session: %s refused - budget %d/%d spent" % (rel, used, MAX_SESSION_REQUESTS))
        save(state)
        sys.exit("cf_state: session scope-grant budget spent (%d/%d). The scope was "
                 "drawn wrong: close the session with 'govern-end' and start a new "
                 "one with the paths you actually need."
                 % (used, MAX_SESSION_REQUESTS))
    session["file_requests"] = used + 1
    scope.append(rel)
    audit(state, "developer", "REQUEST_FILE",
          "session: %s added to scope (grant %d/%d) - reason: %s"
          % (rel, session["file_requests"], MAX_SESSION_REQUESTS, args.reason))
    save(state)
    print("granted (%d/%d): %s added to the session scope (logged)."
          % (session["file_requests"], MAX_SESSION_REQUESTS, rel))


def symbol_shas():
    """{path: sha256} from the symbols index, or {} if it has not been built.

    Read straight from the derived index rather than re-walking the tree: the
    index already computed these, and a second implementation would be a second
    answer to 'has this file changed?'.
    """
    path = os.path.join(state_dir(), "context", "symbols.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return {}
    return dict((entry.get("path"), entry.get("sha256")) for entry in files
                if isinstance(entry, dict) and entry.get("path"))


def cmd_qa_record(args):
    """Record what QA authored, so a heal loop can be differential.

    QA's independence is not what this trims. On loop 2 the spec is byte-frozen
    (approve() bound its sha256), so the acceptance criteria QA would write
    tests from are provably the same ones it already wrote tests from -
    re-deriving them is duplicated reasoning, not a second opinion. What still
    runs every single loop is the part that grades the developer: the full
    suite, the mutation spot-check and the smoke test.

    The code-sha snapshot is what makes 'mutate what changed' possible on the
    next loop.
    """
    state = require_pipeline()
    # Commas, spaces or semicolons: QA writes the list however it writes it.
    # A token that is not an AC the approved spec declares is refused whole,
    # so a stray word never lands in the record as a "covered criterion".
    pieces = [p for p in re.split(r"[\s,;]+", args.acs or "") if p]
    spec = common.read_text(spec_doc())
    declared = {"AC-%d.%d" % key for key in common.ac_entries(spec)}
    unknown = [p for p in pieces if p not in declared]
    if unknown or not pieces:
        sys.exit("cf_state: qa-record: %s. Give the AC IDs your tests cover, as the "
                 "spec writes them (AC-1.2), separated by commas or spaces."
                 % ("not acceptance criteria in the approved spec: %s"
                    % ", ".join(unknown) if unknown else "no AC IDs given"))
    criteria = sorted(set(pieces))
    files = sorted(set(
        piece.strip().replace("\\", "/")
        for piece in re.split(r"[,;\n]+", args.files or "") if piece.strip()))
    record = {
        "spec_sha256": state.get("spec_sha256"),
        "acceptance_criteria": criteria,
        "test_files": files,
        "loop": state.get("qa_loops", 0),
        "at": now(),
    }
    qa = state.get("qa") or {}
    previous = qa.get("authored") or {}
    # Authoring accumulates across loops: loop 2 adds the ACs it found missing,
    # it does not replace loop 1's record with a shorter one.
    if previous.get("spec_sha256") == record["spec_sha256"]:
        record["acceptance_criteria"] = sorted(
            set(previous.get("acceptance_criteria") or []) | set(criteria))
        record["test_files"] = sorted(
            set(previous.get("test_files") or []) | set(files))
    qa["authored"] = record
    qa["code_shas"] = symbol_shas()
    state["qa"] = qa
    audit(state, "qa", "QA_AUTHORED",
          "loop %d: %d AC(s) covered by %d test file(s)"
          % (record["loop"], len(record["acceptance_criteria"]),
             len(record["test_files"])))
    save(state)
    print("QA authoring recorded: %d AC(s), %d test file(s), %d code file(s) "
          "snapshotted." % (len(record["acceptance_criteria"]),
                            len(record["test_files"]), len(qa["code_shas"])))


def cmd_qa_loop(_args):
    state = require_pipeline()
    state["qa_loops"] = state.get("qa_loops", 0) + 1
    n = state["qa_loops"]
    if n > MAX_QA_LOOPS:
        state["failed_at"] = state.get("stage")
        state["stage"] = "failed"
        audit(state, "hook", "QA_LOOP_LIMIT",
              "loop %d exceeds max %d - pipeline failed, ask a human" % (n, MAX_QA_LOOPS))
        save(state)
        sys.exit(
            "cf_state: QA loop limit reached (%d/%d). Pipeline marked FAILED - "
            "a human must decide what happens next." % (n, MAX_QA_LOOPS)
        )
    audit(state, "qa", "QA_LOOP", "heal loop %d/%d" % (n, MAX_QA_LOOPS))
    save(state)
    print("QA heal loop %d/%d" % (n, MAX_QA_LOOPS))


def stage_turns(state):
    """{stage: (turns, tokens)} from consecutive usage snapshots.

    A snapshot records the running totals and the stage that was current when
    it was taken, so the growth between two snapshots is the work done while
    the earlier one's stage was running. Turn counts were the one thing the
    pipeline never measured about itself - every throughput claim about it was
    inferred from structure rather than read off a run.
    """
    history = (state or {}).get("usage_history") or []
    rows = {}
    for previous, current in zip(history, history[1:]):
        turns = current.get("messages", 0) - previous.get("messages", 0)
        tokens = current.get("tokens", 0) - previous.get("tokens", 0)
        if turns <= 0 and tokens <= 0:
            continue
        stage = previous.get("stage", "idle")
        seen_turns, seen_tokens = rows.get(stage, (0, 0))
        rows[stage] = (seen_turns + max(0, turns), seen_tokens + max(0, tokens))
    return rows


def cmd_timings(_args):
    """Measured, not self-reported: durations from audit timestamps, turns and
    tokens from transcript snapshots. Nothing here is a model's estimate."""
    state = load()
    rows = common.stage_timings(common.read_audit(state=state))
    if not rows:
        print("no stage transitions recorded yet.")
        return
    turns = stage_turns(state)
    has_turns = bool(turns)
    header = "%-18s %7s %7s %9s" if has_turns else "%-18s %7s"
    if has_turns:
        print(header % ("stage", "seconds", "turns", "tokens"))
    for stage, seconds, visits in rows:
        extra = "  (%d visits)" % visits if visits > 1 else ""
        if has_turns:
            stage_turn_count, stage_tokens = turns.get(stage, (0, 0))
            print("%-18s %6ds %7s %9s%s"
                  % (stage, seconds, stage_turn_count or "-",
                     stage_tokens or "-", extra))
        else:
            print("%-18s %6ds%s" % (stage, seconds, extra))
    total_turns = sum(t for t, _ in turns.values())
    total_tokens = sum(k for _, k in turns.values())
    if has_turns:
        print("%-18s %6ds %7d %9d  total"
              % ("ALL", sum(r[1] for r in rows), total_turns, total_tokens))
    else:
        print("%-18s %6ds  total" % ("ALL", sum(r[1] for r in rows)))
        print("(no turn counts yet - they accumulate as the Stop hook refreshes "
              "usage)")


def cmd_usage(args):
    """Record real token usage, summed from the Claude Code transcript.

    Nothing here is estimated by a model: the transcript is written by the
    harness, and these numbers are summed from it.
    """
    from_hook = bool(args.from_hook)
    path = args.transcript
    if from_hook and not path:
        try:
            payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
            path = payload.get("transcript_path")
        except (ValueError, OSError):
            path = None
    if not path:
        try:
            with open(common.transcript_pointer_path(), "r", encoding="utf-8") as f:
                path = f.read().strip()
        except OSError:
            path = None
    if not path:
        if from_hook:
            return  # a Stop hook must never shout at the user
        sys.exit("cf_state: no transcript path known (the gate records one once it runs).")

    state = load()
    if state is None:
        if from_hook:
            return
        sys.exit("cf_state: no active pipeline (.crunchflow/state.json missing).")

    # Resume where the last refresh stopped. The cursor is bound to the
    # transcript it was taken from: a new session means a new file, and
    # carrying an offset across would skip that file's opening messages.
    cursor = state.get("usage_cursor") or {}
    resuming = cursor.get("path") == path
    offset = int(cursor.get("offset") or 0) if resuming else 0
    delta, next_offset = common.parse_transcript(path, offset)
    totals = common.merge_usage(state.get("usage") if resuming else {}, delta)

    if not totals:
        if from_hook:
            return
        print("no usage records found in %s" % path)
        return

    state["usage"] = totals
    state["usage_source"] = path
    state["usage_cursor"] = {"path": path, "offset": next_offset}
    tokens = sum(v["input"] + v["output"] for v in totals.values())
    messages = sum(v["messages"] for v in totals.values())
    # A snapshot per refresh, tagged with the stage that was running. Consecutive
    # snapshots differ by the work done in between, which is what turns per stage
    # is: the pipeline measured its own tokens but never its own turn count.
    history = state.setdefault("usage_history", [])
    history.append({"ts": now(), "stage": state.get("stage", "idle"),
                    "messages": messages, "tokens": tokens})
    state["usage_history"] = history[-MAX_USAGE_HISTORY:]
    if delta:
        audit(state, "harness", "USAGE",
              "%d model(s), %d billed tokens (measured from transcript)"
              % (len(totals), tokens))
    save(state)
    for model, v in sorted(totals.items()):
        print("%-28s %5d msgs  in %8d  out %8d  cache_r %8d  cache_w %8d"
              % (model, v["messages"], v["input"], v["output"],
                 v["cache_read"], v["cache_write"]))


def issue_receipt(state):
    """Write .crunchflow/receipt.json for this run and bind it into the trail.

    Built after the closing entry, so the head it records includes it; then
    RECEIPT_ISSUED carries the receipt's sha256, so trail and receipt each
    commit to the other (see cf_receipt.py for what that does not prove).
    """
    receipt = cf_receipt.build(state)
    path = cf_receipt.receipt_path()
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(cf_receipt.render(receipt))
    os.replace(tmp, path)
    sha = cf_receipt.receipt_sha(receipt)
    audit(state, "harness", cf_receipt.ISSUED_EVENT,
          "sha256=%s .crunchflow/%s | trail head %s at entry %d"
          % (sha, cf_receipt.RECEIPT_BASENAME, (receipt["trail"]["head"] or "-")[:12],
             receipt["trail"]["entries"]))
    return receipt, sha


def print_receipt(receipt, sha):
    print("receipt: .crunchflow/%s (sha256 %s...)" % (cf_receipt.RECEIPT_BASENAME, sha[:12]))
    print("  trail head %s... at entry %d%s"
          % ((receipt["trail"]["head"] or "-")[:12], receipt["trail"]["entries"],
             "" if receipt["trail"]["intact_at_issue"]
             else "  - TRAIL WAS ALREADY BROKEN AT ISSUE"))
    print("  check it any time: cf_state.py verify-receipt")


def cmd_receipt(_args):
    state = require_state()
    receipt, sha = issue_receipt(state)
    save(state)
    print_receipt(receipt, sha)


def cmd_verify_receipt(args):
    """Check a receipt against its trail and the spec on disk. Reads only."""
    receipt_file = args.file or cf_receipt.receipt_path()
    trail_file = args.trail or common.audit_path()
    problems, notes = cf_receipt.verify(receipt_file, trail_file)
    if problems:
        lines = ["cf_state: receipt does NOT check out - %d problem(s):" % len(problems)]
        lines += ["  - %s" % p for p in problems]
        lines += ["  note: %s" % n for n in notes]
        sys.exit("\n".join(lines))
    print("receipt checks out: %s" % receipt_file)
    print("  the trail still contains the history it was issued on, its chain is "
          "intact, and it records this exact receipt.")
    for n in notes:
        print("  note: %s" % n)
    print("  Not a signature: anyone who can write .crunchflow/ could regenerate "
          "both consistently.")


def cmd_log(args):
    state = require_state()
    audit(state, args.actor, args.event, args.detail or "")
    save(state)
    print("logged: [%s] %s" % (args.actor, args.event))


def cmd_end(args):
    state = require_state()
    state["pipeline_active"] = False
    if args.status == "failed":
        state["failed_at"] = state.get("stage")
    state["stage"] = args.status
    state["finished"] = now()
    audit(state, "orchestrator", "PIPELINE_ENDED", args.status)
    receipt, sha = issue_receipt(state)
    save(state)
    print("pipeline ended: %s" % args.status)
    print_receipt(receipt, sha)


def cmd_reset(args):
    state = load()
    if state is None:
        sys.exit("cf_state: nothing to reset - no .crunchflow/state.json.")
    if state.get("pipeline_active") and not args.force:
        sys.exit(
            "cf_state: pipeline is still active (stage: %s). Re-run with --force "
            "if you really mean to abandon it." % state.get("stage")
        )
    mutation = os.path.join(state_dir(), "mutation.json")
    if os.path.exists(mutation):
        sys.exit("cf_state: a mutation is still live - run 'python mutate.py restore' "
                 "first, then reset.")
    log_authorised(state, "reset", authorise("reset", args.by))
    save(state)
    archive_dir = os.path.join(state_dir(), "archive")
    os.makedirs(archive_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(archive_dir, "state-%s.json" % stamp)
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(archive_dir, "state-%s-%d.json" % (stamp, n))
        n += 1
    os.replace(state_path(), dest)
    # The audit trail is archived beside the state it explains, never discarded.
    trail = common.audit_path()
    if os.path.exists(trail):
        os.replace(trail, dest[:-len(".json")] + "-audit.jsonl")
    # And so is the receipt that binds them.
    receipt = cf_receipt.receipt_path()
    if os.path.exists(receipt):
        os.replace(receipt, dest[:-len(".json")] + "-receipt.json")
    # So is the derived context index. It is rebuildable, but leaving it behind
    # would hand the NEXT run a set of indices describing the previous one's
    # spec. They would be caught - every index is sha-bound to its sources and
    # verified on read - but a stale index that never existed cannot be
    # mistakenly trusted by a consumer that forgets to verify.
    context = os.path.join(state_dir(), "context")
    if os.path.isdir(context):
        os.replace(context, dest[:-len(".json")] + "-context")
    print("state archived to %s - project is clean; run /crunch to start a new pipeline."
          % dest)


GITIGNORE = """\
# Written by CrunchFlow. Edit freely - it is never overwritten once it exists.
#
# Committed by default: the run's evidence and the layout it was held to.
# CI checks a pull request against these (scripts/cf_ci.py, action.yml):
#   receipt.json  - what was approved and the scopes the run was held to
#   audit.jsonl   - the hash-chained trail the receipt commits to
#   config.json   - the governed layout
#   evidence/     - the measured logs (test runs, TDD red/green/revert), which
#                   the receipt re-hashes when it is checked
# Everything else here is local working state.
*
!.gitignore
!receipt.json
!audit.jsonl
!config.json
!evidence/
!evidence/*
"""


def ensure_gitignore():
    """Commit the evidence, ignore the working state - unless told otherwise.

    Written once, only if missing: a project that has decided differently
    keeps its decision. Never fatal; a read-only checkout still governs.
    """
    path = os.path.join(state_dir(), ".gitignore")
    if os.path.exists(path):
        return
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as f:
            f.write(GITIGNORE)
    except OSError:
        pass


def main():
    p = argparse.ArgumentParser(prog="cf_state.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init")
    s.add_argument("--idea", required=True)
    s.add_argument("--quick", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("show")
    view = s.add_mutually_exclusive_group()
    view.add_argument("--key", help="one top-level key of the raw state, as JSON")
    view.add_argument("--projection", choices=PROJECTIONS,
                      help="a bounded view: orchestrator (no audit) or "
                           "status (+ the audit tail and event counts)")
    s.add_argument("--audit-tail", type=int, default=DEFAULT_AUDIT_TAIL,
                   help="entries the 'status' projection includes (default %d; 0 for "
                        "none). The full trail is always audit.jsonl."
                        % DEFAULT_AUDIT_TAIL)
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("budgets", help="measure every artifact against its budget")
    s.set_defaults(fn=cmd_budgets)

    s = sub.add_parser("govern", help="start a governed session (scope + audit, no pipeline)")
    s.add_argument("--intent", required=True, help="what this session is for")
    s.add_argument("--scope", help="comma-separated paths the AI may write (default: all)")
    s.set_defaults(fn=cmd_govern)

    s = sub.add_parser("govern-end")
    s.set_defaults(fn=cmd_govern_end)

    s = sub.add_parser("config", help="show or set which paths the gate governs")
    s.add_argument("--preset", choices=sorted(common.PRESETS))
    s.add_argument("--detect", action="store_true",
                   help="guess the layout from go.mod / pom.xml / package.json / pyproject.toml")
    s.add_argument("--code-roots", help="comma-separated prefixes the scope guard governs")
    s.add_argument("--test-roots", help="comma-separated prefixes holding tests")
    s.add_argument("--qa-test-root", help="where QA writes its own tests")
    s.add_argument("--docs-root", help="where the pipeline writes its documents")
    s.add_argument("--traceability", choices=common.TRACEABILITY_MODES,
                   help="strict: an acceptance criterion no test names is a "
                        "traceability gap (standard: a warning)")
    s.add_argument("--force", action="store_true",
                   help="change the layout mid-run (audited; moves the boundary a build is held to)")
    s.add_argument("--approvers", metavar="NAMES",
                   help="comma-separated people who may pass a human-only operation "
                        "('none' clears the list)")
    s.add_argument("--by", metavar="NAME",
                   help="the person authorising it - a human-only operation")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("set-stage")
    s.add_argument("stage")
    s.add_argument("--force", action="store_true",
                   help="skip transition/precondition checks (human recovery; audited)")
    s.add_argument("--by", metavar="NAME",
                   help="the person authorising it - a human-only operation")
    s.set_defaults(fn=cmd_set_stage)

    s = sub.add_parser("spec-score")
    s.add_argument("score", type=spec_score_arg)
    s.set_defaults(fn=cmd_spec_score)

    s = sub.add_parser("approve")
    s.add_argument("--by", metavar="NAME",
                   help="the person authorising it - a human-only operation")
    s.set_defaults(fn=cmd_approve)

    s = sub.add_parser("verify-spec")
    s.set_defaults(fn=cmd_verify_spec)

    s = sub.add_parser("receipt", help="(re)issue .crunchflow/receipt.json for this run")
    s.set_defaults(fn=cmd_receipt)

    s = sub.add_parser("verify-receipt",
                       help="check a receipt against its trail and the spec (read-only)")
    s.add_argument("--file", help="a receipt other than .crunchflow/receipt.json")
    s.add_argument("--trail", help="the trail to check it against "
                                   "(default .crunchflow/audit.jsonl)")
    s.set_defaults(fn=cmd_verify_receipt)

    s = sub.add_parser("verify-trail",
                       help="check the audit trail's hash chain (read-only)")
    s.add_argument("--file", help="a trail other than .crunchflow/audit.jsonl, "
                                  "e.g. an archived state-<stamp>-audit.jsonl")
    s.set_defaults(fn=cmd_verify_trail)

    s = sub.add_parser("commands")
    s.add_argument("--key", choices=["boot", "test"])
    s.set_defaults(fn=cmd_commands)

    s = sub.add_parser("start-task")
    s.add_argument("--id", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--files", required=True, help="comma-separated relative paths")
    s.set_defaults(fn=cmd_start_task)

    s = sub.add_parser("complete-task")
    s.add_argument("--unproven", metavar="REASON",
                   help="complete without a TDD proof - a human's call, audited")
    s.add_argument("--by", metavar="NAME",
                   help="the person authorising it - a human-only operation")
    s.set_defaults(fn=cmd_complete_task)

    s = sub.add_parser("request-file")
    s.add_argument("path")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_request_file)

    s = sub.add_parser("qa-record",
                       help="record the ACs QA authored tests for, and snapshot "
                            "code shas so the next loop can mutate what changed")
    s.add_argument("--acs", required=True,
                   help="the AC IDs the QA tests now cover (commas or spaces)")
    s.add_argument("--files", help="comma-separated QA test files written")
    s.set_defaults(fn=cmd_qa_record)

    s = sub.add_parser("qa-loop")
    s.set_defaults(fn=cmd_qa_loop)

    s = sub.add_parser("timings")
    s.set_defaults(fn=cmd_timings)

    s = sub.add_parser("usage")
    s.add_argument("--transcript", help="path to a Claude Code transcript JSONL")
    s.add_argument("--from-hook", action="store_true",
                   help="read transcript_path from hook JSON on stdin (Stop hook)")
    s.set_defaults(fn=cmd_usage)

    s = sub.add_parser("log")
    s.add_argument("actor")
    s.add_argument("event")
    s.add_argument("--detail")
    s.set_defaults(fn=cmd_log)

    s = sub.add_parser("end")
    s.add_argument("--status", choices=["done", "failed"], required=True)
    s.set_defaults(fn=cmd_end)

    s = sub.add_parser("reset")
    s.add_argument("--force", action="store_true")
    s.add_argument("--by", metavar="NAME",
                   help="the person authorising it - a human-only operation")
    s.set_defaults(fn=cmd_reset)

    args = p.parse_args()

    read_only = ("show", "timings", "verify-spec", "verify-trail", "verify-receipt",
                 "commands", "budgets")
    if args.cmd in read_only:  # read-only: no lock needed
        args.fn(args)
        return

    # Only these may bring .crunchflow/ into being. Every other command acts on
    # state that already exists, and the makedirs below is here for the lock
    # file, not for them - so without this guard, merely invoking one created a
    # state directory in a repository that never opted in. That is not
    # hypothetical: `usage --from-hook` is a Stop hook, so it runs at the end of
    # every turn in every project the plugin is enabled for, and its no-state
    # path returns silently - silently, but one directory later. Bail before the
    # lock instead and let each command's own no-state path run: with no
    # directory there is no state file, hence nothing for the lock to serialise.
    creates_state = ("init", "govern", "config")
    if args.cmd not in creates_state and not os.path.isdir(state_dir()):
        args.fn(args)
        return

    os.makedirs(state_dir(), exist_ok=True)
    ensure_gitignore()
    lock = lock_path()
    if not acquire_lock(lock):
        sys.exit(
            "cf_state: could not acquire .crunchflow/state.lock within %ss - "
            "another cf_state.py is running. Retry in a moment." % int(LOCK_TIMEOUT)
        )
    try:
        args.fn(args)
    finally:
        release_lock(lock)


if __name__ == "__main__":
    main()
