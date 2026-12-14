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

Proven TDD - "failing test first" measured, not asked for:

  python cf_verify.py red      # tests + stubs written: the suite must fail, for
                               # the right reason. Freezes the task's test files
                               # (sha256) and snapshots its code (the stubs).
  python cf_verify.py prove    # implementation written: the frozen tests are
                               # unchanged, the suite passes, and with the task's
                               # code put back to the red snapshot it fails again.
  python cf_verify.py restore  # put the code back after an interrupted prove

A red that fails because the harness is broken (a syntax or import error, a
name or module that does not exist yet, a refused connection, a fixture that
did not load) is not red: it would go green the moment the file existed,
whatever the test asserts. So the developer writes stubs first, and the revert
check swaps the code back to exactly those stubs - the tests have to fail on
an assertion against them, not on a missing module. `cf_state.py
complete-task` refuses a task without a proof on the code as it is now; the
gate refuses any edit to a frozen test file for the rest of the task.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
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
TDD_DIR = os.path.join(".crunchflow", "tdd")
REVERT_RECORD = os.path.join(TDD_DIR, "revert.json")
REVERT_BACKUP = os.path.join(TDD_DIR, "revert-backup")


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


def measure(kind, timeout=DEFAULT_TIMEOUT, extra=None, key="test", reverting=False):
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
    if os.path.exists(REVERT_RECORD) and not reverting:
        raise CannotVerify("a TDD revert check was interrupted and the task's code "
                           "is still reverted to its stubs - run 'cf_verify.py "
                           "restore' first")
    mutation = live_mutation()
    if kind in ("suite", "audit", "tdd") and mutation:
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
    if kind == "tdd":
        prefix = "tdd-%s-%s" % (safe_name((extra or {}).get("task", "task")),
                                (extra or {}).get("phase", "run"))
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

# --- proven TDD: red, freeze, revert ------------------------------------------

# A red test must fail because the behaviour is missing. These failures mean
# the harness is broken instead - and a test failing for them turns green the
# moment the file exists, whatever it asserts. The patterns are adapted from
# Proofline's WRONG_REASON (scripts/test_results.py, https://proofline.click),
# MIT licence, Copyright (c) 2026 The Proofline authors. The stub-first rule,
# the freeze and the revert check are CrunchFlow's own.
WRONG_REASON = [
    ("the code or a test does not parse or compile",
     re.compile(r"\bSyntaxError\b|\bIndentationError\b|\bTabError\b"
                r"|\berror CS\d{4}\b|\berror TS\d{4}\b")),
    ("an import fails - write a stub for the module first",
     re.compile(r"\bModuleNotFoundError\b|\bImportError\b|cannot import name"
                r"|Cannot find module|Failed to import test module"
                r"|Could not load file or assembly")),
    ("a name the test uses does not exist yet - write a stub for it first",
     re.compile(r"\bNameError: name |AttributeError: module '[^']+' has no attribute")),
    ("the app or a service it needs is not running",
     re.compile(r"ECONNREFUSED|ERR_CONNECTION_REFUSED|Connection refused|actively refused",
                re.I)),
    ("a fixture or setup step failed",
     re.compile(r"ERROR collecting|errors? during collection|fixture '[\w-]+' not found"
                r"|error at setup|failed on setup", re.I)),
]
UNITTEST_FAILED_RE = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([^)]*)\)", re.M)
PYTEST_FAILED_RE = re.compile(r"^(?:FAILED|ERROR) ([^\s(]\S*)", re.M)   # not "FAILED (failures=1)"


def safe_name(text):
    return re.sub(r"[^\w.-]", "_", str(text or "")) or "_"


def wrong_reason(output):
    """(why, the line that shows it) if the run failed for a harness reason."""
    lines = (output or "").splitlines()
    for label, rx in WRONG_REASON:
        for line in lines:
            if rx.search(line):
                return label, line.strip()[:200]
    return None


def failing_tests(output):
    """The failing tests a unittest or pytest run names, in order."""
    text = output or ""
    names = ["%s (%s)" % m.groups() for m in UNITTEST_FAILED_RE.finditer(text)]
    names += [m.group(1) for m in PYTEST_FAILED_RE.finditer(text)]
    seen = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen


