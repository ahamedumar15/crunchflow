#!/usr/bin/env python3
"""cf_receipt.py — the run receipt: what was approved, what was allowed, and
the audit trail it all happened in, in one small file a reviewer can check.

A dashboard is for reading. A receipt is for checking: it is the part of a
run that a pull request, a reviewer or a CI job can hold the code to. It
records

  * the approved spec's sha256 and the commands that approval authorised,
  * the governed layout and every scope the run was held to - each task's
    allowed files, or a session's scope - with the grants that widened them,
  * what the gate did (denials, escape hatches, forced stages, gate errors),
  * QA's verdict, labelled as QA's own report - and beside it, when the
    plugin ran the approved tests itself (cf_verify.py, IMP-3), the measured
    evidence: exit codes, mutation outcomes, and each log's sha256,
  * each task's TDD record: proven (the red, green and revert-check logs with
    their sha256, and the test files frozen at red), unproven with the
    reason a human gave, or none,
  * the audit trail's hash-chain head and entry count at the moment of issue.

**Binding, both ways.** The receipt commits to the trail: the trail must go on
containing the first `entries` lines, the last of which hashes to `head`, so a
trail cut back below the receipt or rewritten underneath it no longer matches.
And the trail commits to the receipt: issuing it appends RECEIPT_ISSUED with
the receipt's sha256, so an edited receipt no longer matches its own entry.

**The honest boundary.** None of this is a signature. Whoever can write
`.crunchflow/` can regenerate a trail and a receipt that agree with each other
- the gate's rule 0 stops an *agent* doing that, not a person. What the pair
buys is that partial tampering is inconsistent, and that a receipt held
somewhere else (committed with the PR, say) pins the trail's history up to its
issue. Signing is the step after this one.

This module only builds and checks. Writing `.crunchflow/receipt.json` is
cf_state.py's job, because cf_state.py is the only writer of `.crunchflow/`.
"""
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402

SCHEMA = "crunchflow.receipt/1"
RECEIPT_BASENAME = "receipt.json"
ISSUED_EVENT = "RECEIPT_ISSUED"
ISSUED_RE = re.compile(r"\bsha256=([0-9a-f]{64})\b")
VERDICT_RE = re.compile(r"^\s*(?:VERDICT:\s*)?(PASS|FAIL)\b", re.IGNORECASE)

# Gate events a reviewer should see counted, never summarised away.
COUNTED_EVENTS = ("BLOCKED", "ESCAPE_HATCH", "STAGE_FORCED", "GATE_ERROR",
                  "REQUEST_FILE", "REQUEST_FILE_DENIED")


def receipt_path(cwd=None):
    return os.path.join(common.state_dir(cwd), RECEIPT_BASENAME)


def canonical(receipt):
    """The bytes a receipt's sha256 is taken over.

    Canonical JSON rather than the file's bytes, so a receipt that went
    through a line-ending conversion or a re-indent still checks: what is
    bound is what it says, not how it was laid out.
    """
    return json.dumps(receipt, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def receipt_sha(receipt):
    return hashlib.sha256(canonical(receipt)).hexdigest()


def render(receipt):
    """The file's bytes: readable, stable, LF on every platform."""
    return (json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False)
            + "\n").encode("utf-8")


def nonblank_lines(path):
    """The trail's lines as verify_chain counts them."""
    with open(path, "rb") as f:
        return [ln for ln in f.read().split(b"\n") if ln.strip()]


# --- building ---------------------------------------------------------------

def _layout(state):
    config = state.get("config") or {}
    return {key: config.get(key) for key in
            ("code_roots", "test_roots", "qa_test_root", "docs_root")}


def _qa_verdict(state, entries, cwd):
    """QA's verdict and where it came from. Reported, never measured."""
    for entry in reversed(entries):
        if entry.get("event") == "VERDICT":
            match = VERDICT_RE.match(entry.get("detail") or "")
            if match:
                return {"verdict": match.group(1).upper(),
                        "detail": entry.get("detail"),
                        "source": "audit trail: last VERDICT entry (QA's report)"}
    rel = common.doc_paths(state.get("config") or {})["qa_report"]
    try:
        with open(os.path.join(cwd or os.getcwd(), *rel.split("/")), "r",
                  encoding="utf-8", errors="replace") as f:
            for line in f:
                match = VERDICT_RE.match(line) if line.lstrip().upper().startswith(
                    "VERDICT") else None
                if match:
                    return {"verdict": match.group(1).upper(), "detail": line.strip(),
                            "source": "%s (QA's report)" % rel}
    except OSError:
        pass
    return {"verdict": None, "detail": None, "source": "not recorded"}


