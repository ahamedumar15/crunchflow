#!/usr/bin/env python3
"""cf_verify.py - measured verification: run the approved tests, keep the evidence (IMP-3).

QA's verdict is QA's report. This is the measurement beside it: the plugin
runs the test command a human approved, itself, and keeps what happened.

  python cf_verify.py run [--timeout SECONDS]   # run the approved test command
  python cf_verify.py status                    # the latest evidence, and whether
                                                # it still describes the code

Each run stores the full output under .crunchflow/evidence/, records the exit
code, the test counts it can parse, the log's sha256 and a fingerprint of
every file under the code and test roots, and appends a TEST_RUN entry with
the log's hash to the audit trail. `set-stage release` requires the latest
run to have passed on the code as it is now (cf_state.py), and the receipt
carries the evidence and re-hashes the logs when it is checked.

The command is the approved one, from state, never re-read from the spec. A
leading `python`, `python3` or `py [-3]` is run with this interpreter, so the
measurement does not fail on a launcher the machine does not have; the record
keeps both the approved and the executed form.

`mutate.py check` uses the same runner with a mutation applied and records
CAUGHT or SURVIVED instead.

IMP-11: `run` then runs every approved audit command (`- Audit: <cmd>` in the
spec - a dependency audit, a secret scan) the same way, recording each as
AUDIT_RUN with its log. Release needs every one of them to have passed on the
code as it is now.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402
import cf_state  # noqa: E402

EVIDENCE_DIR = "evidence"
DEFAULT_TIMEOUT = 900
KEEP = 20
LAUNCHER_RE = re.compile(r"^\s*(?:python3?|py(?:\s+-3(?:\.\d+)?)?)(?=\s)")
MUTATION_RECORD = os.path.join(".crunchflow", "mutation.json")


class CannotVerify(Exception):
    pass


# --- running ----------------------------------------------------------------

def executable_command(approved):
    """The approved command with its Python launcher made this interpreter."""
    match = LAUNCHER_RE.match(approved)
    if not match:
        return approved
    exe = sys.executable.replace("\\", "/")
    return shlex.quote(exe) + approved[match.end():]


def find_bash():
    import cf_bench                  # the one finder: Git Bash, never WSL's launcher
    return cf_bench.find_bash()


def counts(output):
    """{"tests": n, "failed": n} from unittest or pytest output, else {}."""
    text = output or ""
    ran = re.findall(r"^Ran (\d+) tests? in ", text, re.M)
    if ran:
        failed = 0
        tail = re.findall(r"^FAILED \(([^)]*)\)", text, re.M)
        if tail:
            failed = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)", tail[-1]))
        return {"tests": int(ran[-1]), "failed": failed}
    summary = re.findall(r"=+ (.*?) in [\d.]+s", text)
    if summary:
        found = dict((k, int(n)) for n, k in re.findall(r"(\d+) (\w+)", summary[-1]))
        failed = found.get("failed", 0) + found.get("error", 0) + found.get("errors", 0)
        return {"tests": found.get("passed", 0) + failed, "failed": failed}
    return {}


def execute(command, timeout):
    """(exit code or None on timeout, combined output, seconds)."""
    bash = find_bash()
    started = time.time()
    try:
        if bash:
            r = subprocess.run([bash, "-c", command], cwd=os.getcwd(),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=timeout)
        else:
            r = subprocess.run(command, shell=True, cwd=os.getcwd(),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=timeout)
        code, raw = r.returncode, r.stdout
    except subprocess.TimeoutExpired as exc:
        code, raw = None, (exc.stdout or b"") + (
            b"\n[cf_verify: timed out after %d seconds]\n" % timeout)
    return code, raw.decode("utf-8", errors="replace"), round(time.time() - started, 1)


def live_mutation():
    try:
        with open(MUTATION_RECORD, encoding="utf-8") as f:
            record = json.load(f)
        return record if record.get("applied") else None
    except (OSError, ValueError):
        return None


def mutation_overrides(record):
    """While a line is flipped, fingerprint the code as it was before."""
    if not record:
        return {}
    try:
        with open(record["backup"], "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
    except (OSError, KeyError):
        return {}
    rel = os.path.relpath(record["file"]).replace(os.sep, "/")
    return {rel: sha}


def measure(kind, timeout=DEFAULT_TIMEOUT, extra=None, key="test"):
    """Run an approved command and record it. Returns the evidence dict.

    kind "suite": the plain measured run - refused while a mutation is live.
    kind "mutation": mutate.py check, with the mutation applied.
    kind "audit": the approved command `key` (audit-1, ...) - IMP-11.
    """
    state = cf_state.load()
    if not state or not state.get("pipeline_active"):
        raise CannotVerify("no active pipeline")
    if not state.get("spec_approved"):
        raise CannotVerify("the spec is not approved - no test command is authorised")
    approved = (state.get("approved_commands") or {}).get(key)
    if not approved:
        raise CannotVerify("the approved spec names no %s command, so there is "
                           "nothing to measure. Report that rather than inventing one."
                           % key)
    mutation = live_mutation()
    if kind in ("suite", "audit") and mutation:
        raise CannotVerify("a mutation is live (%s line %s) - restore it first "
                           "(mutate.py restore); a measured run of mutated code would "
                           "say nothing about the code" % (mutation.get("file"),
                                                          mutation.get("line")))
    if kind == "mutation" and not mutation:
        raise CannotVerify("no mutation is live - run mutate.py sabotage first")

    config = common.load_config()
    fingerprint = common.code_fingerprint(config, overrides=mutation_overrides(mutation))
    command = executable_command(approved)
    code, output, seconds = execute(command, timeout)

    stamp = time.strftime("%Y%m%dT%H%M%S")
    folder = os.path.join(cf_state.state_dir(), EVIDENCE_DIR)
    os.makedirs(folder, exist_ok=True)
    prefix = key if kind == "audit" else kind
    name = "%s-%s.log" % (prefix, stamp)
    n = 1
    while os.path.exists(os.path.join(folder, name)):
        n += 1
        name = "%s-%s-%d.log" % (prefix, stamp, n)
    header = ("# cf_verify %s\n# approved: %s\n# executed: %s\n# exit: %s\n# seconds: %s\n\n"
              % (kind, approved, command, code, seconds))
    data = (header + output).encode("utf-8")
    with open(os.path.join(folder, name), "wb") as f:
        f.write(data)

    evidence = {
        "kind": kind,
        "command_key": key,
        "log": ".crunchflow/%s/%s" % (EVIDENCE_DIR, name),
        "log_sha256": hashlib.sha256(data).hexdigest(),
        "approved_command": approved,
        "executed_command": command,
        "exit_code": code,
        "timed_out": code is None,
        "counts": counts(output),
        "code_fingerprint": fingerprint,
        "seconds": seconds,
        "at": common.now(),
    }
    evidence.update(extra or {})
    return evidence


def record(evidence, event, outcome):
    """Write the evidence into state and the trail, under cf_state's lock."""
    lock = cf_state.lock_path()
    held = cf_state.acquire_lock(lock)
    try:
        state = cf_state.load()
        bucket = {"suite": "test_runs", "audit": "audit_runs"}.get(
            evidence["kind"], "mutation_checks")
        store = state.setdefault("evidence", {})
        store[bucket] = (store.get(bucket) or [])[-(KEEP - 1):] + [evidence]
        shown = evidence.get("counts") or {}
        cf_state.audit(state, "harness", event,
                       "%s%s - exit %s%s, log %s sha256=%s, code %s"
                       % ("%s: " % evidence["command_key"]
                          if evidence["kind"] == "audit" else "",
                          outcome, evidence["exit_code"],
                          (", %d test(s), %d failed" % (shown["tests"], shown["failed"]))
                          if shown else "", evidence["log"], evidence["log_sha256"],
                          evidence["code_fingerprint"][:12]))
        cf_state.save(state)
    finally:
        if held:
            cf_state.release_lock(lock)


