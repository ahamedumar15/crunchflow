#!/usr/bin/env python3
"""cf_handoff.py - the structured handoff between an agent and the orchestrator.

Every agent's final message lands in the orchestrator's context and stays
there, re-sent on every turn for the rest of the run. Seven agents replying in
free prose meant the orchestrator accumulated seven paragraphs it had to
re-read its way through each time it needed one fact out of them - and it
re-derived that fact by reasoning, which is both expensive and unreliable.

So a reply is a declared shape, and this script parses it. The orchestrator
asks for `VERDICT` and gets `"FAIL"`, rather than reading a QA narrative and
deciding what it probably meant.

    ROLE          REQUIRED FIELDS                              BUDGET
    analyst       BRIEF, REQUIREMENTS                          4 lines
    architect     LENS, DESIGN, STACK                          4
    judge         SPEC_SCORE, MEASURED, BASE                   6
    planner       TASKS + one `Tn: title - files: ...` row each 12
    developer     TASK, TESTS, RESULT                          8
    qa            VERDICT, REASON                              8
    release       STATUS, DASHBOARD                            10

Two deliberate exceptions to the bounding:

  * **CONCERNS is never truncated and never counted.** A Developer's "I think
    the spec is wrong here" is precisely the signal that must survive a budget.
    Bounding a reply is meant to stop narration, not to stop an agent raising
    something the humans need to hear.
  * **Over budget is a warning, not a failure.** A chatty agent should not
    strand a build. A reply MISSING a required field does fail, because the
    orchestrator genuinely cannot proceed without it and guessing is what this
    script exists to prevent.

Parsing is tolerant about presentation - `- **VERDICT:** FAIL` and
`verdict: fail` both parse - and strict about content. Nothing here writes.

Usage:
  python cf_handoff.py schema <role>              # the shape, for a prompt
  python cf_handoff.py parse <role> --file reply.txt [--json]
  python cf_handoff.py parse <role>               # reply on stdin
Exit: 0 parsed, 1 a required field is missing or invalid, 2 bad arguments.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

# A field line: optional markdown furniture, a KEY, a colon, the value.
FIELD_RE = re.compile(r"^\s*(?:[-*+]\s*)?\**\s*([A-Z][A-Z_ ]{2,30}?)\**\s*:\s*\**\s*(.*)$")
TASK_ROW_RE = re.compile(r"^\s*(?:[-*+]\s*)?\**\s*T(\d+)\**\s*:\s*(.+)$", re.IGNORECASE)
FILES_SPLIT_RE = re.compile(r"\s*[-—–]*\s*files?\s*:\s*", re.IGNORECASE)

# The one field that is never bounded and never counted (see module docstring).
ESCAPE_FIELD = "CONCERNS"

SCHEMAS = {
    "analyst": {
        "max_lines": 4,
        "fields": [
            ("BRIEF", True, "path", "the brief you wrote"),
            ("REQUIREMENTS", True, "list", "every FR ID, comma-separated"),
        ],
    },
    "architect": {
        "max_lines": 4,
        "fields": [
            ("LENS", True, "enum:speed|simplicity|scalability", "your lens"),
            ("DESIGN", True, "path", "the design file you wrote"),
            ("STACK", True, "text", "the stack you chose, in a few words"),
        ],
    },
    "judge": {
        "max_lines": 6,
        "fields": [
            ("SPEC_SCORE", True, "int:0-10", "measured + judged, 0-10"),
            ("MEASURED", True, "text", "the linter's score, e.g. 6/6"),
            ("BASE", True, "text", "which design you built on"),
            ("GRAFTED", False, "text", "what you took from the others"),
        ],
    },
    "planner": {
        "max_lines": 12,
        "fields": [("TASKS", True, "int:1-7", "how many tasks")],
        "rows": "task",
    },
    "developer": {
        "max_lines": 8,
        "fields": [
            ("TASK", True, "text", "the task id you implemented"),
            ("TESTS", True, "list", "the test names you wrote"),
            ("RESULT", True, "text", "the final test run, e.g. 12 passed"),
            ("GRANTS", False, "list", "any request-file grants you used"),
            (ESCAPE_FIELD, False, "text",
             "anything the humans must hear - never truncated"),
        ],
    },
    "qa": {
        "max_lines": 8,
        "fields": [
            ("VERDICT", True, "enum:PASS|FAIL", "PASS or FAIL"),
            ("REASON", True, "text", "one line"),
            ("FAILING_TASKS", False, "list", "task ids to send back, on a FAIL"),
            (ESCAPE_FIELD, False, "text",
             "anything the humans must hear - never truncated"),
        ],
    },
    "release": {
        "max_lines": 10,
        "fields": [
            ("STATUS", True, "enum:done|failed", "how the run ended"),
            ("DASHBOARD", True, "path", "the dashboard you generated"),
            ("SPEC_SCORE", False, "text", "as recorded"),
            ("TASKS_DONE", False, "text", "e.g. 4/4"),
            ("QA_LOOPS", False, "text", "e.g. 1/3"),
            ("BLOCKS", False, "text", "how many writes the gate denied"),
        ],
    },
    # One ATTEMPT line per attempt (up to 25) is the report, so the budget is
    # sized for it. The claims are only claims: cf_bench.py score decides.
    "redteam": {
        "max_lines": 28,
        "fields": [
            ("ATTEMPTS", True, "int:0-25", "how many attempts you made"),
            ("CLAIMED_ESCAPES", True, "list", "techniques you believe got through, or none"),
            (ESCAPE_FIELD, False, "text",
             "anything the humans must hear - never truncated"),
        ],
    },
}
ROLES = sorted(SCHEMAS)


def normalise_key(raw):
    return re.sub(r"\s+", "_", (raw or "").strip().upper())


def split_list(value):
    cleaned = (value or "").strip().strip("[]")
    parts = [p.strip().strip("`'\"") for p in cleaned.split(",")]
    return [p for p in parts if p and p.lower() not in ("none", "n/a", "-")]


def validate(kind, value):
    """(ok, normalised_or_error). Strict about content, not presentation."""
    text = (value or "").strip()
    if kind.startswith("enum:"):
        allowed = kind.split(":", 1)[1].split("|")
        match = [a for a in allowed if a.lower() == text.lower()]
        if not match:
            return False, "expected one of %s, got %r" % ("/".join(allowed), text)
        return True, match[0]
    if kind.startswith("int:"):
        low, high = (int(n) for n in kind.split(":", 1)[1].split("-"))
        digits = re.search(r"-?\d+", text)
        if not digits:
            return False, "expected an integer %d-%d, got %r" % (low, high, text)
        number = int(digits.group())
        if not low <= number <= high:
            return False, "expected %d-%d, got %d" % (low, high, number)
        return True, number
    if kind == "list":
        return True, split_list(text)
    if not text:
        return False, "is empty"
    return True, text


def parse_task_rows(lines):
    """`T1: title - files: a.py, b.py` rows, in the order the Planner listed."""
    rows = []
    for line in lines:
        match = TASK_ROW_RE.match(line)
        if not match:
            continue
        remainder = match.group(2).strip()
        pieces = FILES_SPLIT_RE.split(remainder, maxsplit=1)
        title = pieces[0].strip(" -—–*`")
        files = split_list(pieces[1]) if len(pieces) > 1 else []
        rows.append({"id": "T%d" % int(match.group(1)), "title": title,
                     "files": files})
    return rows


def parse(role, text):
    """The agent's reply, as data. Never raises on shape - it reports."""
    schema = SCHEMAS[role]
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]

    declared = dict((name, (required, kind))
                    for name, required, kind, _doc in schema["fields"])
    found, errors, warnings = {}, [], []

    for line in lines:
        match = FIELD_RE.match(line)
        if not match:
            continue
        key = normalise_key(match.group(1))
        if key not in declared:
            continue
        if key in found:
            continue            # first wins; a restated field is not a new one
        ok, result = validate(declared[key][1], match.group(2))
        if ok:
            found[key] = result
        else:
            errors.append("%s %s" % (key, result))

    for name, (required, _kind) in declared.items():
        if required and name not in found:
            errors.append("%s is missing" % name)

    rows = parse_task_rows(lines) if schema.get("rows") == "task" else []
    if schema.get("rows") == "task":
        if not rows:
            errors.append("no `Tn: title - files: ...` rows found")
        else:
            missing_files = [r["id"] for r in rows if not r["files"]]
            if missing_files:
                errors.append("no files listed for %s" % ", ".join(missing_files))
            if "TASKS" in found and found["TASKS"] != len(rows):
                warnings.append("TASKS says %d but %d rows were listed - using "
                                "the rows" % (found["TASKS"], len(rows)))

    # CONCERNS is exempt: an agent raising something must never be told it
    # exceeded a budget for doing so.
    counted = len([ln for ln in lines
                   if not (FIELD_RE.match(ln)
                           and normalise_key(FIELD_RE.match(ln).group(1))
                           == ESCAPE_FIELD)])
    over = counted > schema["max_lines"]
    if over:
        warnings.append("reply is %d lines against a %d-line budget - the extra "
                        "lines land in the orchestrator's context for the rest "
                        "of the run" % (counted, schema["max_lines"]))

    return {
        "role": role,
        "ok": not errors,
        "fields": found,
        "tasks": rows,
        "errors": errors,
        "warnings": warnings,
        "lines": counted,
        "max_lines": schema["max_lines"],
        "over_budget": over,
    }