def owned_by(name, stems):
    return any(re.search(r"(?<![\w])%s(?![\w])" % re.escape(stem), name) for stem in stems)


def stems_of(paths):
    return sorted(set(os.path.splitext(os.path.basename(p))[0] for p in paths))


def qa_test_files(config):
    root = config.get("qa_test_root") or ""
    found = []
    top = os.path.join(*root.split("/")) if root else ""
    if top and os.path.isdir(top):
        for here, _dirs, files in os.walk(top):
            found += [os.path.join(here, n) for n in files]
    return found


def judge_failure(evidence, task_stems, qa_stems, phase):
    """Why a run that should be red is not red for the right reason, or None.

    Returns (problem, note). On a heal loop the red comes from QA's tests, so
    failures in the QA root count as this task's. In the revert run other
    tasks' tests may fail too (they may use this task's code); in the red run
    they may not - a red suite before this task's code exists is a regression.
    """
    if evidence["timed_out"]:
        return "the run timed out, so it proves nothing", None
    if evidence["exit_code"] == 0:
        if phase == "red":
            return ("nothing is red: the suite passes before the task's code is "
                    "written. A test that passes against a stub tests nothing - "
                    "make it assert the behaviour the criterion describes"), None
        return ("REVERT SURVIVED: the suite passes with the task's code put back to "
                "its stubs, so the tests do not depend on what the task built"), None
    output = read_log(evidence)
    reason = wrong_reason(output)
    if reason:
        return ("it fails for the wrong reason - %s. A red test must fail on an "
                "assertion against the stubs, not because the harness is broken. "
                "First sign: %s" % reason), None
    names = failing_tests(output)
    if not names:
        return None, ("could not tell which tests failed from the output; accepted on "
                      "the exit code")
    stems = list(task_stems) + list(qa_stems)
    mine = [n for n in names if owned_by(n, stems)]
    if not mine:
        return ("the suite is red, but not from this task's tests (failing: %s). "
                "Name the task's test files in its scope and make them fail"
                % ", ".join(names[:5])), None
    others = [n for n in names if n not in mine]
    if others and phase == "red":
        return ("tests outside this task fail too: %s. Those were green when their "
                "task was proven - fix that before recording red"
                % ", ".join(others[:5])), None
    return None, None