# --- judging the evidence (shared with cf_state.py and the receipt) ----------

def log_intact(evidence, cwd=None):
    """True if the stored log still hashes to what was recorded."""
    path = os.path.join(cwd or os.getcwd(), *evidence.get("log", "").split("/"))
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest() == evidence.get("log_sha256")
    except OSError:
        return False


def release_problem(state, cwd=None):
    """Why the measured evidence does not support a release, or None."""
    runs = (state.get("evidence") or {}).get("test_runs") or []
    if not runs:
        return ("no measured test run - run 'cf_verify.py run' after QA passes. QA's "
                "verdict is a report; release needs the approved tests run by the "
                "plugin itself")
    latest = runs[-1]
    current = common.code_fingerprint(cwd=cwd)
    if not log_intact(latest, cwd):
        return "the latest measured run's log (%s) no longer matches its recorded " \
               "sha256 - the evidence was edited or removed" % latest["log"]
    if latest.get("exit_code") != 0:
        return "the latest measured run failed (exit %s, log %s)" % (
            "timeout" if latest.get("timed_out") else latest.get("exit_code"),
            latest["log"])
    if latest.get("code_fingerprint") != current:
        return ("the code or tests changed after the latest measured run (%s) - "
                "run 'cf_verify.py run' again" % latest["at"])
    problem = audit_problem(state, current, cwd)
    if problem:
        return problem
    for check in reversed((state.get("evidence") or {}).get("mutation_checks") or []):
        if check.get("code_fingerprint") == current:
            if check.get("outcome") == "SURVIVED":
                return ("the mutation spot-check on this code SURVIVED (%s line %s: "
                        "%s) - the suite does not notice that bug, so it cannot "
                        "pass" % (check.get("file"), check.get("line"),
                                  check.get("mutation")))
            break
    return None