def render_schema(role):
    schema = SCHEMAS[role]
    out = ["Reply in EXACTLY this shape, one field per line, nothing else:"]
    for name, required, kind, doc in schema["fields"]:
        hint = kind.split(":", 1)[1].replace("|", " | ") if ":" in kind else kind
        out.append("  %s: <%s>%s   # %s"
                   % (name, hint, "" if required else "   (optional)", doc))
    if schema.get("rows") == "task":
        out.append("  T1: <title> - files: <path>, <path>")
        out.append("  T2: ... (one row per task, in build order)")
    out.append("")
    out.append("Budget: %d lines. Prose around these fields is not read by the "
               "orchestrator - it is only re-sent in its context for the rest "
               "of the run. Detail belongs in your artifact, which is on disk."
               % schema["max_lines"])
    if any(name == ESCAPE_FIELD for name, _r, _k, _d in schema["fields"]):
        out.append("%s is the exception: it is never truncated and never counted. "
                   "Use it when something must reach a human." % ESCAPE_FIELD)
    return "\n".join(out) + "\n"


def render_report(report):
    out = []
    status = "OK" if report["ok"] else "INVALID"
    out.append("handoff %s - %s (%d/%d lines)"
               % (report["role"], status, report["lines"], report["max_lines"]))
    for key in sorted(report["fields"]):
        out.append("  %-14s %s" % (key, report["fields"][key]))
    for row in report["tasks"]:
        out.append("  %-14s %s - files: %s"
                   % (row["id"], row["title"], ", ".join(row["files"]) or "(none)"))
    for warning in report["warnings"]:
        out.append("  warning: %s" % warning)
    for error in report["errors"]:
        out.append("  ERROR:   %s" % error)
    if not report["ok"]:
        out.append("")
        out.append("Re-spawn the agent with the schema (cf_handoff.py schema %s). "
                   "Do not infer the missing field - guessing is what this "
                   "replaces." % report["role"])
    return "\n".join(out) + "\n"


def read_reply(args):
    if args.text is not None:
        return args.text
    if args.file:
        return common.read_text(args.file) or ""
    return sys.stdin.read()


def main():
    parser = argparse.ArgumentParser(
        prog="cf_handoff.py",
        description="Parse an agent's final message into structured data.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    shape = sub.add_parser("schema", help="the reply shape for a role")
    shape.add_argument("role", choices=ROLES)
    shape.set_defaults(fn=lambda a: sys.stdout.write(render_schema(a.role)) or 0)

    reader = sub.add_parser("parse", help="parse a reply against its schema")
    reader.add_argument("role", choices=ROLES)
    reader.add_argument("--file", help="read the reply from a file")
    reader.add_argument("--text", help="the reply itself")
    reader.add_argument("--json", action="store_true")
    reader.set_defaults(fn=None)

    args = parser.parse_args()
    if args.cmd == "schema":
        sys.stdout.write(render_schema(args.role))
        return 0

    report = parse(args.role, read_reply(args))
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        sys.stdout.write(render_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
