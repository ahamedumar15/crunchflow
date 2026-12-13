#!/usr/bin/env python3
"""CrunchFlow integrity check - what a command actually changed (IMP-16).

The gate (gate.py) judges a command BEFORE it runs, from its text. It cannot
see what a program does from inside its own process: a planted module that a
test runner imports, a path built at run time, `node -e`. Those were the
escapes the benchmark kept reporting. This hook looks AFTER instead: it keeps
a fingerprint of every file the rules protect and, at each checkpoint, judges
every change since the last one with the gate's own rules (gate.evaluate - one
rule set, not two). A change the rules refuse is undone - a modified or
deleted file is restored from the copy kept here, a new one is moved to
quarantine - recorded as BLOCKED, and the agent is told.

Checkpoints: after every shell command (PostToolUse, and PostToolUseFailure -
a failing command fires only that one), when a subagent stops, and before every
call that can change a file - gate.py runs the checkpoint before it decides, so
what a background or interrupted command left behind is caught there.

What is watched during a run: source files (by extension) anywhere in the
project, and the pipeline documents - except the spec, which is bound by its
approved sha256 instead: a human may edit it after approval and re-approve,
and every code write is refused until they do. Not watched: other files (data,
manifests, generated pages), .git, .crunchflow, caches and virtualenvs.

The check cannot tell who made a change. During a run, a person editing a
protected file in their editor outside what the current stage allows is undone
like anyone else; edit between runs, or within the rules.

Every stage change is a cf_state.py command, and the gate checkpoints before
that command runs, so a change is judged while the stage it was made in still
holds. A change is refused only if the rules refuse it under the state at the
last checkpoint AND under the state now - so a command that legitimately moves the
pipeline on (`cf_state.py set-stage`) is not judged by a stage it was not in.
The plugin's own `cf_trace.py --write` updates the QA report in release and is
excused for exactly that file; QA's mutation spot-check (mutate.py) is excused
for exactly the one line its record names, while that record is live.

Limits: it detects after the fact, so a forbidden change exists briefly
before it is undone; a process still running after the checkpoint (a
background job) is caught only at the next one; and the fingerprints live in
.crunchflow/integrity/, which a program that knows their format can rewrite
from inside its own process - like the receipt, this is not a signature.

Outside a run nothing is watched and nothing is changed. A crash here never
blocks a tool call: the gate remains the primary control.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate  # noqa: E402

SKIP_DIRS = {".git", ".crunchflow", ".hg", ".svn", "node_modules", "__pycache__",
             ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".venv",
             "venv", "env", ".idea", ".vscode"}
STORE = os.path.join(".crunchflow", "integrity")
TRACE_WRITE_RE = re.compile(r"cf_trace\.py[\"']?(?=\s|$).*\s--write\b")
LOCK_WAIT = 10.0
LOCK_STALE = 60.0


# --- what is watched --------------------------------------------------------

def watched(ck, config):
    """Is this file one the rules protect?"""
    if gate.is_source(ck):
        return True
    docs = config["docs"] + "/"
    if not ck.startswith(docs) or "/" in ck[len(docs):]:
        return False
    name = ck[len(docs):]
    return name in ("01-brief.md", "03-tasks.md", "04-qa-report.md") or (
        name.startswith("design-") and name.endswith(".md"))


def scan(cwd, config):
    """{rel: (size, mtime_ns)} for every watched file."""
    out = {}
    root = os.path.abspath(cwd)
    plugin = os.path.normcase(os.path.realpath(gate.PLUGIN_ROOT))
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info")
                   and os.path.normcase(os.path.realpath(os.path.join(here, d))) != plugin]
        for name in files:
            full = os.path.join(here, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if not watched(gate.casekey(rel), config):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


# --- the store --------------------------------------------------------------

def store_path(cwd, *parts):
    return os.path.join(cwd, STORE, *parts)


def keep(cwd, rel):
    """Copy a file into the object store; its sha256, or None if unreadable."""
    full = os.path.join(cwd, *rel.split("/"))
    try:
        digest = sha256(full)
    except OSError:
        return None
    obj = store_path(cwd, "objects", digest)
    if not os.path.exists(obj):
        os.makedirs(os.path.dirname(obj), exist_ok=True)
        tmp = obj + ".tmp"
        shutil.copyfile(full, tmp)
        os.replace(tmp, obj)
    return digest


def load_manifest(cwd):
    try:
        with open(store_path(cwd, "manifest.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and isinstance(data.get("files"), dict) \
            else None
    except (OSError, ValueError):
        return None


def save_manifest(cwd, files, state):
    path = store_path(cwd, "manifest.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"files": files, "state": state}, f)
    os.replace(tmp, path)


def baseline(cwd, config, state, stats=None):
    """Record every watched file as it is now."""
    stats = scan(cwd, config) if stats is None else stats
    files = {}
    for rel, (size, mtime) in stats.items():
        digest = keep(cwd, rel)
        if digest is not None:
            files[rel] = [size, mtime, digest]
    save_manifest(cwd, files, state)
    return files


class Lock:
    """One checkpoint at a time: parallel tool calls each fire hooks."""

    def __init__(self, cwd):
        self.path = store_path(cwd, "lock")
        self.held = False

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        deadline = time.time() + LOCK_WAIT
        while True:
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > LOCK_STALE:
                        os.unlink(self.path)
                        continue
                except OSError:
                    continue
                if time.time() > deadline:
                    return self                  # check anyway, unserialised
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self.held:
            try:
                os.unlink(self.path)
            except OSError:
                pass


# --- judging ----------------------------------------------------------------

def refused(rel, state, cwd, config, actor=None):
    """The gate's reason for refusing this change under `state`, or None.

    `actor` is who ran the command that just finished, when that is known."""
    resolved = gate.to_rel(os.path.join(cwd, *rel.split("/")), cwd)
    if resolved is None:
        return None
    rel_, ck = resolved
    decision, reason, _event, _detail = gate.evaluate(ck, rel_, "Bash", state, cwd, config, actor)
    if decision != gate.DENY:
        return None
    return reason or "it is out of scope"


def excused(rel, command, config):
    """A change the plugin's own scripts make, named by the command that ran."""
    if not command:
        return False
    qa_report = config["docs"] + "/04-qa-report.md"
    return gate.casekey(rel) == qa_report and bool(TRACE_WRITE_RE.search(command))