def _evidence(state, cwd):
    """The measured runs (IMP-3), each with its log's sha256 - checked later."""
    store = state.get("evidence") or {}
    runs = list(store.get("test_runs") or [])
    checks = list(store.get("mutation_checks") or [])
    audits = list(store.get("audit_runs") or [])
    if not runs and not checks and not audits:
        return None
    current = common.code_fingerprint(state.get("config") or None, cwd)
    keep = ("log", "log_sha256", "exit_code", "timed_out", "counts", "code_fingerprint",
            "executed_command", "at")
    latest = dict((k, runs[-1].get(k)) for k in keep) if runs else None
    mutation = None
    for check in reversed(checks):
        if check.get("code_fingerprint") == current:
            mutation = dict((k, check.get(k)) for k in keep + (
                "outcome", "file", "line", "mutation"))
            break
    out = {
        "latest_test_run": latest,
        "measured_on_current_code": bool(latest and latest["code_fingerprint"] == current),
        "mutation_check": mutation,
        "logs": [{"log": e.get("log"), "sha256": e.get("log_sha256")}
                 for e in runs + checks + audits],
    }
    if audits:                                   # IMP-11; absent when none was approved
        last = {}
        for evidence in audits:
            last[evidence.get("command_key")] = evidence
        out["audits"] = dict(
            (key, dict((k, e.get(k)) for k in keep + ("command_key",)))
            for key, e in sorted(last.items()))
    return out


TDD_KEEP = ("log", "log_sha256", "exit_code", "timed_out", "counts", "failing", "at")


def _tdd(task):
    """A task's TDD record for the receipt: proven, unproven or none.

    Only the latest cycle counts: a heal loop starts a new one, and the proof
    that matters is the one the task was completed on.
    """
    tdd = task.get("tdd") or {}
    proof = tdd.get("proven")
    if proof:
        red = tdd.get("red") or {}
        return {
            "status": "proven",
            "frozen_tests": dict(red.get("frozen_tests") or {}),
            "red": dict((k, red.get(k)) for k in TDD_KEEP),
            "green": dict((k, (proof.get("green") or {}).get(k)) for k in TDD_KEEP),
            "revert": dict((k, (proof.get("revert") or {}).get(k)) for k in TDD_KEEP),
            "code_fingerprint": proof.get("code_fingerprint"),
            "proven_at": proof.get("at"),
        }
    if tdd.get("unproven"):
        return {"status": "unproven", "reason": tdd["unproven"]}
    return {"status": "none"}


def tdd_logs(receipt):
    """[(task id, phase, log, sha256)] for every TDD log a receipt names."""
    out = []
    for task in receipt.get("tasks") or []:
        tdd = task.get("tdd") or {}
        for phase in ("red", "green", "revert"):
            entry = tdd.get(phase) or {}
            if entry.get("log"):
                out.append((task.get("id"), phase, entry["log"], entry.get("log_sha256")))
    return out


