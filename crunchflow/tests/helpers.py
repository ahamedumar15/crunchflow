"""Shared helpers: run the real scripts as subprocesses, the way Claude Code does."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CF = os.path.join(ROOT, "scripts", "cf_state.py")
GATE = os.path.join(ROOT, "hooks", "gate.py")
MUTATE = os.path.join(ROOT, "scripts", "mutate.py")


def cf(cwd, *args, check=True):
    r = subprocess.run([sys.executable, CF] + list(args),
                       cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError("cf_state %s failed:\n%s\n%s" % (args, r.stdout, r.stderr))
    return r


def gate(cwd, file_path, tool="Write", raw_stdin=None):
    payload = raw_stdin if raw_stdin is not None else json.dumps(
        {"tool_name": tool, "tool_input": {"file_path": file_path}, "cwd": cwd}
    )
    return subprocess.run([sys.executable, GATE], input=payload,
                          cwd=cwd, capture_output=True, text=True, encoding="utf-8")


def decision(result):
    """'allow' (empty stdout = defer to normal flow) or the JSON decision."""
    out = result.stdout.strip()
    if not out:
        return "allow"
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"]


def mutate(cwd, *args, check=True):
    r = subprocess.run([sys.executable, MUTATE] + list(args),
                       cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError("mutate %s failed:\n%s\n%s" % (args, r.stdout, r.stderr))
    return r


def read_state(cwd):
    with open(os.path.join(cwd, ".crunchflow", "state.json"), encoding="utf-8") as f:
        return json.load(f)


def events(cwd):
    return [e["event"] for e in read_state(cwd).get("audit", [])]
