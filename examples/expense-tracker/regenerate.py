#!/usr/bin/env python3
"""Rebuild this worked example's state.json, audit.jsonl and dashboard.html.

Run from this directory:  python regenerate.py

**What is real here and what is not.** The four `docs/*.md` files and the three
`docs/design-*.md` candidates are hand-written stand-ins for what the agents
produce - no model was run to make them. Everything else is genuine output of
the shipped governance layer: this script drives the real `cf_state.py`, feeds
real hook payloads to the real `gate.py`, and renders with the real
`dashboard.py`. So every ALLOW, DENY, scope grant and stage timestamp in the
audit trail was actually decided by the code in ../../crunchflow, including the
QA-tries-to-edit-src denials, which is the point of showing it.

`sample-transcript.jsonl` is a synthetic Claude Code transcript: the token
counts on the dashboard are parsed for real, from made-up input.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.abspath(os.path.join(HERE, "..", "..", "crunchflow"))
CF = os.path.join(PLUGIN, "scripts", "cf_state.py")
GATE = os.path.join(PLUGIN, "hooks", "gate.py")
DASH = os.path.join(PLUGIN, "scripts", "dashboard.py")
CENTER = os.path.join(PLUGIN, "scripts", "cf_center.py")
INDEX = os.path.join(PLUGIN, "scripts", "cf_index.py")


def cf(*args):
    # The example plays the person at the keyboard: their own terminal, so no
    # gate prompt record is involved (CLAUDECODE removed), and a named reviewer.
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    r = subprocess.run([sys.executable, CF] + list(args), cwd=HERE,
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        sys.exit("cf_state %s failed: %s" % (args, r.stderr.strip()))
    return r.stdout.strip()


def hook(payload):
    """Feed the real gate a real PreToolUse payload; return its decision."""
    payload.setdefault("cwd", HERE)
    r = subprocess.run([sys.executable, GATE], cwd=HERE, input=json.dumps(payload),
                       capture_output=True, text=True, encoding="utf-8")
    out = r.stdout.strip()
    if not out:
        return "allow"
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"]


def write(tool_path):
    return hook({"tool_name": "Write", "tool_input": {"file_path": tool_path}})


def bash(command):
    return hook({"tool_name": "Bash", "tool_input": {"command": command}})


def expect(got, want, label):
    if got != want:
        sys.exit("example: %s expected %s, got %s" % (label, want, got))
    print("  gate: %-6s  %s" % (got.upper(), label))


TASKS = [
    ("T1", "Walking skeleton - server boots, database initialises",
     "src/app.py,src/store.py,tests/test_app.py"),
    ("T2", "Record an expense",
     "src/app.py,src/store.py,tests/test_app.py"),
    ("T3", "List and filter expenses",
     "src/app.py,src/store.py,tests/test_expenses_query.py"),
    ("T4", "Totals per category",
     "src/app.py,src/store.py,tests/test_totals.py"),
]

SAMPLE_TRANSCRIPT = [
    ("claude-haiku-4-5", 18400, 2100, 12, 9200),
    ("claude-opus-5", 96500, 14800, 48, 41000),
]


def main():
    state_dir = os.path.join(HERE, ".crunchflow")
    if os.path.isdir(state_dir):
        shutil.rmtree(state_dir)
    for stale in ("dashboard.html", "storyboard.html"):
        if os.path.exists(os.path.join(HERE, stale)):
            os.remove(os.path.join(HERE, stale))

    print(cf("init", "--idea", "expense tracker API"))
    cf("set-stage", "analyst")
    cf("log", "human", "REQUIREMENTS",
       "--detail", "freelancer; must-haves: record, list+filter, totals; no auth; Python stdlib")
    cf("set-stage", "architects")
    cf("log", "architect", "DESIGNS_SAVED",
       "--detail", "docs/design-speed.md, docs/design-simplicity.md, docs/design-scalability.md")
    cf("set-stage", "judge")
    print(cf("spec-score", "9"))
    cf("set-stage", "awaiting_approval")

    print("\nbefore approval, src/ is locked:")
    expect(write("src/app.py"), "deny", "Write src/app.py with no approved spec")
    expect(bash('echo "just ship it" > src/app.py'), "deny",
           "Bash redirect into src/app.py with no approved spec")

    print("\n" + cf("approve", "--by", "Example Reviewer"))
    expect(write("docs/02-spec.md"), "deny", "Write docs/02-spec.md after approval")

    print("\nbuild loop:")
    for task_id, title, files in TASKS:
        cf("set-stage", "developer")
        cf("start-task", "--id", task_id, "--title", title, "--files", files)
        first = files.split(",")[0]
        expect(write(first), "allow", "%s writes %s" % (task_id, first))
        if task_id == "T3":
            expect(write("src/secrets.py"), "deny", "T3 writes src/secrets.py (out of scope)")
            print("  " + cf("request-file", "src/dates.py", "--reason",
                            "inclusive date-bound parsing is shared by list and totals"))
            expect(write("src/dates.py"), "allow", "T3 writes src/dates.py (granted)")
        cf("complete-task", "--unproven", "illustrative run: no code is executed",
            "--by", "Example Reviewer")

    print("\nQA - the examiner cannot touch the exam:")
    cf("set-stage", "qa")
    expect(write("tests/qa/test_ac_queries.py"), "allow", "QA writes its own tests")
    expect(write("src/store.py"), "deny", "QA edits src/store.py")
    expect(write("tests/test_app.py"), "deny", "QA edits the developer's tests")
    expect(bash("sed -i 's/>=/</' src/store.py"), "deny", "QA shells into src/store.py")
    expect(bash('python -c "open(\'src/store.py\',\'w\').write(1)"'), "deny",
           "QA writes src/store.py from inline Python")
    print("  " + cf("qa-loop"))

    print("\nheal loop 1 - back to T3, then QA again:")
    cf("set-stage", "developer")
    cf("start-task", "--id", "T3", "--title", TASKS[2][1], "--files", TASKS[2][2])
    expect(write("src/store.py"), "allow", "T3 fixes src/store.py")
    cf("complete-task", "--unproven", "illustrative run: no code is executed",
            "--by", "Example Reviewer")
    cf("set-stage", "qa")
    cf("log", "qa", "VERDICT", "--detail", "PASS - 19 passed, mutation caught, smoke test green")

    cf("set-stage", "release")
    transcript = os.path.join(HERE, "sample-transcript.jsonl")
    with open(transcript, "w", encoding="utf-8", newline="\n") as f:
        for model, tin, tout, msgs, cache in SAMPLE_TRANSCRIPT:
            for _ in range(msgs):
                f.write(json.dumps({"type": "assistant", "message": {
                    "model": model,
                    "usage": {"input_tokens": tin // msgs, "output_tokens": tout // msgs,
                              "cache_read_input_tokens": cache // msgs,
                              "cache_creation_input_tokens": 0}}}) + "\n")
    print("\n" + cf("usage", "--transcript", transcript))
    print(cf("end", "--status", "done"))
    print("\n" + cf("timings"))

    # The storyboard's Analyst, Planner and growth slots read the derived
    # context indices. Without them those slots correctly show "not measured",
    # which is honest but makes a poor worked example - so build them here,
    # from the same documents the pipeline would have built them from.
    r = subprocess.run([sys.executable, INDEX, "build"], cwd=HERE,
                       capture_output=True, text=True)
    print(r.stdout.strip() or r.stderr.strip())

    for script, out in ((DASH, "dashboard.html"), (CENTER, "storyboard.html")):
        r = subprocess.run([sys.executable, script, "--out", out], cwd=HERE,
                           capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("%s failed: %s" % (os.path.basename(script), r.stderr))
        print(r.stdout.strip())


if __name__ == "__main__":
    main()