def build(state, cwd=None, issued_at=None):
    """The receipt for the run in `state`, as it stands on disk right now."""
    trail = common.audit_path(cwd)
    chain = common.verify_chain(trail)
    entries = common.read_audit(cwd)
    counts = {name: 0 for name in COUNTED_EVENTS}
    for entry in entries:
        if entry.get("event") in counts:
            counts[entry["event"]] += 1

    session = state.get("governed") or {}
    receipt = {
        "schema": SCHEMA,
        "issued_at": issued_at or common.now(),
        "kind": "session" if session else "pipeline",
        "run": {
            "intent": state.get("idea"),
            "mode": state.get("mode"),
            "started": state.get("started"),
            "finished": state.get("finished"),
            "status": state.get("stage") if not session else (
                "closed" if not session.get("active") else "open"),
        },
        "layout": _layout(state),
        "gate": counts,
        "trail": {
            "path": ".crunchflow/" + common.AUDIT_BASENAME,
            "entries": chain["entries"],
            "chained": chain["chained"],
            "legacy": chain["legacy"],
            "head": chain["head"],
            "intact_at_issue": chain["exists"] and not chain["breaks"],
            "breaks_at_issue": len(chain["breaks"]),
        },
    }
    if session:
        scope = list(session.get("scope") or [])
        receipt["scope"] = {
            "unrestricted": not scope,
            "paths": scope,
            "grants_used": session.get("file_requests", 0),
        }
    else:
        spec_rel = common.doc_paths(state.get("config") or {})["spec"]
        receipt["spec"] = {
            "path": spec_rel,
            "approved": bool(state.get("spec_approved")),
            "sha256": state.get("spec_sha256"),
            "approved_at": state.get("spec_approved_at"),
            "approved_by": state.get("spec_approved_by"),
            "matches_at_issue": (bool(state.get("spec_sha256"))
                                 and common.spec_sha256(cwd, rel=spec_rel)
                                 == state.get("spec_sha256")),
        }
        receipt["approved_commands"] = dict(state.get("approved_commands") or {})
        receipt["tasks"] = [
            {"id": t.get("id"), "title": t.get("title"), "status": t.get("status"),
             "allowed_files": list(t.get("allowed_files") or []),
             "grants_used": t.get("file_requests", 0),
             "tdd": _tdd(t)}
            for t in state.get("tasks") or []
        ]
        receipt["qa"] = dict(_qa_verdict(state, entries, cwd),
                             heal_loops=state.get("qa_loops", 0))
        evidence = _evidence(state, cwd)
        if evidence:
            receipt["evidence"] = evidence
            run = evidence["latest_test_run"]
            receipt["qa"]["measured"] = bool(
                run and evidence["measured_on_current_code"] and run["exit_code"] == 0)
    return receipt


# --- checking ---------------------------------------------------------------