def latest_audits(state):
    """{audit key: its latest evidence} for the approved audit commands."""
    latest = {}
    for evidence in (state.get("evidence") or {}).get("audit_runs") or []:
        latest[evidence.get("command_key")] = evidence
    keys = common.audit_keys(state.get("approved_commands"))
    return dict((key, latest.get(key)) for key in keys)


def audit_problem(state, current, cwd=None):
    """Why an approved audit does not support a release (IMP-11), or None."""
    for key, evidence in latest_audits(state).items():
        command = state["approved_commands"][key]
        if not evidence:
            return ("the approved %s command (%s) has not been run - 'cf_verify.py "
                    "run' runs it after the tests" % (key, command))
        if not log_intact(evidence, cwd):
            return "the %s log (%s) no longer matches its recorded sha256" % (
                key, evidence["log"])
        if evidence.get("exit_code") != 0:
            return "the approved %s command failed (exit %s, log %s)" % (
                key, "timeout" if evidence.get("timed_out") else evidence.get("exit_code"),
                evidence["log"])
        if evidence.get("code_fingerprint") != current:
            return ("the code or tests changed after %s last ran (%s) - run "
                    "'cf_verify.py run' again" % (key, evidence["at"]))
    return None


# --- commands ---------------------------------------------------------------

def cmd_run(args):
    try:
        evidence = measure("suite", args.timeout)
    except CannotVerify as exc:
        sys.exit("cf_verify: %s." % exc)
    passed = evidence["exit_code"] == 0
    record(evidence, "TEST_RUN", "PASS" if passed else "FAIL")
    shown = evidence["counts"]
    print("MEASURED: %s - exit %s%s" % (
        "PASS" if passed else "FAIL",
        "timeout" if evidence["timed_out"] else evidence["exit_code"],
        (", %d test(s), %d failed" % (shown["tests"], shown["failed"])) if shown else ""))
    print("  command : %s" % evidence["executed_command"])
    print("  log     : %s (sha256 %s...)" % (evidence["log"], evidence["log_sha256"][:12]))
    failed = not passed
    for key in common.audit_keys((cf_state.load() or {}).get("approved_commands")):
        try:
            audit = measure("audit", args.timeout, key=key)
        except CannotVerify as exc:
            sys.exit("cf_verify: %s." % exc)
        ok = audit["exit_code"] == 0
        record(audit, "AUDIT_RUN", "PASS" if ok else "FAIL")
        print("AUDIT %s: %s - exit %s, %s" % (
            key, "PASS" if ok else "FAIL",
            "timeout" if audit["timed_out"] else audit["exit_code"],
            audit["executed_command"]))
        print("  log     : %s (sha256 %s...)" % (audit["log"], audit["log_sha256"][:12]))
        failed = failed or not ok
    if failed:
        sys.exit(1)


def cmd_status(_args):
    state = cf_state.load() or {}
    runs = (state.get("evidence") or {}).get("test_runs") or []
    if not runs:
        print("no measured run yet")
        return
    problem = release_problem(state)
    latest = runs[-1]
    print("latest measured run: exit %s at %s, log %s"
          % (latest.get("exit_code"), latest.get("at"), latest.get("log")))
    for key, audit in latest_audits(state).items():
        print("%s: %s" % (key, "not run yet" if not audit else "exit %s at %s, log %s"
                          % (audit.get("exit_code"), audit.get("at"), audit.get("log"))))
    print("supports a release: %s" % ("yes" if problem is None else "no - " + problem))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run", help="run the approved test command, then each approved "
                                   "audit command, and keep the evidence")
    s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                   help="seconds before the run counts as failed (default %d)"
                        % DEFAULT_TIMEOUT)
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("status", help="the latest evidence and whether it still holds")
    s.set_defaults(fn=cmd_status)
    args = parser.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
