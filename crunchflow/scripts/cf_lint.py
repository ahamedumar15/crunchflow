#!/usr/bin/env python3
"""cf_lint.py - the spec linter, measured instead of self-reported.

The SPEC SCORE is the number a human sees at the approval gate. It used to be
produced by the Judge grading its own output against a ten-point checklist
written in prose: the agent that wrote the spec also decided whether the spec
was any good. Six of those ten checks are mechanically decidable, so this
script decides them, and the Judge is left to judge only what needs judgement.

Measured here (6 of the 10 SPEC SCORE points):
  1   FR coverage   every FR in the brief has >=1 AC in the spec, AND every AC
                    in the spec belongs to an FR that actually exists
  3   Edge cases    every FR has >=1 AC that exercises an edge case
  6   Boot command  labelled and backticked - the string `approve` records
  7   Test command  likewise; these two are what QA is authorised to execute
  9   Non-goals     the brief's scope fence is restated in the spec
  10  Spec budget   short enough that a human actually reads it at the gate

Judged by the Judge (4 points, not mechanically decidable):
  2  every AC is measurable        4  every interface entry lists error cases
  5  data model fields are typed   8  the stack holds no exotic dependency

Traceability (FR -> AC -> task) is reported separately rather than scored: the
task list does not exist when the Judge writes the spec, so it is a gate the
Planner's output passes later, not a property of the spec alone.

This script only ever reads. It changes no state and writes no file, so it can
be run at any stage, by any actor, without touching what the gate governs.

Usage:
  python cf_lint.py                 # human-readable report
  python cf_lint.py --json          # machine-readable, same numbers
Exit: 0 every measured check passed, 1 something failed, 2 no spec to read.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

FR_RE = re.compile(r"\bFR-(\d+)\b")
AC_RE = re.compile(r"\bAC-(\d+)\.(\d+)\b")
# An ID is DEFINED when a label follows it - "FR-1:", "**FR-1**:", "FR-1 - ".
# A bare mention ("as required by FR-1") defines nothing, which is what stops a
# spec's prose from inventing requirements the brief never stated.
LABEL_RE = re.compile(r"\**\s*[:—–-]")
NON_GOALS_RE = re.compile(r"non[-\s]?goals?\b", re.IGNORECASE)
COVERS_RE = re.compile(r"^\s*[-*]?\s*\**covers\**\s*:", re.IGNORECASE)
CRITERIA_RE = re.compile(r"^\s*[-*]?\s*\**test\s+criteria\**\s*:", re.IGNORECASE)

# Vocabulary that marks an acceptance criterion as exercising an edge rather
# than the happy path. Deliberately broad: a false PASS here costs less than a
# false FAIL that sends a correct spec back round the loop for no reason.
EDGE_WORDS = (
    "empty", "negative", "missing", "invalid", "malformed", "zero", "null",
    "blank", "wrong type", "non-numeric", "non numeric", "duplicate",
    "too long", "too large", "too many", "out of range", "unknown", "absent",
    "reject", "refus", "error", "fail", "not found", "bad request",
    "400", "401", "403", "404", "409", "413", "422", "500",
    "unauthor", "forbidden", "boundary", "edge case", "no such",
)

EDGE_RE = re.compile("|".join(re.escape(word) for word in EDGE_WORDS), re.IGNORECASE)
# "a non-empty id" and "not empty" are happy-path assertions that happen to
# contain an edge word. Without this, AC-1.1 "returns 201 and a non-empty id"
# would excuse FR-1 from ever having a real edge case - the check would pass
# most loudly on exactly the specs it exists to catch.
NEGATED_RE = re.compile(r"(?:\bnon|\bnot)[\s\-]*$", re.IGNORECASE)

JUDGED_CHECKS = (
    (2, "Every AC is measurable"),
    (4, "Every interface entry lists its error cases"),
    (5, "Data model fields carry concrete types"),
    (8, "Stack has no exotic dependency"),
)
MEASURED_POINTS = 6
JUDGED_POINTS = len(JUDGED_CHECKS)


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def fr_ids(text):
    """Every FR the document DEFINES, falling back to mentions if it labels none.

    The fallback matters for a brief that lists requirements in a table or a
    numbered list without a colon: under-reading the brief would silently pass
    a spec that covers nothing at all.
    """
    defined, mentioned = set(), set()
    for line in (text or "").splitlines():
        for match in FR_RE.finditer(line):
            number = int(match.group(1))
            mentioned.add(number)
            if LABEL_RE.match(line[match.end():]):
                defined.add(number)
    return defined or mentioned


def ac_entries(text):
    """{(fr, n): the text that follows the ID} for every AC in the document."""
    found = {}
    for line in (text or "").splitlines():
        for match in AC_RE.finditer(line):
            key = (int(match.group(1)), int(match.group(2)))
            rest = line[match.end():].strip(" :-—–*\t")
            if key not in found or (rest and not found[key]):
                found[key] = rest
    return found


def parse_tasks(text):
    """[{id, covers:{fr}, criteria:{(fr,n)}}] from a Planner task document."""
    tasks, current = [], None
    for line in (text or "").splitlines():
        heading = common.TASK_HEADING_RE.match(line.strip())
        if heading:
            current = {"id": "T" + heading.group(1), "covers": set(), "criteria": set()}
            tasks.append(current)
            continue
        if current is None:
            continue
        if COVERS_RE.match(line):
            current["covers"].update(int(n) for n in FR_RE.findall(line))
        elif CRITERIA_RE.match(line):
            current["criteria"].update((int(a), int(b)) for a, b in AC_RE.findall(line))
    return tasks


def is_edge(text):
    """Does this criterion exercise an edge rather than the happy path?"""
    lowered = (text or "").lower()
    for match in EDGE_RE.finditer(lowered):
        if not NEGATED_RE.search(lowered[:match.start()]):
            return True
    return False


def check(number, name, passed, detail):
    return {"check": number, "name": name, "pass": bool(passed), "detail": detail}


def traceability(requirements, acs, tasks_text, tasks_rel):
    """FR -> AC -> task, end to end. 'n/a' until the Planner has run."""
    if tasks_text is None:
        return {"status": "n/a",
                "detail": "%s does not exist yet - traceability is checked once "
                          "the Planner has run" % tasks_rel}
    tasks = parse_tasks(tasks_text)
    if not tasks:
        return {"status": "fail",
                "detail": "%s declares no '## Tn:' task blocks" % tasks_rel}

    owners = {}
    for task in tasks:
        for fr in task["covers"]:
            owners.setdefault(fr, []).append(task["id"])

    problems = []
    missing = sorted(requirements - set(owners))
    if missing:
        problems.append("no task covers %s" % ", ".join("FR-%d" % n for n in missing))
    doubled = sorted(fr for fr, ids in owners.items() if len(ids) > 1)
    if doubled:
        problems.append("covered by more than one task: %s"
                        % ", ".join("FR-%d (%s)" % (n, ", ".join(owners[n]))
                                    for n in doubled))
    unknown = sorted(set(owners) - requirements)
    if unknown:
        problems.append("tasks cover undeclared %s"
                        % ", ".join("FR-%d" % n for n in unknown))
    for task in sorted(tasks, key=lambda t: t["id"]):
        dangling = sorted(ac for ac in task["criteria"] if ac not in acs)
        if dangling:
            problems.append("%s names ACs the spec does not define: %s"
                            % (task["id"],
                               ", ".join("AC-%d.%d" % ac for ac in dangling)))
    if problems:
        return {"status": "fail", "detail": "; ".join(problems)}
    return {"status": "pass",
            "detail": "%d FRs -> %d ACs -> %d tasks; every requirement resolves"
                      % (len(requirements), len(acs), len(tasks))}


def lint(cwd=None):
    """The whole report as a dict. Prints nothing, so callers can embed it."""
    base = cwd or os.getcwd()
    config = common.load_config(base)
    docs = common.doc_paths(config)
    spec_rel, brief_rel, tasks_rel = docs["spec"], docs["brief"], docs["tasks"]

    spec_text = read_text(os.path.join(base, *spec_rel.split("/")))
    if spec_text is None:
        return {"spec": spec_rel, "readable": False, "checks": [],
                "measured_score": 0, "measured_max": MEASURED_POINTS,
                "judged_points": JUDGED_POINTS, "judged": [],
                "traceability": {"status": "n/a", "detail": "no spec to trace"}}

    brief_text = read_text(os.path.join(base, *brief_rel.split("/")))
    tasks_text = read_text(os.path.join(base, *tasks_rel.split("/")))

    acs = ac_entries(spec_text)
    covered = set(fr for fr, _ in acs)

    # The brief is the source of requirements. Without one the grading gets
    # weaker, so the report says which source it fell back to rather than
    # presenting a vacuous pass as if it were a verified one. In the pipeline
    # proper the brief always exists - set-stage refuses `architects` without
    # it - so anything below "brief" here means the linter was run standalone.
    requirements, source = fr_ids(brief_text), "brief"
    if not requirements:
        requirements, source = fr_ids(spec_text), "spec (no brief found)"
    if not requirements:
        requirements = set(covered)
        source = "inferred from AC numbering (no FR declared anywhere)"
    checks = []

    # Check 1 - coverage in BOTH directions. An uncovered FR silently drops a
    # requirement; an orphan AC quietly adds one no human ever asked for.
    uncovered = sorted(requirements - covered)
    orphans = sorted(covered - requirements)
    detail = "%d/%d FRs covered by >=1 AC; %d ACs total; requirements from %s" % (
        len(requirements & covered), len(requirements), len(acs), source)
    if uncovered:
        detail += "; uncovered: %s" % ", ".join("FR-%d" % n for n in uncovered)
    if orphans:
        detail += "; orphan ACs for undeclared %s" % ", ".join(
            "FR-%d" % n for n in orphans)
    checks.append(check(1, "FR/AC coverage", not uncovered and not orphans, detail))

    # Check 3 - an edge case per requirement, not merely somewhere in the spec.
    without_edge = sorted(
        fr for fr in requirements
        if not any(is_edge(text) for (owner, _), text in acs.items() if owner == fr))
    checks.append(check(
        3, "Edge-case AC per FR", not without_edge,
        "%d/%d FRs have >=1 edge-case AC%s" % (
            len(requirements) - len(without_edge), len(requirements),
            "; missing: " + ", ".join("FR-%d" % n for n in without_edge)
            if without_edge else "")))

    # Checks 6 and 7 - the only two strings approval will ever authorise, read
    # by the same extractor `approve` uses, so the linter cannot disagree with
    # the gate about what the spec asks to have executed.
    commands = common.extract_run_commands(base, rel=spec_rel)
    for number, key, label in ((6, "boot", "Boot command"), (7, "test", "Test command")):
        value = commands.get(key)
        checks.append(check(number, label, bool(value),
                            value if value
                            else "no `- %s: <cmd>` line found" % label.split()[0]))

    # Check 9 - the scope fence has to survive the merge into the spec.
    has_non_goals = bool(NON_GOALS_RE.search(spec_text))
    checks.append(check(9, "Non-goals restated", has_non_goals,
                        "found" if has_non_goals else "spec names no non-goals"))

    # Check 10 - the budget, shared with cf_state so there is exactly one number.
    overruns = common.check_budget("spec", base, config)
    lines = common.count_lines(os.path.join(base, *spec_rel.split("/")))
    checks.append(check(10, "Spec within budget", not overruns,
                        overruns[0] if overruns
                        else "%s lines (budget %d)"
                        % (lines, common.ARTIFACT_BUDGETS["spec"]["lines"])))

    return {
        "spec": spec_rel,
        "readable": True,
        "requirements_source": source,
        "checks": checks,
        "measured_score": sum(1 for c in checks if c["pass"]),
        "measured_max": MEASURED_POINTS,
        "judged_points": JUDGED_POINTS,
        "judged": [{"check": n, "name": name} for n, name in JUDGED_CHECKS],
        "traceability": traceability(requirements, acs, tasks_text, tasks_rel),
    }


def render(report):
    if not report["readable"]:
        print("cf_lint: %s does not exist - nothing to lint." % report["spec"])
        return
    print("SPEC LINT - %s" % report["spec"])
    print("")
    print("MEASURED (%d of the 10 SPEC SCORE points)" % report["measured_max"])
    for entry in report["checks"]:
        print("  [%s] %-2d %-22s %s"
              % ("PASS" if entry["pass"] else "FAIL", entry["check"],
                 entry["name"], entry["detail"]))
    print("")
    print("MEASURED SCORE: %d/%d" % (report["measured_score"], report["measured_max"]))
    print("JUDGED BY THE JUDGE (%d points - not mechanically decidable):"
          % report["judged_points"])
    for entry in report["judged"]:
        print("  %-2d %s" % (entry["check"], entry["name"]))
    trace = report["traceability"]
    print("")
    print("TRACEABILITY: %s - %s" % (trace["status"].upper(), trace["detail"]))
    print("")
    print("SPEC SCORE: %d measured + up to %d judged (report the sum as <n>/10)"
          % (report["measured_score"], report["judged_points"]))


def main():
    parser = argparse.ArgumentParser(
        prog="cf_lint.py", description="Measure the spec against the SPEC SCORE checks.")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable report on stdout")
    parser.add_argument("--cwd", help="project root (default: current directory)")
    args = parser.parse_args()

    report = lint(args.cwd)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        render(report)

    if not report["readable"]:
        return 2
    if report["measured_score"] < report["measured_max"]:
        return 1
    return 1 if report["traceability"]["status"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
