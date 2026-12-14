#!/usr/bin/env python3
"""cf_ci.py — hold a pull request to the run that produced it.

The gate governs writes while Claude is working. This runs later, somewhere
else - in CI, on the pull request - and asks the question a reviewer cares
about: does this diff stay inside what was approved?

    python cf_ci.py check --base <ref> [--head HEAD] [--project-dir .]
    python cf_ci.py check --changed-files <file|->      # paths, one per line

It fails (exit 1) when

  * the receipt does not check out against the committed trail and the spec
    (everything `cf_state.py verify-receipt` checks), or
  * a changed file under a governed root - code, tests or the QA test root,
    classified exactly as the gate classifies them - is outside the scopes the
    receipt records: the union of every task's allowed files plus the QA test
    root for a pipeline, the declared scope for a governed session, or
  * governed files changed and the pull request does not carry a receipt for
    them (the receipt is not in the diff), or
  * the run did not finish (`failed`, or a session still open), or QA's own
    report says FAIL, or
  * a completed task has no TDD record: neither a proof (red against stubs,
    green, red again with the code reverted - its logs re-hashed by the
    receipt check) nor a human's recorded decision to complete it unproven.
    An unproven task with its reason is a note, not a failure: that call was
    made at the human's permission prompt, and the PR shows it.

Exit 2 means it could not run at all (no git, a bad ref). Paths outside every
governed root - docs, README, CI config - are listed, never judged: the gate
does not govern them either, and this check claims exactly what the gate does.

This is still not a signature (see THREAT_MODEL.md, limit 1b). What CI adds is
a place the run cannot reach: the receipt is checked against a diff computed
by the CI runner, not by anything in the session that wrote the code.

Reads only. It calls `git diff`, never anything that changes a repository.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402
import cf_receipt  # noqa: E402

RECEIPT_REL = ".crunchflow/" + cf_receipt.RECEIPT_BASENAME
TRAIL_REL = ".crunchflow/" + common.AUDIT_BASENAME
FINISHED = {"pipeline": "done", "session": "closed"}


def norm(path):
    path = path.replace("\\", "/").strip()
    while path.startswith("./"):
        path = path[2:]
    return path


def under(path, root):
    root = (root or "").strip("/")
    return bool(root) and (path == root or path.startswith(root + "/"))


def classify(path, layout):
    """'code', 'test', 'qa_test' or None - the gate's longest-prefix rule."""
    if under(path, layout.get("qa_test_root")):
        return "qa_test"
    best, kind = "", None
    for root in layout.get("test_roots") or []:
        if under(path, root) and len(root) > len(best):
            best, kind = root, "test"
    for root in layout.get("code_roots") or []:
        if under(path, root) and len(root) > len(best):
            best, kind = root, "code"
    return kind


def in_scope(path, kind, receipt):
    """Would the gate have let this run write `path`?"""
    if receipt.get("kind") == "session":
        scope = receipt.get("scope") or {}
        if scope.get("unrestricted"):
            return True
        return any(under(path, entry) for entry in scope.get("paths") or [])
    if kind == "qa_test":
        return True          # QA's own root: the gate lets QA write there
    allowed = {norm(f) for t in receipt.get("tasks") or []
               for f in t.get("allowed_files") or []}
    return path in allowed


def git_changed_files(base, head, project_dir):
    """Paths changed between the merge base of base and head, relative to
    project_dir. Renames are split into a delete and an add, so moving a file
    out of scope is seen from both ends."""
    cmd = ["git", "-C", project_dir, "diff", "--name-only", "--no-renames",
           "--relative", "-z", "%s...%s" % (base, head)]
    try:
        r = subprocess.run(cmd, capture_output=True)
    except OSError as e:
        raise RuntimeError("could not run git: %s" % e)
    if r.returncode != 0:
        raise RuntimeError("git diff failed: %s"
                           % r.stderr.decode("utf-8", "replace").strip())
    return [p for p in r.stdout.decode("utf-8", "replace").split("\0") if p]


