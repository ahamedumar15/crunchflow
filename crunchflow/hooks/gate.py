#!/usr/bin/env python3
"""CrunchFlow governance gate — PreToolUse hook.

The deterministic referee. Claude Code calls this before EVERY Write/Edit/
MultiEdit/NotebookEdit. It reads .crunchflow/state.json and decides
ALLOW or DENY. Plain Python: it cannot be persuaded, prompted, or tricked.

Rules (top-down):
  0. .crunchflow/** is written only via cf_state.py           -> DENY
  1. No pipeline active: src/tests edits allowed but LOGGED   -> ALLOW (escape hatch)
  2. Spec/tasks docs are frozen once building starts          -> DENY
  3. No src/ writes before the human approved the spec        -> DENY
  4. src/ writes only happen in the developer stage           -> DENY
  5. Developer: only the current task's allowed_files         -> DENY out of scope
  6. QA: never writes src/, own tests go in tests/qa/ only    -> DENY
  7. Everything else                                          -> ALLOW (+ audit log)

Audit writes go through .crunchflow/state.lock — the same lock cf_state.py
uses — so parallel agents cannot erase each other's trail. Locking is
best-effort here: it may delay an audit entry, never a gate decision.

Exit contract: JSON permissionDecision on stdout, exit 0.
"""
import datetime
import json
import os
import sys
import time

MAX_AUDIT = 500
LOCK_TIMEOUT = 2.0   # audit is best-effort; never stall a gate decision
LOCK_STALE = 30.0    # a lock file older than this belongs to a dead process


def now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def lock_path_for(state_path):
    return os.path.join(os.path.dirname(state_path), "state.lock")


def acquire_lock(lock_path, timeout):
    """Portable exclusive lock: atomic O_CREAT|O_EXCL, retry until timeout."""
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock_path) > LOCK_STALE:
                    os.unlink(lock_path)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                return False
            time.sleep(0.05)
        except OSError:
            return False


def release_lock(lock_path):
    try:
        os.unlink(lock_path)
    except OSError:
        pass


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_state(path, state):
    try:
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
    except OSError:
        pass  # never let audit failure break the gate decision


def audit(state_path, state, event, detail):
    """Append under the state lock, re-reading first so concurrent writers
    don't erase each other. Skipped silently if the lock can't be had."""
    if state is None:
        return
    lock = lock_path_for(state_path)
    if not acquire_lock(lock, LOCK_TIMEOUT):
        return
    try:
        fresh = load_state(state_path)
        if fresh is None:
            return
        fresh.setdefault("audit", []).append(
            {"ts": now(), "actor": "hook", "event": event, "detail": detail}
        )
        fresh["audit"] = fresh["audit"][-MAX_AUDIT:]
        save_state(state_path, fresh)
    finally:
        release_lock(lock)


def decide(decision, reason=""):
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision,
                    "permissionDecisionReason": reason,
                }
            }
        )
    )
    sys.exit(0)


def allow():
    sys.exit(0)  # empty output = defer to normal permission flow


def deny(reason):
    decide("deny", "CrunchFlow gate: " + reason)