def read_log(evidence):
    try:
        with open(os.path.join(*evidence["log"].split("/")), encoding="utf-8",
                  errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def file_sha(rel):
    try:
        with open(os.path.join(*rel.split("/")), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def tdd_task():
    """(state, current task) for a red or a prove, or CannotVerify."""
    state = cf_state.load()
    if not state or not state.get("pipeline_active"):
        raise CannotVerify("no active pipeline")
    if state.get("stage") != "developer":
        raise CannotVerify("TDD is recorded during the developer stage (now: %s)"
                           % state.get("stage"))
    task = state.get("current_task")
    if not task:
        raise CannotVerify("no current task - the orchestrator starts one with "
                           "'cf_state.py start-task'")
    return state, task


def task_files(task, config):
    """(test files on disk, code files) in the task's scope, project-relative."""
    tests, code = [], []
    for rel in task.get("allowed_files") or []:
        kind = common.classify_path(rel, config)
        if kind == "test" and os.path.isfile(os.path.join(*rel.split("/"))):
            tests.append(rel)
        elif kind == "code":
            code.append(rel)
    return sorted(set(tests)), sorted(set(code))


def summary(evidence, note=None):
    kept = dict((key, evidence.get(key)) for key in (
        "log", "log_sha256", "exit_code", "timed_out", "counts", "code_fingerprint",
        "at"))
    kept["failing"] = failing_tests(read_log(evidence))[:10]
    if note:
        kept["note"] = note
    return kept


def save_tdd(task_id, field, value, event, detail):
    """Write task.tdd[field] on the current task and its list entry, and audit."""
    lock = cf_state.lock_path()
    held = cf_state.acquire_lock(lock)
    try:
        state = cf_state.load()
        current = state.get("current_task") or {}
        targets = [current] + [t for t in state.get("tasks") or []
                               if t.get("id") == task_id]
        for target in targets:
            tdd = target.setdefault("tdd", {})
            if value is None:
                tdd.pop(field, None)
            else:
                tdd[field] = value
        cf_state.audit(state, "harness", event, detail)
        cf_state.save(state)
    finally:
        if held:
            cf_state.release_lock(lock)


def refuse(task_id, event, problem, evidence=None):
    lock = cf_state.lock_path()
    held = cf_state.acquire_lock(lock)
    try:
        state = cf_state.load()
        cf_state.audit(state, "harness", event, "%s: %s%s" % (
            task_id, problem, (" (log %s)" % evidence["log"]) if evidence else ""))
        cf_state.save(state)
    finally:
        if held:
            cf_state.release_lock(lock)
    sys.exit("cf_verify: %s - %s.%s" % (task_id, problem, (
        "\n  log: %s" % evidence["log"]) if evidence else ""))


def cmd_red(args):
    try:
        _state, task = tdd_task()
        if (task.get("tdd") or {}).get("red"):
            raise CannotVerify(
                "red is already recorded for %s and its tests are frozen. A test that "
                "is wrong is reported in CONCERNS, not edited; a human restarts the "
                "task with 'cf_state.py start-task'" % task["id"])
        config = common.load_config()
        tests, code = task_files(task, config)
        evidence = measure("tdd", args.timeout, extra={"task": task["id"], "phase": "red"})
    except CannotVerify as exc:
        sys.exit("cf_verify: %s." % exc)
    problem, note = judge_failure(evidence, stems_of(tests),
                                  stems_of(qa_test_files(config)), "red")
    if problem:
        refuse(task["id"], "TDD_RED_REFUSED", problem, evidence)

    folder = os.path.join(TDD_DIR, safe_name(task["id"]), "red")
    shutil.rmtree(folder, ignore_errors=True)
    snapshot = {}
    for rel in code:
        source = os.path.join(*rel.split("/"))
        if os.path.isfile(source):
            target = os.path.join(folder, *rel.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(source, target)
            snapshot[rel] = file_sha(rel)
        else:
            snapshot[rel] = None
    frozen = dict((rel, file_sha(rel)) for rel in tests)
    red = summary(evidence, note)
    red.update({"frozen_tests": frozen, "snapshot": snapshot,
                "snapshot_dir": folder.replace(os.sep, "/")})
    save_tdd(task["id"], "red", red, "TDD_RED",
             "%s: red for the right reason - exit %s, log %s sha256=%s; froze %d test "
             "file(s), snapshotted %d code file(s)"
             % (task["id"], evidence["exit_code"], evidence["log"],
                evidence["log_sha256"], len(frozen), len(snapshot)))
    print("RED: %s fails for the right reason - exit %s" % (task["id"], evidence["exit_code"]))
    for name in red["failing"]:
        print("  failing : %s" % name)
    if note:
        print("  note    : %s" % note)
    print("  frozen  : %s" % (", ".join(sorted(frozen)) or "(no test file of this task "
                                                           "on disk)"))
    print("  stubs   : %s" % (", ".join(sorted(snapshot)) or "(no code file in scope)"))
    print("  log     : %s" % evidence["log"])
    print("Now implement until green - the frozen tests can no longer be edited - "
          "then run 'cf_verify.py prove'.")


def put_back(snapshot, source_dir):
    """Make each path in `snapshot` what it was: its copy in source_dir, or absent."""
    for rel, sha in snapshot.items():
        target = os.path.join(*rel.split("/"))
        if sha is None:
            if os.path.isfile(target):
                os.remove(target)
            continue
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        shutil.copyfile(os.path.join(source_dir, *rel.split("/")), target)


def restore_revert():
    """Undo a revert check. True if there was one to undo."""
    try:
        with open(REVERT_RECORD, encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError):
        return False
    put_back(record["files"], REVERT_BACKUP)
    os.remove(REVERT_RECORD)
    shutil.rmtree(REVERT_BACKUP, ignore_errors=True)
    return True


def cmd_restore(_args):
    if restore_revert():
        print("restored the task's code from the interrupted revert check.")
    else:
        print("no revert check is pending - nothing to restore.")


def cmd_prove(args):
    try:
        _state, task = tdd_task()
        red = (task.get("tdd") or {}).get("red")
        if not red:
            raise CannotVerify(
                "no red is recorded for %s. Write the tests and stubs, run "
                "'cf_verify.py red', then implement" % task["id"])
        changed = sorted(rel for rel, sha in (red.get("frozen_tests") or {}).items()
                         if file_sha(rel) != sha)
        config = common.load_config()
    except CannotVerify as exc:
        sys.exit("cf_verify: %s." % exc)
    if changed:
        refuse(task["id"], "TDD_PROOF_REFUSED",
               "test file(s) frozen at red have changed: %s. The tests that were red "
               "are the tests that must go green" % ", ".join(changed))
    tests, _code = task_files(task, config)
    try:
        green = measure("tdd", args.timeout, extra={"task": task["id"], "phase": "green"})
    except CannotVerify as exc:
        sys.exit("cf_verify: %s." % exc)
    if green["exit_code"] != 0:
        refuse(task["id"], "TDD_PROOF_REFUSED",
               "the suite is not green (exit %s)" % (
                   "timeout" if green["timed_out"] else green["exit_code"]), green)

    # The revert check: the task's code back to the stubs red ran against.
    snapshot = red.get("snapshot") or {}
    current = dict((rel, file_sha(rel)) for rel in snapshot)
    shutil.rmtree(REVERT_BACKUP, ignore_errors=True)
    for rel, sha in current.items():
        if sha is not None:
            target = os.path.join(REVERT_BACKUP, *rel.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copyfile(os.path.join(*rel.split("/")), target)
    # Written before anything moves, so an interrupted check is undone by
    # 'restore' - and every other measurement refuses until it is.
    with open(REVERT_RECORD, "w", encoding="utf-8") as f:
        json.dump({"task": task["id"], "files": current, "at": common.now()}, f)
    try:
        put_back(snapshot, os.path.join(*red["snapshot_dir"].split("/")))
        reverted = measure("tdd", args.timeout, reverting=True,
                           extra={"task": task["id"], "phase": "revert"})
    except CannotVerify as exc:
        restore_revert()
        sys.exit("cf_verify: %s." % exc)
    finally:
        restore_revert()
    if common.code_fingerprint(config) != green["code_fingerprint"]:
        sys.exit("cf_verify: the code did not come back byte-identical after the revert "
                 "check - inspect the task's files before going on.")

    problem, note = judge_failure(reverted, stems_of(tests),
                                  stems_of(qa_test_files(config)), "revert")
    if problem:
        refuse(task["id"], "TDD_PROOF_REFUSED", problem, reverted)
    proof = {"green": summary(green), "revert": summary(reverted, note),
             "code_fingerprint": green["code_fingerprint"], "at": common.now()}
    save_tdd(task["id"], "proven", proof, "TDD_PROVEN",
             "%s: frozen tests unchanged; green exit 0 (log %s sha256=%s); reverted to "
             "the red stubs the suite fails again, exit %s (log %s sha256=%s); code %s"
             % (task["id"], green["log"], green["log_sha256"], reverted["exit_code"],
                reverted["log"], reverted["log_sha256"], green["code_fingerprint"][:12]))
    print("PROVEN: %s" % task["id"])
    print("  frozen tests unchanged : %s" % (
        ", ".join(sorted(red.get("frozen_tests") or {})) or "(none)"))
    print("  green                  : exit 0, log %s" % green["log"])
    print("  reverted to the stubs  : exit %s, log %s" % (reverted["exit_code"],
                                                          reverted["log"]))
    for name in proof["revert"]["failing"]:
        print("    failing : %s" % name)
    if note:
        print("  note                   : %s" % note)
    print("The task can be completed: 'cf_state.py complete-task'.")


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
    for name, fn, text in (
            ("red", cmd_red, "tests and stubs written: prove the suite fails for the "
                             "right reason, freeze the task's tests, snapshot its stubs"),
            ("prove", cmd_prove, "implementation written: frozen tests unchanged, suite "
                                 "green, and red again with the code put back to the "
                                 "stubs")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
        s.set_defaults(fn=fn)
    s = sub.add_parser("restore", help="undo an interrupted revert check")
    s.set_defaults(fn=cmd_restore)
    args = parser.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
