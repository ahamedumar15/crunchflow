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

Non-functional requirements (IMP-7) are reported the same way: `NFR-n`, with
criteria `AC-Nn.m`. Every NFR needs a criterion, and every NFR criterion must
say how it is measured - `Measured by: benchmark | automated scan | manual`.
They are not FRs: the edge-case check does not apply to them, and a spec with
no NFRs lints exactly as it always did.

Security and privacy (IMP-11) likewise: when the brief says the product holds
accounts, credentials or personal data (log in, password, email address,
payments ...), the spec needs a `## Security & privacy` section with at least
one acceptance criterion in it. A brief that says none of that lints as before.

Layout is reported the same way, unscored but failing the run: every file the
boot and test commands run, and every source file a task allows, must sit
under a governed root. A plan that puts the code anywhere else is a plan the
gate cannot govern (W9) - `approve` refuses it outright.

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

# The FR/AC/task parsers live in cf_common, shared with cf_index: the linter
# scores the traceability spine and the index is built from it, so they must be
# reading the same thing. Two parsers would be two spines that agree right up
# until the day they matter.
fr_ids = common.fr_ids
ac_entries = common.ac_entries
parse_tasks = common.parse_tasks
is_edge = common.is_edge
read_text = common.read_text

NON_GOALS_RE = re.compile(r"non[-\s]?goals?\b", re.IGNORECASE)

JUDGED_CHECKS = (
    (2, "Every AC is measurable"),
    (4, "Every interface entry lists its error cases"),
    (5, "Data model fields carry concrete types"),
    (8, "Stack has no exotic dependency"),
)
MEASURED_POINTS = 6
JUDGED_POINTS = len(JUDGED_CHECKS)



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
                "traceability": {"status": "n/a", "detail": "no spec to trace"},
                "nfr": {"status": "n/a", "detail": "no spec to read", "findings": []},
                "security": {"status": "n/a", "detail": "no spec to read", "terms": []},
                "layout": {"status": "n/a", "detail": "no spec to read", "findings": [],
                           "notes": []}}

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
        "nfr": nfr(brief_text, spec_text),
        "security": security(brief_text, spec_text),
        "layout": layout(commands, tasks_text, config, base),
    }


def security(brief_text, spec_text):
    """IMP-11: a product that holds accounts, credentials or personal data has
    its security and privacy written down as criteria, not left to the stack."""
    source = "brief"
    terms = common.sensitive_terms(brief_text)
    if brief_text is None:
        terms, source = common.sensitive_terms(spec_text), "spec (no brief found)"
    present, criteria = common.security_section(spec_text)
    if not terms:
        return {"status": "n/a", "terms": [], "criteria": criteria,
                "detail": "the %s names no accounts, credentials or personal data"
                          % source}
    named = ", ".join(terms)
    if not present:
        return {"status": "fail", "terms": terms, "criteria": [],
                "detail": "the %s mentions %s, but the spec has no `## Security & "
                          "privacy` section" % (source, named)}
    if not criteria:
        odd = common.odd_criterion_ids(common.security_section_text(spec_text))
        return {"status": "fail", "terms": terms, "criteria": [],
                "detail": "the %s mentions %s, and the spec's Security & privacy "
                          "section has no acceptance criterion (AC-n.m or AC-Nn.m)%s"
                          % (source, named,
                             "; %s %s not criterion IDs the pipeline reads - number "
                             "them as criteria of the FR whose data they protect "
                             "(AC-n.m)" % (", ".join(odd), "is" if len(odd) == 1
                                           else "are") if odd else "")}
    return {"status": "pass", "terms": terms, "criteria": criteria,
            "detail": "the %s mentions %s; Security & privacy holds %d criteria (%s)"
                      % (source, named, len(criteria), ", ".join(criteria))}


def nfr(brief_text, spec_text):
    """IMP-7: each NFR has a criterion, and each criterion says how it is measured.

    Declared NFRs come from the brief when it declares any, else from the spec,
    the same rule as for FRs - so a spec cannot quietly add a non-functional
    requirement the brief never stated, any more than a functional one.
    """
    declared, source = set(common.nfr_entries(brief_text)), "brief"
    if not declared:
        declared, source = set(common.nfr_entries(spec_text)), "spec"
    criteria = common.nfr_ac_entries(spec_text)
    if not declared and not criteria:
        return {"status": "n/a", "findings": [],
                "detail": "the spec declares no non-functional requirement"}
    covered = set(n for n, _ in criteria)
    findings = []
    for n in sorted(declared - covered):
        findings.append("NFR-%d has no criterion (AC-N%d.1, ...)" % (n, n))
    for n in sorted(covered - declared):
        findings.append("AC-N%d.x belong to NFR-%d, which the %s does not declare"
                        % (n, n, source))
    unmeasured = ["AC-N%d.%d" % key for key, text in sorted(criteria.items())
                  if not common.measurement_method(text)]
    if unmeasured:
        findings.append("%s %s not say how %s measured (`Measured by: %s`)" % (
            ", ".join(unmeasured), "does" if len(unmeasured) == 1 else "do",
            "it is" if len(unmeasured) == 1 else "they are",
            " | ".join(common.MEASUREMENT_METHODS)))
    if findings:
        return {"status": "fail", "findings": findings,
                "detail": "; ".join(findings)}
    methods = sorted(set(common.measurement_method(t) for t in criteria.values()))
    return {"status": "pass", "findings": [],
            "detail": "%d NFRs -> %d criteria, each measured (%s); NFRs from %s"
                      % (len(declared), len(criteria), ", ".join(methods), source)}


def layout(commands, tasks_text, config, base):
    """W9: does the plan keep the build inside the governed roots?"""
    tasks = [(t["id"], t["allowed_files"]) for t in parse_tasks(tasks_text or "")]
    findings, notes = common.layout_report(commands, tasks, config, base)
    if findings:
        return {"status": "fail", "findings": findings, "notes": notes,
                "detail": "%d outside the governed roots: %s" % (
                    len(findings), "; ".join(findings))}
    detail = "nothing the plan builds is outside the governed roots (%s)" % (
        ", ".join(common.governed_roots(config)) or "none")
    if notes:
        detail += "; note: " + "; ".join(notes)
    return {"status": "pass", "findings": [], "notes": notes, "detail": detail}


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
    secured = report.get("security") or {"status": "n/a"}
    if secured["status"] != "n/a":
        print("SECURITY: %s - %s" % (secured["status"].upper(), secured["detail"]))
    nfrs = report.get("nfr") or {"status": "n/a"}
    if nfrs["status"] != "n/a":
        print("NFR: %s - %s" % (nfrs["status"].upper(), nfrs["detail"]))
    lay = report["layout"]
    print("LAYOUT: %s - %s" % (lay["status"].upper(), lay["detail"]))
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
    if report["layout"]["status"] == "fail":
        return 1
    if report["nfr"]["status"] == "fail":
        return 1
    if report["security"]["status"] == "fail":
        return 1
    return 1 if report["traceability"]["status"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