def main():
    try:
        # Read raw bytes and decode as utf-8-sig so a UTF-8 BOM (e.g. from a
        # PowerShell pipe) is stripped regardless of the OS locale — decoding
        # with the platform default (cp1252 on Windows) would mangle it and
        # fail the gate open. UnicodeDecodeError is a ValueError, so bad bytes
        # still fall through to allow() — a decode error is never a reason to
        # block a write the gate can't even parse.
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except ValueError:
        allow()

    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not file_path:
        allow()

    cwd = data.get("cwd") or os.getcwd()
    try:
        rel = os.path.relpath(os.path.abspath(file_path), os.path.abspath(cwd))
    except ValueError:
        allow()  # Windows: different drive than cwd — not ours to govern
    rel = rel.replace("\\", "/")
    if rel.startswith(".."):
        allow()  # outside this project — not ours to govern

    # ck: case-folded comparison key. On a case-insensitive filesystem
    # (Windows) SRC/app.py, Src/App.py and src/app.py are the SAME file, so
    # every rule below must classify them identically — otherwise the whole
    # governance layer is bypassed just by varying case. os.path.normcase
    # lowercases (and \-folds) on Windows and is a no-op on POSIX, where SRC/
    # genuinely is a different directory, so this stays correct on both.
    # rel (original case) is kept for human-readable audit/deny messages.
    ck = os.path.normcase(rel).replace("\\", "/")

    in_src = ck.startswith("src/") or ck == "src"
    in_tests = ck.startswith("tests/")
    in_qa_tests = ck.startswith("tests/qa/")
    protected_doc = ck in ("docs/02-spec.md", "docs/03-tasks.md")

    # Rule 0 — the state file has exactly one writer: cf_state.py.
    if ck.startswith(".crunchflow/") or ck == ".crunchflow":
        deny(
            "CrunchFlow state is written only through cf_state.py. "
            "Direct edits to .crunchflow/ are not allowed."
        )

    state_path = os.path.join(cwd, ".crunchflow", "state.json")
    state = load_state(state_path)
    active = bool(state and state.get("pipeline_active"))

    # Rule 1 — escape hatch: outside a pipeline everything is allowed, but
    # code edits leave a trace. Governance is scoped, not oppressive.
    if not active:
        if in_src or in_tests or protected_doc:
            audit(
                state_path,
                state,
                "ESCAPE_HATCH",
                "%s %s allowed outside pipeline (logged)" % (tool, rel),
            )
        allow()

    stage = state.get("stage", "idle")
    approved = bool(state.get("spec_approved"))

    # Rule 2 — nobody rewrites the spec or tasks to match the code.
    if protected_doc and stage in ("developer", "qa", "release"):
        audit(state_path, state, "BLOCKED", "%s %s frozen during %s" % (tool, rel, stage))
        deny(
            "%s is frozen during the %s stage. The spec/tasks were approved by a "
            "human; code must match them, not the other way around." % (rel, stage)
        )

    # Rule 3 — the human gate is real.
    if in_src and not approved:
        audit(state_path, state, "BLOCKED", "%s %s — no approved spec" % (tool, rel))
        deny(
            "No approved spec. Run /crunch to produce docs/02-spec.md, have a human "
            "review it, then /crunch-approve. Until then src/ is read-only."
        )

    # Rule 6 — QA is an examiner, not a repairman.
    if stage == "qa":
        if in_src:
            audit(state_path, state, "BLOCKED", "%s %s — QA may not edit code" % (tool, rel))
            deny(
                "QA cannot edit src/. An examiner who can fix the exam is not an "
                "examiner. Report the failure in docs/04-qa-report.md instead."
            )
        if in_tests and not in_qa_tests:
            audit(state_path, state, "BLOCKED", "%s %s — QA tests live in tests/qa/" % (tool, rel))
            deny("QA writes its OWN tests under tests/qa/ only — never the developer's tests.")
        if in_qa_tests:
            audit(state_path, state, "ALLOWED", "%s %s (qa)" % (tool, rel))
        allow()

    # Rule 4 — src/ is only ever written during the developer stage.
    if in_src and stage != "developer":
        audit(state_path, state, "BLOCKED", "%s %s — src writes only in developer stage (now: %s)" % (tool, rel, stage))
        deny("src/ is only written during the developer stage (current stage: %s)." % stage)

    # Rule 5 — the scope guard: only the current task's files.
    if stage == "developer" and (in_src or in_tests):
        task = state.get("current_task") or {}
        raw_allowed = [
            a.replace("\\", "/").lstrip("./") for a in (task.get("allowed_files") or [])
        ]
        # Fold the allowed set the same way as ck, so a correctly-scoped write
        # is matched regardless of case on Windows (and stays exact on POSIX).
        allowed = {os.path.normcase(a).replace("\\", "/") for a in raw_allowed}
        if ck not in allowed:
            audit(
                state_path,
                state,
                "BLOCKED",
                "%s %s — outside task %s scope %s" % (tool, rel, task.get("id", "?"), sorted(raw_allowed)),
            )
            deny(
                "'%s' is not in task %s's allowed files: %s. If you genuinely need it, "
                "run: python <plugin>/scripts/cf_state.py request-file %s --reason \"...\" "
                "(the extension is logged in the audit trail)."
                % (rel, task.get("id", "?"), sorted(raw_allowed), rel)
            )
        audit(state_path, state, "ALLOWED", "%s %s (task %s)" % (tool, rel, task.get("id", "?")))
        allow()

    # Rule 7 — default: allow; code-adjacent writes still leave a trace.
    if in_src or in_tests or protected_doc:
        audit(state_path, state, "ALLOWED", "%s %s (stage %s)" % (tool, rel, stage))
    allow()


if __name__ == "__main__":
    main()
