"""Shared helpers: run the real scripts as subprocesses, the way Claude Code does."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CF = os.path.join(ROOT, "scripts", "cf_state.py")
GATE = os.path.join(ROOT, "hooks", "gate.py")
MUTATE = os.path.join(ROOT, "scripts", "mutate.py")
DASHBOARD = os.path.join(ROOT, "scripts", "dashboard.py")
LINT = os.path.join(ROOT, "scripts", "cf_lint.py")

# A spec realistic enough to be approvable: approve() refuses one whose
# "How to run" section names no command, because QA executes those verbatim.
SPEC_BODY = "\n".join(
    ["# Spec: thing", "SPEC SCORE: 9/10"]
    + ["- AC-1.%d: something measurable" % i for i in range(1, 12)]
    + ["## How to run",
       "- Boot: `python src/app.py`",
       "- Tests: `python -m unittest discover -s tests`"]
) + "\n"
SPEC_WITHOUT_COMMANDS = "\n".join(
    ["# Spec: thing", "SPEC SCORE: 9/10"]
    + ["- AC-1.%d: something measurable" % i for i in range(1, 12)]) + "\n"


TAMPERED_SPEC = SPEC_BODY.replace("something measurable",
                                  "whatever the code happens to do")


TEST_APPROVER = "Test Person"


def human_only(args):
    """Is this cf_state.py command line one a human must authorise (IMP-1b)?"""
    args = list(args)
    sub = args[0] if args else ""
    if sub in ("approve", "reset"):
        return True
    if sub == "set-stage":
        return "--force" in args
    if sub == "config":
        return any(a.startswith("--") and a != "--help" for a in args[1:])
    if sub == "complete-task":
        return any(a.startswith("--unproven") for a in args)
    return False


def cf(cwd, *args, check=True, stdin=None, env=None, by=TEST_APPROVER):
    """cf_state.py as a subprocess, the way a person runs it in their own
    terminal: CLAUDECODE is removed, so no gate prompt record is needed, and a
    human-only command with no --by is given `by`. Tests of the prompt record
    pass env={"CLAUDECODE": "1"}; tests of the name pass by=None."""
    args = list(args)
    if by and human_only(args) and not any(a == "--by" or a.startswith("--by=")
                                           for a in args):
        args += ["--by", by]
    full_env = dict(os.environ)
    full_env.pop("CLAUDECODE", None)
    full_env.update(env or {})
    r = subprocess.run([sys.executable, CF] + args,
                       cwd=cwd, capture_output=True, text=True, env=full_env,
                       input=stdin if stdin is not None else "")
    if check and r.returncode != 0:
        raise AssertionError("cf_state %s failed:\n%s\n%s" % (args, r.stdout, r.stderr))
    return r


# IMP-12: the agent each stage's work is dispatched to, as the platform names it.
STAGE_AGENTS = {"developer": "crunchflow:crunchflow-developer",
                "qa": "crunchflow:crunchflow-qa"}
MAIN = None          # agent= for a call from the main session (no identity at all)


def identity(cwd, agent="stage"):
    """The agent_type/agent_id a hook payload carries for this call.

    agent="stage" (the default) is the agent the pipeline dispatches for the
    current stage - the developer in `developer`, QA in `qa`, the main session
    in every other stage. That is who makes the calls the older tests model.
    agent=MAIN is the main session; any other string is a subagent of that
    type; a dict is passed through as given (e.g. a type with no agent_id).
    """
    if agent == "stage":
        try:
            stage = read_state(cwd).get("stage")
        except (OSError, ValueError):
            stage = None
        agent = STAGE_AGENTS.get(stage)
    if agent is None:
        return {}
    if isinstance(agent, dict):
        return dict(agent)
    return {"agent_type": agent, "agent_id": "a" + agent.split(":")[-1][:10] + "0001"}


def gate(cwd, file_path, tool="Write", raw_stdin=None, command=None, transcript=None,
         run_from=None, agent="stage"):
    """Invoke the gate as a real hook subprocess.

    `cwd` is the project in the payload; `run_from` is where the hook PROCESS
    runs, which Claude Code does not promise is the project root. They differ
    on purpose in the regression tests: resolving a relative write target
    against the process cwd instead of the payload cwd failed the gate open.
    `agent` says who is calling - see identity().
    """
    if raw_stdin is not None:
        payload = raw_stdin
    else:
        tool_input = {"command": command} if command is not None else {"file_path": file_path}
        body = {"tool_name": "Bash" if command is not None else tool,
                "tool_input": tool_input, "cwd": cwd}
        body.update(identity(cwd, agent))
        if transcript:
            body["transcript_path"] = transcript
        payload = json.dumps(body)
    return subprocess.run([sys.executable, GATE], input=payload,
                          cwd=run_from or cwd, capture_output=True, text=True,
                          encoding="utf-8")


def bash_gate(cwd, command, run_from=None, agent="stage"):
    return gate(cwd, "", command=command, run_from=run_from, agent=agent)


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


def lint(cwd, *args):
    """cf_lint.py as a subprocess. Never `check`: a non-zero exit IS the verdict."""
    return subprocess.run([sys.executable, LINT] + list(args),
                          cwd=cwd, capture_output=True, text=True)


def lint_json(cwd):
    return json.loads(lint(cwd, "--json").stdout)


def dashboard(cwd, *args, check=True):
    r = subprocess.run([sys.executable, DASHBOARD] + list(args),
                       cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError("dashboard %s failed:\n%s\n%s" % (args, r.stdout, r.stderr))
    return r


def read_state(cwd):
    with open(os.path.join(cwd, ".crunchflow", "state.json"), encoding="utf-8") as f:
        return json.load(f)


def audit_entries(cwd):
    """The append-only trail, which is the real record."""
    path = os.path.join(cwd, ".crunchflow", "audit.jsonl")
    if not os.path.exists(path):
        return list(read_state(cwd).get("audit") or [])
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def events(cwd):
    return [e["event"] for e in audit_entries(cwd)]


def write_doc(cwd, rel, body="placeholder\n"):
    path = os.path.join(cwd, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    return path


def write_spec(cwd, body=SPEC_BODY):
    return write_doc(cwd, "docs/02-spec.md", body)


def walk_to_awaiting_approval(cwd):
    """Drive the real state machine, artifact by artifact, to the human gate."""
    cf(cwd, "set-stage", "analyst")
    write_doc(cwd, "docs/01-brief.md", "# Brief\nFR-1: a thing\n")
    cf(cwd, "set-stage", "architects")
    write_doc(cwd, "docs/design-simplicity.md", "# Design\n")
    cf(cwd, "set-stage", "judge")
    write_spec(cwd)
    cf(cwd, "set-stage", "awaiting_approval")