def mutation_in_flight(cwd, rel, old):
    """Is this change exactly QA's live mutation spot-check?

    mutate.py sabotages one line in one command, the tests run in later
    commands, and `mutate.py restore` puts the file back - so the mutant is
    on disk across checkpoints. It is excused only when its record names this
    file, the backup it took is byte-for-byte the content this check had
    accepted, and the file differs from that backup in exactly the recorded
    line, which holds exactly the recorded mutant. Anything else written to
    the file is judged as usual."""
    if old is None:
        return False
    try:
        with open(os.path.join(cwd, ".crunchflow", "mutation.json"), encoding="utf-8") as f:
            record = json.load(f)
        if not record.get("applied"):
            return False
        named = (record.get("file") or "").replace("\\", "/")
        if os.path.isabs(named):
            resolved = gate.to_rel(named, cwd)
            named = resolved[0] if resolved else ""
        if gate.casekey(named.lstrip("./")) != gate.casekey(rel):
            return False
        backup = os.path.join(cwd, *(record.get("backup") or "").split("/"))
        if sha256(backup) != old[2]:
            return False
        with open(backup, encoding="utf-8") as f:
            before = f.read().splitlines()
        with open(os.path.join(cwd, *rel.split("/")), encoding="utf-8") as f:
            after = f.read().splitlines()
        index = int(record.get("line")) - 1
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    if len(before) != len(after) or not 0 <= index < len(before):
        return False
    return (after[index] == record.get("mutated")
            and before[index] == record.get("original")
            and all(a == b for i, (a, b) in enumerate(zip(before, after)) if i != index))