def spec_matches(rel, approved, cwd=None):
    """True, "line-endings", False - or None if the spec is missing.

    Approval hashes the working-tree bytes, and a spec approved on Windows
    with autocrlf is CRLF there and LF in the repository and on a Linux CI
    runner. The same text in either line ending is the same spec; anything
    else is not. (The gate itself stays byte-exact: it only ever compares a
    working tree against the hash taken from that same working tree.)
    """
    try:
        with open(os.path.join(cwd or os.getcwd(), *rel.split("/")), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() == approved:
        return True
    lf = raw.replace(b"\r\n", b"\n")
    for variant in (lf, lf.replace(b"\n", b"\r\n")):
        if hashlib.sha256(variant).hexdigest() == approved:
            return "line-endings"
    return False


def tdd_notes(receipt):
    """One line on how many tasks were proven, and each one that was not."""
    tasks = receipt.get("tasks") or []
    if not tasks:
        return []
    records = [(t.get("id"), t.get("tdd")) for t in tasks]
    if all(record is None for _id, record in records):
        return ["TDD: this receipt predates proven TDD - no task carries a record"]
    proven = [i for i, r in records if (r or {}).get("status") == "proven"]
    notes = ["TDD: %d of %d task(s) proven - red against stubs, green, and red again "
             "with the code reverted" % (len(proven), len(tasks))]
    for task_id, record in records:
        if (record or {}).get("status") == "unproven":
            notes.append("TDD: %s completed UNPROVEN by a human's decision - reason: %s"
                         % (task_id, record.get("reason")))
    return notes


def verify(receipt_file, trail_file, cwd=None):
    """Check a receipt against its trail and the spec on disk. Reads only.

    Returns (problems, notes): problems fail the check, notes are what a
    reviewer should still know when it passes.
    """
    problems, notes = [], []
    try:
        with open(receipt_file, "r", encoding="utf-8") as f:
            receipt = json.load(f)
    except OSError:
        return ["no receipt at %s" % receipt_file], notes
    except ValueError:
        return ["%s is not valid JSON" % receipt_file], notes
    if not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA:
        return ["%s is not a %s receipt" % (receipt_file, SCHEMA)], notes

    # 1. The trail's own chain.
    chain = common.verify_chain(trail_file)
    if not chain["exists"]:
        return problems + ["no audit trail at %s" % trail_file], notes
    for no, why in chain["breaks"]:
        problems.append("trail line %d: %s" % (no, why))

    # 2. The receipt's commitment to the trail: the receipted prefix is still there.
    rec_trail = receipt.get("trail") or {}
    want, head = rec_trail.get("entries"), rec_trail.get("head")
    lines = nonblank_lines(trail_file)
    if not isinstance(want, int) or want < 1 or not head:
        problems.append("receipt records no trail head to check against")
    elif len(lines) < want:
        problems.append("trail has %d entries but the receipt was issued at %d - "
                        "entries were removed from the end" % (len(lines), want))
    elif common.line_hash(lines[want - 1]) != head:
        problems.append("trail entry %d does not hash to the receipt's head - the "
                        "history the receipt was issued on has been rewritten" % want)

    # 3. The trail's commitment to the receipt.
    sha = receipt_sha(receipt)
    issued = []
    for raw in lines[want if isinstance(want, int) and want > 0 else 0:]:
        try:
            entry = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("event") == ISSUED_EVENT:
            match = ISSUED_RE.search(entry.get("detail") or "")
            if match:
                issued.append(match.group(1))
    if sha not in issued:
        problems.append("no %s entry after the receipted head carries this receipt's "
                        "sha256 (%s...) - the receipt was edited, or never issued"
                        % (ISSUED_EVENT, sha[:12]))
    elif issued[-1] != sha:
        notes.append("a later receipt was issued after this one")

    # 4. The approved spec is still the approved bytes.
    spec = receipt.get("spec")
    if spec and spec.get("approved"):
        match = spec_matches(spec.get("path") or "docs/02-spec.md", spec.get("sha256"), cwd)
        if match is None:
            problems.append("%s is missing - it was approved at sha256 %s"
                            % (spec.get("path"), spec.get("sha256")))
        elif not match:
            problems.append("%s no longer matches the approved sha256" % spec.get("path"))
        elif match == "line-endings":
            notes.append("%s matches the approved spec once line endings are "
                         "normalised (a CRLF/LF checkout difference)" % spec.get("path"))
    elif spec is not None:
        notes.append("this run never had an approved spec")

    # Things that pass but a reviewer must not miss.
    if not rec_trail.get("intact_at_issue", True):
        notes.append("the trail was already broken when this receipt was issued")
    if rec_trail.get("legacy"):
        notes.append("%d trail entries predate chaining and are not covered"
                     % rec_trail["legacy"])
    # 5. Every evidence log is still the bytes that were measured (IMP-3).
    evidence = receipt.get("evidence") or {}
    base = cwd or os.path.dirname(os.path.dirname(os.path.abspath(receipt_file)))
    for item in evidence.get("logs") or []:
        path = os.path.join(base, *(item.get("log") or "").split("/"))
        try:
            with open(path, "rb") as f:
                actual = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            problems.append("evidence log %s is missing" % item.get("log"))
            continue
        if actual != item.get("sha256"):
            problems.append("evidence log %s no longer matches its recorded sha256 - "
                            "it was edited after the run" % item.get("log"))

    # 6. Every TDD log is still the bytes that were measured.
    for task_id, phase, log, sha in tdd_logs(receipt):
        path = os.path.join(base, *log.split("/"))
        try:
            with open(path, "rb") as f:
                actual = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            problems.append("TDD %s log for %s (%s) is missing" % (phase, task_id, log))
            continue
        if actual != sha:
            problems.append("TDD %s log for %s (%s) no longer matches its recorded "
                            "sha256 - it was edited after the run" % (phase, task_id, log))
    if receipt.get("kind") == "pipeline":
        notes += tdd_notes(receipt)

    qa = receipt.get("qa") or {}
    if receipt.get("kind") == "pipeline":
        run = evidence.get("latest_test_run")
        if qa.get("measured"):
            shown = run.get("counts") or {}
            notes.append("QA verdict: %s (source: %s) - MEASURED: the approved tests "
                         "were run by the plugin and passed (exit 0%s), log %s"
                         % (qa.get("verdict") or "none", qa.get("source"),
                            ", %d test(s)" % shown["tests"] if shown else "", run["log"]))
        else:
            notes.append("QA verdict: %s (source: %s - reported, not measured%s)"
                         % (qa.get("verdict") or "none", qa.get("source"),
                            "; the latest measured run did not pass on this code"
                            if run else ""))
        check = evidence.get("mutation_check")
        if check:
            notes.append("mutation spot-check: %s (%s line %s: %s), measured"
                         % (check.get("outcome"), check.get("file"), check.get("line"),
                            check.get("mutation")))
    for key, audit in sorted(((receipt.get("evidence") or {}).get("audits") or {}).items()):
        notes.append("%s: %s (exit %s), measured - log %s" % (
            key, "PASS" if audit.get("exit_code") == 0 else "FAIL",
            audit.get("exit_code"), audit.get("log")))
    scope = receipt.get("scope") or {}
    if scope.get("unrestricted"):
        notes.append("session scope was unrestricted - nothing was held to a scope")
    return problems, notes
