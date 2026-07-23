#!/usr/bin/env python3
"""cf_state.py — the ONLY writer of .crunchflow/state.json.

Every pipeline actor (orchestrator command, agents via Bash, the human via
/crunch-approve) mutates state through this CLI, so the gate hook and the
dashboard always read one consistent source of truth, and every mutation
lands in the audit trail.

All mutating commands run under .crunchflow/state.lock (the gate hook takes
the same lock for its audit writes), so parallel agents — e.g. the three
architects — can't lose each other's updates.

Usage:
  python cf_state.py init --idea "expense tracker" [--quick]
  python cf_state.py show [--key stage]
  python cf_state.py set-stage <stage>
  python cf_state.py spec-score <n>
  python cf_state.py approve                      # HUMAN gate — flips spec_approved
  python cf_state.py start-task --id T1 --title "..." --files "src/a.py,tests/test_a.py"
  python cf_state.py complete-task
  python cf_state.py request-file <path> --reason "..."   # max 3 grants per task
  python cf_state.py qa-loop                      # increments; fails pipeline after 3
  python cf_state.py metric <stage> --seconds 41 --model haiku
  python cf_state.py log <actor> <event> [--detail "..."]
  python cf_state.py end --status done|failed
  python cf_state.py reset [--force]              # archive a finished/failed run
"""
import argparse
import datetime
import json
import os
import sys
import time

STAGES = [
    "idle", "analyst", "architects", "judge", "awaiting_approval",
    "planner", "developer", "qa", "release", "done", "failed",
]
MAX_QA_LOOPS = 3
MAX_AUDIT = 500
MAX_FILE_REQUESTS = 3   # scope extensions per task before a human must step in
LOCK_TIMEOUT = 10.0
LOCK_STALE = 30.0       # a lock file older than this belongs to a dead process


def state_dir():
    return os.path.join(os.getcwd(), ".crunchflow")


def state_path():
    return os.path.join(state_dir(), "state.json")


def lock_path():
    return os.path.join(state_dir(), "state.lock")


def now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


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
    for i in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a reader briefly holds the file
            time.sleep(0.05)
    os.replace(tmp, path)


def audit(state, actor, event, detail=""):
    state.setdefault("audit", []).append(
        {"ts": now(), "actor": actor, "event": event, "detail": detail}
    )
    state["audit"] = state["audit"][-MAX_AUDIT:]


def require_state():
    state = load()
    if state is None:
        sys.exit("cf_state: no active pipeline (.crunchflow/state.json missing). Run init first.")
    return state


def cmd_init(args):
    existing = load()
    if existing and existing.get("pipeline_active"):
        sys.exit(
            "cf_state: a pipeline is already active (stage: %s). Finish it, or run "
            "'end --status failed' then 'reset' to abandon it." % existing.get("stage")
        )
    state = {
        "pipeline_active": True,
        "mode": "quick" if args.quick else "full",
        "idea": args.idea,
        "stage": "idle",
        "spec_approved": False,
        "spec_score": None,
        "current_task": None,
        "tasks": [],
        "qa_loops": 0,
        "started": now(),
        "metrics": {},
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
    prev = state.get("stage")
    state["stage"] = args.stage
    audit(state, "orchestrator", "STAGE", "%s -> %s" % (prev, args.stage))
    save(state)
    print("stage: %s" % args.stage)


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
    state["spec_approved"] = True
    state["stage"] = "planner"
    audit(state, "human", "SPEC_APPROVED", "spec_approved=true via /crunch-approve")
    save(state)
    print("spec approved by human. Stage -> planner.")


def cmd_start_task(args):
    state = require_state()
    files = [f.strip().replace("\\", "/") for f in args.files.split(",") if f.strip()]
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
    audit(state, "orchestrator", "TASK_STARTED", "%s: %s | files: %s" % (args.id, args.title, files))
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
    rel = args.path.replace("\\", "/").lstrip("./")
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
          "%s added to %s allowed_files (grant %d/%d) — reason: %s"
          % (rel, task["id"], task["file_requests"], MAX_FILE_REQUESTS, args.reason))
    save(state)
    print("granted (%d/%d): %s added to task %s scope (logged in audit trail)."
          % (task["file_requests"], MAX_FILE_REQUESTS, rel, task["id"]))


def cmd_qa_loop(_args):
    state = require_state()
    state["qa_loops"] = state.get("qa_loops", 0) + 1
    n = state["qa_loops"]
    if n > MAX_QA_LOOPS:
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


def cmd_metric(args):
    state = require_state()
    state.setdefault("metrics", {})[args.stage] = {
        "seconds": args.seconds, "model": args.model,
    }
    save(state)
    print("metric recorded: %s %ss (%s)" % (args.stage, args.seconds, args.model))


def cmd_log(args):
    state = require_state()
    audit(state, args.actor, args.event, args.detail or "")
    save(state)
    print("logged: [%s] %s" % (args.actor, args.event))


def cmd_end(args):
    state = require_state()
    state["pipeline_active"] = False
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
        sys.exit("cf_state: a mutation is still live - run 'python mutate.py restore' first, then reset.")
    archive_dir = os.path.join(state_dir(), "archive")
    os.makedirs(archive_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(archive_dir, "state-%s.json" % stamp)
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(archive_dir, "state-%s-%d.json" % (stamp, n))
        n += 1
    os.replace(state_path(), dest)
    print("state archived to %s - project is clean; run /crunch to start a new pipeline." % dest)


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
    s.set_defaults(fn=cmd_set_stage)

    s = sub.add_parser("spec-score")
    s.add_argument("score", type=int)
    s.set_defaults(fn=cmd_spec_score)

    s = sub.add_parser("approve")
    s.set_defaults(fn=cmd_approve)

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

    s = sub.add_parser("metric")
    s.add_argument("stage")
    s.add_argument("--seconds", type=int, required=True)
    s.add_argument("--model", default="unknown")
    s.set_defaults(fn=cmd_metric)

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

    if args.cmd == "show":  # read-only: no lock needed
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