def check(changed, cwd=None):
    """The verdict for a set of changed paths. Pure apart from reading files."""
    cwd = cwd or os.getcwd()
    changed = sorted({norm(p) for p in changed if p.strip()})
    result = {"problems": [], "notes": [], "out_of_scope": [], "in_scope": [],
              "ungoverned": [], "receipt": None}
    receipt_file = os.path.join(cwd, *RECEIPT_REL.split("/"))
    trail_file = os.path.join(cwd, *TRAIL_REL.split("/"))

    try:
        with open(receipt_file, "r", encoding="utf-8") as f:
            receipt = json.load(f)
    except (OSError, ValueError):
        receipt = None

    if receipt is None or not isinstance(receipt, dict):
        layout = common.load_config(cwd)
        governed = [p for p in changed if classify(p, layout)]
        result["ungoverned"] = [p for p in changed if not classify(p, layout)]
        if governed:
            result["out_of_scope"] = governed
            result["problems"].append(
                "%d governed file(s) changed but %s is missing or unreadable - "
                "there is no approved scope to hold them to" % (len(governed), RECEIPT_REL))
        else:
            result["notes"].append("no receipt, and no governed files changed")
        return result

    result["receipt"] = {k: receipt.get(k) for k in ("kind", "issued_at")}
    problems, notes = cf_receipt.verify(receipt_file, trail_file, cwd)
    result["problems"] += problems
    result["notes"] += notes

    layout = receipt.get("layout") or {}
    for path in changed:
        kind = classify(path, layout)
        if kind is None:
            result["ungoverned"].append(path)
        elif in_scope(path, kind, receipt):
            result["in_scope"].append(path)
        else:
            result["out_of_scope"].append(path)
    if result["out_of_scope"]:
        result["problems"].append(
            "%d governed file(s) changed outside the receipt's scopes"
            % len(result["out_of_scope"]))

    governed_changed = result["in_scope"] or result["out_of_scope"]
    if governed_changed and RECEIPT_REL not in changed:
        result["problems"].append(
            "governed files changed but this pull request does not update %s - the "
            "receipt in the tree is from an earlier run, not the one that wrote "
            "this code" % RECEIPT_REL)

    kind = receipt.get("kind")
    status = (receipt.get("run") or {}).get("status")
    if kind in FINISHED and status != FINISHED[kind]:
        result["problems"].append("the run did not finish: status is '%s', not '%s'"
                                  % (status, FINISHED[kind]))
    verdict = (receipt.get("qa") or {}).get("verdict")
    if kind == "pipeline" and verdict == "FAIL":
        result["problems"].append("QA's own report says FAIL")
    if kind == "pipeline":
        unrecorded = [t.get("id") for t in receipt.get("tasks") or []
                      if t.get("status") == "done"
                      and (t.get("tdd") or {}).get("status") == "none"]
        if unrecorded:
            result["problems"].append(
                "task(s) %s completed with no TDD record - neither proven nor "
                "completed unproven by a human" % ", ".join(unrecorded))
    return result


# --- output -----------------------------------------------------------------

def report_text(result):
    out = []
    ok = not result["problems"]
    out.append("CrunchFlow receipt check: %s" % ("PASS" if ok else "FAIL"))
    for p in result["problems"]:
        out.append("  problem: %s" % p)
    for path in result["out_of_scope"]:
        out.append("  out of scope: %s" % path)
    out.append("  %d governed file(s) in scope, %d outside, %d ungoverned (not judged)"
               % (len(result["in_scope"]), len(result["out_of_scope"]),
                  len(result["ungoverned"])))
    for n in result["notes"]:
        out.append("  note: %s" % n)
    return "\n".join(out)


def report_markdown(result):
    ok = not result["problems"]
    lines = ["## CrunchFlow receipt check: %s" % ("✅ PASS" if ok else "❌ FAIL"), ""]
    if result["problems"]:
        lines += ["**Problems**", ""] + ["- %s" % p for p in result["problems"]] + [""]
    lines += ["| | files |", "|---|---|",
              "| governed, in scope | %d |" % len(result["in_scope"]),
              "| governed, **outside scope** | %d |" % len(result["out_of_scope"]),
              "| ungoverned (not judged) | %d |" % len(result["ungoverned"]), ""]
    if result["out_of_scope"]:
        lines += ["**Outside scope**", ""] + ["- `%s`" % p for p in result["out_of_scope"]] + [""]
    if result["notes"]:
        lines += ["**Notes**", ""] + ["- %s" % n for n in result["notes"]] + [""]
    lines.append("_Tamper-evident, not signed: see THREAT_MODEL.md, limit 1b._")
    return "\n".join(lines) + "\n"


def emit_github(result, path_prefix, annotate=True):
    """Annotations on the PR, and the step summary, when running in Actions.

    Annotations are workflow commands on stdout, so `--json` turns them off:
    its stdout is for a program to parse, and must stay pure JSON.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for path in (result["out_of_scope"] if annotate else []):
        print("::error file=%s::%s is outside every scope the run's receipt records"
              % (path_prefix + path, path))
    for p in (result["problems"] if annotate else []):
        if not p.endswith("outside the receipt's scopes"):
            print("::error::%s" % p.replace("\n", " "))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(report_markdown(result))
        except OSError:
            pass


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check changed files against the run receipt")
    src = c.add_mutually_exclusive_group(required=True)
    src.add_argument("--base", help="base ref/sha; changes are base...head")
    src.add_argument("--changed-files", help="file listing changed paths ('-' = stdin)")
    c.add_argument("--head", default="HEAD")
    c.add_argument("--project-dir", default=".",
                   help="where .crunchflow/ lives, if not the repository root")
    c.add_argument("--json", action="store_true")
    args = p.parse_args(argv)

    project = os.path.abspath(args.project_dir)
    try:
        if args.base:
            changed = git_changed_files(args.base, args.head, project)
        elif args.changed_files == "-":
            changed = sys.stdin.read().splitlines()
        else:
            with open(args.changed_files, "r", encoding="utf-8") as f:
                changed = f.read().splitlines()
    except (RuntimeError, OSError) as e:
        print("cf_ci: %s" % e, file=sys.stderr)
        return 2

    result = check(changed, cwd=project)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(report_text(result))
    prefix = os.path.relpath(project).replace("\\", "/")
    emit_github(result, "" if prefix == "." else prefix + "/", annotate=not args.json)
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
