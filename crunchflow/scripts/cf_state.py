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
itself is append-only (.crunchflow/audit.jsonl) and is never truncated.

Usage:
  python cf_state.py init --idea "expense tracker" [--quick]
  python cf_state.py show [--key stage]
  python cf_state.py set-stage <stage> [--force]
  python cf_state.py spec-score <n>
  python cf_state.py approve                      # HUMAN gate - hash-binds the spec
  python cf_state.py verify-spec                  # does the spec still match approval?
  python cf_state.py commands [--key boot|test]    # what approval authorised QA to run
  python cf_state.py start-task --id T1 --title "..." --files "src/a.py,tests/test_a.py"
  python cf_state.py complete-task
  python cf_state.py request-file <path> --reason "..."   # max 3 grants per task
  python cf_state.py qa-loop                      # increments; fails pipeline after 3
  python cf_state.py timings                      # measured stage durations
  python cf_state.py usage [--transcript P | --from-hook]  # real token counts
  python cf_state.py log <actor> <event> [--detail "..."]
  python cf_state.py end --status done|failed
  python cf_state.py reset [--force]              # archive a finished/failed run
"""
import argparse
import datetime
import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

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
PRECONDITIONS = {
    "architects": ("docs/01-brief.md", "the Analyst's brief"),
    "judge": ("docs/design-*.md", "at least one Architect design"),
    "awaiting_approval": ("docs/02-spec.md", "the merged spec"),
    "developer": ("docs/03-tasks.md", "the Planner's task list"),
    "release": ("docs/04-qa-report.md", "the QA report"),
}

SPEC_DOC = "docs/02-spec.md"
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
MAX_FILE_REQUESTS = 3   # scope extensions per task before a human must step in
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


def check_precondition(stage):
    """None if the stage may start, else the reason it may not."""
    rule = PRECONDITIONS.get(stage)
    if not rule:
        return None
    pattern, description = rule
    if glob.glob(os.path.join(os.getcwd(), *pattern.split("/"))):
        return None
    return ("stage '%s' needs %s first - %s does not exist. The pipeline builds on "
            "artifacts, not on intentions." % (stage, description, pattern))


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


def cmd_init(args):
    existing = load()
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
        "usage": {},
        "audit": [],
    }
    audit(state, "orchestrator", "PIPELINE_STARTED",
          "%s mode: %s" % (state["mode"], args.idea))
    save(state)
    print("pipeline initialized (%s mode): %s" % (state["mode"], args.idea))


def cmd_show(args):
    state = load() or {"pipeline_active": False, "stage": "idle"}
    if args.key:
        print(json.dumps(state.get(args.key)))
    else:
        print(json.dumps(state, indent=2))


def cmd_set_stage(args):
    if args.stage not in STAGES:
        sys.exit("cf_state: unknown stage '%s' (valid: %s)" % (args.stage, ", ".join(STAGES)))
    state = require_state()
    prev = state.get("stage", "idle")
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
    state["stage"] = args.stage
    audit(state, "orchestrator", "STAGE_FORCED" if args.force else "STAGE",
          "%s -> %s" % (prev, args.stage))
    save(state)
    print("stage: %s%s" % (args.stage, " (FORCED - audited)" if args.force else ""))


def cmd_spec_score(args):
    state = require_state()
    state["spec_score"] = args.score
    audit(state, "judge", "SPEC_SCORE", str(args.score))
    save(state)
    print("spec score: %s/10" % args.score)


def cmd_approve(_args):
    state = require_state()
    if state.get("stage") != "awaiting_approval":
        sys.exit(
            "cf_state: nothing to approve - stage is '%s', not 'awaiting_approval'."
            % state.get("stage")
        )
    spec_file = os.path.join(os.getcwd(), *SPEC_DOC.split("/"))
    try:
        with open(spec_file, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        sys.exit("cf_state: cannot approve - %s does not exist. There is nothing to "
                 "approve until the Judge has written a spec." % SPEC_DOC)
    if len(lines) < MIN_SPEC_LINES:
        sys.exit(
            "cf_state: cannot approve - %s has only %d non-blank lines (minimum %d). "
            "An empty spec waved through by a human is worse than no gate at all."
            % (SPEC_DOC, len(lines), MIN_SPEC_LINES)
        )
    commands = common.extract_run_commands()
    if not commands:
        sys.exit(UNRUNNABLE_SPEC % SPEC_DOC)
    digest = common.spec_sha256()
    state["spec_approved"] = True
    state["spec_sha256"] = digest
    state["spec_approved_at"] = now()
    state["approved_commands"] = commands
    state["stage"] = "planner"
    audit(state, "human", "SPEC_APPROVED", "%s sha256=%s" % (SPEC_DOC, digest))
    audit(state, "human", "APPROVED_COMMANDS",
          "; ".join("%s=%s" % (k, v) for k, v in sorted(commands.items())))
    audit(state, "human", "STAGE", "awaiting_approval -> planner")
    save(state)
    print("spec approved by human (sha256 %s...). Stage -> planner." % digest[:12])
    print("The gate now denies src/ and tests/ writes if %s changes by a single byte."
          % SPEC_DOC)
    print("")
    print("Authorised to execute (recorded in state; QA uses these, not the file):")
    for kind in ("boot", "test"):
        if commands.get(kind):
            print("  %-6s %s" % (kind + ":", commands[kind]))
        else:
            print("  %-6s none named in the spec - QA must report that it could not %s"
                  % (kind + ":", "boot the app" if kind == "boot" else "run the tests"))


def cmd_verify_spec(_args):
    state = load()
    if not state or not state.get("spec_approved"):
        print("no approved spec - nothing to verify.")
        return
    approved = state.get("spec_sha256")
    current = common.spec_sha256()
    if current is None:
        sys.exit("cf_state: %s is MISSING but was approved (sha256 %s). The gate is "
                 "blocking code writes." % (SPEC_DOC, approved))
    if current != approved:
        sys.exit("cf_state: %s NO LONGER MATCHES the approved spec.\n  approved: %s\n"
                 "  on disk:  %s\nThe gate is blocking code writes until the approved "
                 "bytes are restored, or a human re-approves."
                 % (SPEC_DOC, approved, current))
    print("spec matches approval (sha256 %s...)." % current[:12])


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


def cmd_start_task(args):
    state = require_state()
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
    task = {"id": args.id, "title": args.title, "allowed_files": files, "file_requests": 0}
    state["current_task"] = task
    existing = next((t for t in state["tasks"] if t["id"] == args.id), None)
    if existing:
        existing["status"] = "in_progress"
        existing["allowed_files"] = list(files)
        existing["file_requests"] = 0
    else:
        state["tasks"].append({"id": args.id, "title": args.title, "status": "in_progress",
                               "allowed_files": files, "file_requests": 0})
    audit(state, "orchestrator", "TASK_STARTED",
          "%s: %s | files: %s" % (args.id, args.title, files))
    save(state)
    print("task %s started; developer scope locked to: %s" % (args.id, files))


def cmd_complete_task(_args):
    state = require_state()
    task = state.get("current_task")
    if not task:
        sys.exit("cf_state: no current task.")
    for t in state["tasks"]:
        if t["id"] == task["id"]:
            t["status"] = "done"
    audit(state, "developer", "TASK_DONE", task["id"])
    state["current_task"] = None
    save(state)
    print("task %s complete." % task["id"])


def cmd_request_file(args):
    state = require_state()
    task = state.get("current_task")
    if not task:
        sys.exit("cf_state: no current task - request-file only works mid-task.")
    rel = normalize_rel(args.path)
    if rel is None:
        sys.exit("cf_state: '%s' is not a path inside this project. Scope grants are "
                 "project-relative; traversal is refused, not rewritten." % args.path)
    if rel in task.get("allowed_files", []):
        print("'%s' is already in task %s scope - nothing to do." % (rel, task["id"]))
        return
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


def cmd_qa_loop(_args):
    state = require_state()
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


def cmd_timings(_args):
    """Measured, not self-reported: durations derived from audit timestamps."""
    state = load()
    rows = common.stage_timings(common.read_audit(state=state))
    if not rows:
        print("no stage transitions recorded yet.")
        return
    for stage, seconds, visits in rows:
        extra = "  (%d visits)" % visits if visits > 1 else ""
        print("%-18s %5ds%s" % (stage, seconds, extra))
    print("%-18s %5ds  total" % ("ALL", sum(r[1] for r in rows)))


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

    totals = common.parse_transcript(path)
    state = load()
    if state is None:
        if from_hook:
            return
        sys.exit("cf_state: no active pipeline (.crunchflow/state.json missing).")
    if not totals:
        if from_hook:
            return
        print("no usage records found in %s" % path)
        return
    state["usage"] = totals
    state["usage_source"] = path
    tokens = sum(v["input"] + v["output"] for v in totals.values())
    audit(state, "harness", "USAGE",
          "%d model(s), %d billed tokens (measured from transcript)" % (len(totals), tokens))
    save(state)
    for model, v in sorted(totals.items()):
        print("%-28s %5d msgs  in %8d  out %8d  cache_r %8d  cache_w %8d"
              % (model, v["messages"], v["input"], v["output"],
                 v["cache_read"], v["cache_write"]))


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
    save(state)
    print("pipeline ended: %s" % args.status)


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
    print("state archived to %s - project is clean; run /crunch to start a new pipeline."
          % dest)


def main():
    p = argparse.ArgumentParser(prog="cf_state.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init")
    s.add_argument("--idea", required=True)
    s.add_argument("--quick", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("show")
    s.add_argument("--key")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("set-stage")
    s.add_argument("stage")
    s.add_argument("--force", action="store_true",
                   help="skip transition/precondition checks (human recovery; audited)")
    s.set_defaults(fn=cmd_set_stage)

    s = sub.add_parser("spec-score")
    s.add_argument("score", type=int)
    s.set_defaults(fn=cmd_spec_score)

    s = sub.add_parser("approve")
    s.set_defaults(fn=cmd_approve)

    s = sub.add_parser("verify-spec")
    s.set_defaults(fn=cmd_verify_spec)

    s = sub.add_parser("commands")
    s.add_argument("--key", choices=["boot", "test"])
    s.set_defaults(fn=cmd_commands)

    s = sub.add_parser("start-task")
    s.add_argument("--id", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--files", required=True, help="comma-separated relative paths")
    s.set_defaults(fn=cmd_start_task)

    s = sub.add_parser("complete-task")
    s.set_defaults(fn=cmd_complete_task)

    s = sub.add_parser("request-file")
    s.add_argument("path")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_request_file)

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
    s.set_defaults(fn=cmd_reset)

    args = p.parse_args()

    if args.cmd in ("show", "timings", "verify-spec", "commands"):  # read-only: no lock needed
        args.fn(args)
        return

    os.makedirs(state_dir(), exist_ok=True)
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