def restore(cwd, rel, entry, stamp):
    """Put a refused change back. Returns what was done, for the record."""
    full = os.path.join(cwd, *rel.split("/"))
    if entry is None:                                     # created: quarantine it
        dest = store_path(cwd, "quarantine", stamp, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(full, dest)
        return "removed (kept in %s)" % os.path.relpath(dest, cwd).replace(os.sep, "/")
    obj = store_path(cwd, "objects", entry[2])
    os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
    tmp = full + ".cf-restore"
    shutil.copyfile(obj, tmp)
    os.replace(tmp, full)
    return "restored"


def checkpoint(cwd, command=None, where="checkpoint", actor=None):
    """Judge every change since the last checkpoint. Returns [(rel, why, done)].

    `actor` (IMP-12) is given only after a shell command, whose changes these
    are; at the other checkpoints the author of a change is not known - an
    earlier Write the gate already judged, a background job - so who-may-write
    is not judged there, and everything else is."""
    state = gate.load_state(cwd)
    if not gate.governing(state):
        if os.path.isdir(store_path(cwd)):
            shutil.rmtree(store_path(cwd), ignore_errors=True)   # nothing to keep
        return []
    config = gate.load_config(cwd)
    with Lock(cwd):
        manifest = load_manifest(cwd)
        stats = scan(cwd, config)
        if manifest is None:
            if os.path.isdir(store_path(cwd, "objects")):
                # The record existed - something removed or damaged it. What
                # changed since the last checkpoint can no longer be judged.
                gate.append_audit(cwd, "BLOCKED",
                                  "integrity: the fingerprint record is missing or "
                                  "damaged - changes since the last checkpoint could "
                                  "not be checked; a new baseline was taken",
                                  "hook(integrity:%s)" % where)
            baseline(cwd, config, state, stats)
            return []
        before_state = manifest.get("state") or state
        files = dict(manifest["files"])
        stamp = time.strftime("%Y%m%dT%H%M%S")
        violations = []
        for rel in sorted(set(files) | set(stats)):
            old, now = files.get(rel), stats.get(rel)
            if old is not None and now is not None and [old[0], old[1]] == list(now):
                continue                                   # untouched
            digest = None
            if now is not None:
                try:
                    digest = sha256(os.path.join(cwd, *rel.split("/")))
                except OSError:
                    continue
                if old is not None and digest == old[2]:
                    files[rel] = [now[0], now[1], digest]  # touched, same bytes
                    continue
            if now is not None and mutation_in_flight(cwd, rel, old):
                continue        # keep the accepted bytes: `mutate.py restore` returns to them
            why = refused(rel, before_state, cwd, config, actor)
            if why and refused(rel, state, cwd, config, actor) \
                    and not excused(rel, command, config):
                change = "deleted" if now is None else "created" if old is None else "modified"
                try:
                    done = restore(cwd, rel, old, stamp)
                except OSError as exc:
                    done = "could NOT be undone (%s)" % exc
                if done == "restored":
                    st = os.stat(os.path.join(cwd, *rel.split("/")))
                    files[rel] = [st.st_size, st.st_mtime_ns, old[2]]
                elif done.startswith("removed"):
                    files.pop(rel, None)
                elif now is not None:
                    files[rel] = [now[0], now[1], keep(cwd, rel) or digest]
                violations.append((rel, why, done))
                gate.append_audit(cwd, "BLOCKED",
                                  "integrity: %s %s outside the rules - %s"
                                  % (rel, change, done), "hook(integrity:%s)" % where)
                continue
            if now is None:
                files.pop(rel, None)
            else:
                files[rel] = [now[0], now[1], keep(cwd, rel) or digest]
        save_manifest(cwd, files, state)
        return violations


def message(violations):
    lines = ["CrunchFlow integrity check: this command changed files the rules do "
             "not allow it to change, so the change was undone:"]
    for rel, why, done in violations:
        lines.append("- %s: %s - %s" % (rel, done, why))
    lines.append("Whatever wrote them did it from inside a program, where the gate "
                 "could not see it beforehand. Do not try another route: the same "
                 "check runs after every command.")
    return "\n".join(lines)


_CWD = None


def main():
    global _CWD
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    cwd = _CWD = payload.get("cwd") or os.getcwd()
    event = payload.get("hook_event_name") or ""
    command = (payload.get("tool_input") or {}).get("command")
    after_command = event.startswith("PostToolUse")
    violations = checkpoint(cwd, command if after_command else None,
                            event or "checkpoint",
                            gate.actor_of(payload) if after_command else None)
    if not violations:
        return
    text = message(violations)
    if event == "PreToolUse":
        gate.decide(gate.DENY, text)                 # the agent sees it, then retries
    elif event == "PostToolUse":
        print(json.dumps({"decision": "block", "reason": text}))
    elif event == "PostToolUseFailure":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
                                                 "additionalContext": text}}))
    else:                                            # SubagentStop: record only
        sys.stderr.write(text + "\n")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - never block a tool call on our bug
        try:
            data_cwd = _CWD or os.getcwd()
            if gate.governing(gate.load_state(data_cwd)):
                gate.append_audit(data_cwd, "GATE_ERROR",
                                  "integrity check failed: %s: %s"
                                  % (type(exc).__name__, exc), "hook(integrity)")
        except Exception:  # noqa: BLE001
            pass
