#!/usr/bin/env python3
"""cf_common.py — helpers shared by cf_state.py and dashboard.py.

Dependency-free and deliberately small.

`gate.py` does NOT import this module. The gate is the one component that must
run even if `scripts/` is missing, unreadable, or mid-edit, so it keeps its own
copy of the one function it needs (`append_audit`). That duplication is a
choice: an import error in the referee would fail the whole governance layer
open, and eight lines are cheaper than that risk.
"""
import datetime
import glob
import json
import os
import re

AUDIT_BASENAME = "audit.jsonl"
TRANSCRIPT_POINTER = "transcript.path"
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"


def state_dir(cwd=None):
    return os.path.join(cwd or os.getcwd(), ".crunchflow")


def state_path(cwd=None):
    return os.path.join(state_dir(cwd), "state.json")


def audit_path(cwd=None):
    return os.path.join(state_dir(cwd), AUDIT_BASENAME)


def transcript_pointer_path(cwd=None):
    return os.path.join(state_dir(cwd), TRANSCRIPT_POINTER)


def now():
    return datetime.datetime.now().strftime(TS_FORMAT)


def append_audit(entry, cwd=None):
    """Append one audit entry to the append-only trail.

    O_APPEND + a single write is atomic enough for concurrent writers on both
    POSIX and Windows for lines this size, so no lock is needed — which is the
    point: the audit trail costs O(1) per event instead of rewriting state.json.
    """
    path = audit_path(cwd)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return True
    except OSError:
        return False  # never let an audit failure break the caller


def read_audit(cwd=None, state=None):
    """The full trail from audit.jsonl, falling back to the state.json window."""
    path = audit_path(cwd)
    entries = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # a torn line loses one event, never the trail
                if isinstance(entry, dict):
                    entries.append(entry)
    except OSError:
        pass
    if not entries and isinstance(state, dict):
        return list(state.get("audit") or [])
    return entries


def _ts(value):
    try:
        return datetime.datetime.strptime(value, TS_FORMAT)
    except (TypeError, ValueError):
        return None


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def stage_timings(entries):
    """Measured stage durations, derived from the audit trail's own timestamps.

    Returns [(stage, seconds, visits)] in the order stages were first entered.
    Nothing here is self-reported: every number comes from a timestamp written
    by cf_state.py at the moment the stage actually changed.
    """
    marks = []
    end = None
    for e in entries:
        ts = _ts(e.get("ts"))
        if ts is None:
            continue
        event = e.get("event")
        if event == "PIPELINE_STARTED":
            marks.append((ts, "idle"))
        elif event in ("STAGE", "STAGE_FORCED"):
            detail = e.get("detail") or ""
            if "->" in detail:
                marks.append((ts, detail.split("->")[-1].strip()))
        elif event == "PIPELINE_ENDED":
            end = ts
    if not marks:
        return []
    if end is None:
        end = max(ts for ts, _ in marks)

    totals, visits, order = {}, {}, []
    for i, (ts, stage) in enumerate(marks):
        stop = marks[i + 1][0] if i + 1 < len(marks) else end
        seconds = max(0, int((stop - ts).total_seconds()))
        if stage not in totals:
            order.append(stage)
            totals[stage] = 0
            visits[stage] = 0
        totals[stage] += seconds
        visits[stage] += 1
    return [(s, totals[s], visits[s]) for s in order]


def parse_transcript(path):
    """Real token usage per model, read from a Claude Code transcript JSONL.

    Tolerant by design: transcript shapes change, and a metric that crashes is
    worse than a metric that reports what it could find.
    """
    totals = {}
    if not path or not os.path.exists(path):
        return totals
    try:
        handle = open(path, "r", encoding="utf-8", errors="replace")
    except OSError:
        return totals
    with handle as f:
        for line in f:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            message = record.get("message")
            if not isinstance(message, dict):
                message = record
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            model = message.get("model") or record.get("model") or "unknown"
            bucket = totals.setdefault(str(model), {
                "messages": 0, "input": 0, "output": 0,
                "cache_read": 0, "cache_write": 0,
            })
            bucket["messages"] += 1
            bucket["input"] += _int(usage.get("input_tokens"))
            bucket["output"] += _int(usage.get("output_tokens"))
            bucket["cache_read"] += _int(usage.get("cache_read_input_tokens"))
            bucket["cache_write"] += _int(usage.get("cache_creation_input_tokens"))
    return totals


def spec_sha256(cwd=None, rel="docs/02-spec.md"):
    """sha256 of the spec file, or None if it isn't there."""
    import hashlib
    path = os.path.join(cwd or os.getcwd(), *rel.split("/"))
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


# --- what the human is actually authorising -------------------------------
# The spec's "How to run" section is a file in the working tree, and QA used
# to boot the app with whatever it said, verbatim. That makes a cloned repo's
# spec a command-execution vector. So the commands are extracted at approval
# time, shown to the human as part of what they approve, and recorded in
# state.json — QA runs the recorded strings, never the current file.

RUN_HEADING_RE = re.compile(r"^#{1,6}\s*how\s+to\s+run\b", re.IGNORECASE)
HEADING_RE = re.compile(r"^#{1,6}\s")
CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
BOOT_WORDS = ("boot", "run", "start", "serve", "launch")


def extract_run_commands(cwd=None, rel="docs/02-spec.md"):
    """{"boot": ..., "test": ...} lifted from the spec's How to run section.

    Understands the documented shape - a label plus a backticked command, e.g.
    `- Boot: ` + backticks - and falls back to the first two lines of a fenced
    block. Returns only what it actually found; the caller decides whether
    that is enough.
    """
    path = os.path.join(cwd or os.getcwd(), *rel.split("/"))
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {}

    block, collecting = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if RUN_HEADING_RE.match(stripped):
            collecting = True
            continue
        if collecting and HEADING_RE.match(stripped):
            break
        if collecting:
            block.append(line)

    found, fenced, in_fence = {}, [], False
    for line in block:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            if stripped:
                fenced.append(stripped)
            continue
        for span in CODE_SPAN_RE.findall(line):
            label = line[:line.index("`" + span)].lower()
            if "test" in label:
                kind = "test"
            elif any(word in label for word in BOOT_WORDS):
                kind = "boot"
            else:
                continue
            found.setdefault(kind, span.strip())
    if fenced:
        found.setdefault("boot", fenced[0])
        if len(fenced) > 1:
            found.setdefault("test", fenced[1])
    return found


# --- what counts as code, tests and docs in THIS repo ---------------------
# The gate used to hardcode src/ + tests/ + docs/, which meant it governed
# exactly one project layout and silently governed nothing in every other.
# The config lives in .crunchflow/ on purpose: rule 0 makes that directory
# writable only through this script, so a model cannot widen its own scope.

CONFIG_BASENAME = "config.json"
DEFAULT_CONFIG = {
    "version": 1,
    "code_roots": ["src"],
    "test_roots": ["tests"],
    "qa_test_root": "tests/qa",
    "docs_root": "docs",
}

# Prefix matching, never globs: a deny must always be explainable by reading
# one string. A layout these do not cover is spelled out root by root.
PRESETS = {
    "python": {"code_roots": ["src"], "test_roots": ["tests"],
               "qa_test_root": "tests/qa", "docs_root": "docs"},
    "node": {"code_roots": ["src", "app", "lib", "components"],
             "test_roots": ["tests", "__tests__"],
             "qa_test_root": "tests/qa", "docs_root": "docs"},
    "java": {"code_roots": ["src/main/java", "src/main/resources"],
             "test_roots": ["src/test/java"],
             "qa_test_root": "src/test/java/qa", "docs_root": "docs"},
    "go": {"code_roots": ["cmd", "internal", "pkg"], "test_roots": ["test"],
           "qa_test_root": "test/qa", "docs_root": "docs"},
}

# First marker found wins; order is most-specific-language first.
DETECT_MARKERS = (
    ("go", ("go.mod",)),
    ("java", ("pom.xml", "build.gradle", "build.gradle.kts")),
    ("node", ("package.json",)),
    ("python", ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")),
)

DOC_FILES = {
    "brief": "01-brief.md",
    "spec": "02-spec.md",
    "tasks": "03-tasks.md",
    "qa_report": "04-qa-report.md",
    "designs": "design-*.md",
}


def config_path(cwd=None):
    return os.path.join(state_dir(cwd), CONFIG_BASENAME)


def normalize_root(raw):
    """A clean project-relative POSIX prefix, or None if it is not usable."""
    if not isinstance(raw, str):
        return None
    candidate = raw.replace("\\", "/").strip().strip("/")
    if not candidate:
        return None
    normalized = os.path.normpath(candidate).replace("\\", "/").strip("/")
    if not normalized or normalized == "." or normalized.startswith(".."):
        return None
    return normalized


def load_config(cwd=None):
    """The effective config: defaults, overlaid with .crunchflow/config.json.

    Tolerant by design. A malformed config must not brick the pipeline, so
    anything unreadable falls back to the defaults - which are the layout
    CrunchFlow shipped with, so an old project keeps behaving exactly as before.
    """
    config = {k: (list(v) if isinstance(v, list) else v)
              for k, v in DEFAULT_CONFIG.items()}
    try:
        with open(config_path(cwd), "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return config
    if not isinstance(raw, dict):
        return config
    for field in ("code_roots", "test_roots"):
        value = raw.get(field)
        if isinstance(value, list):
            roots = [r for r in (normalize_root(v) for v in value) if r]
            if roots:
                config[field] = roots
    for field in ("qa_test_root", "docs_root"):
        root = normalize_root(raw.get(field))
        if root:
            config[field] = root
    return config


def doc_paths(config=None):
    """{brief, spec, tasks, qa_report, designs} as project-relative paths."""
    config = config or DEFAULT_CONFIG
    root = config.get("docs_root") or "docs"
    return {key: "%s/%s" % (root, name) for key, name in DOC_FILES.items()}


def governed_roots(config):
    """Every prefix the gate will police, for display and validation."""
    return list(config.get("code_roots") or []) + list(config.get("test_roots") or [])


# --- artifact budgets -----------------------------------------------------
# Every artifact byte is re-read by every downstream agent, multiplied by that
# agent's turn count, so an unbounded document inflates the whole run rather
# than one stage. These limits already existed as prose in the agent prompts
# ("the whole file under ~80 lines", spec-linter check 10) and nothing enforced
# them - which held only while projects stayed small. Enforced at the stage
# boundary they are what keeps context cost scaling with the product instead of
# with an agent's verbosity.
#
# They are a floor under quality, not a cap on it: `set-stage --force` still
# gets a human past one, and the override is audited as STAGE_FORCED like every
# other deliberate exception.

ARTIFACT_BUDGETS = {
    "brief": {"lines": 80},
    "designs": {"lines": 120},      # per design file, not for all three together
    "spec": {"lines": 150},
    "tasks": {"tasks": 7},
    "qa_report": {"lines": 60},
}

# "## T1: ..." - the Planner's machine-parsed task heading. Shared with cf_lint
# so counting tasks and tracing them can never disagree about what a task is.
TASK_HEADING_RE = re.compile(r"^#{2,3}\s*T(\d+)\s*:", re.IGNORECASE)


def count_lines(path):
    """Total lines in a file, or None if it cannot be read.

    Total rather than non-blank: a human at the gate scrolls past blank lines
    too, and the budget exists to keep the document readable.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except OSError:
        return None


def count_tasks(path):
    """How many '## Tn:' blocks a task document declares, or None if unreadable."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if TASK_HEADING_RE.match(line.strip()))
    except OSError:
        return None


def budget_targets(key, cwd=None, config=None):
    """[(absolute path, project-relative path)] the budget for `key` applies to."""
    config = config or load_config(cwd)
    rel = doc_paths(config).get(key)
    if not rel:
        return []
    base = cwd or os.getcwd()
    if "*" in rel:
        matches = sorted(glob.glob(os.path.join(base, *rel.split("/"))))
        return [(p, os.path.relpath(p, base).replace("\\", "/")) for p in matches]
    return [(os.path.join(base, *rel.split("/")), rel)]


def check_budget(key, cwd=None, config=None):
    """[] if the artifact is inside its budget, else one message per overrun.

    A missing file is not an overrun: existence is the precondition check's job,
    and reporting "missing" here would give the same problem two different names.
    """
    budget = ARTIFACT_BUDGETS.get(key)
    if not budget:
        return []
    problems = []
    for path, shown in budget_targets(key, cwd, config):
        if "lines" in budget:
            measured = count_lines(path)
            if measured is not None and measured > budget["lines"]:
                problems.append("%s is %d lines (budget %d)"
                                % (shown, measured, budget["lines"]))
        if "tasks" in budget:
            measured = count_tasks(path)
            if measured is not None and measured > budget["tasks"]:
                problems.append("%s declares %d tasks (budget %d)"
                                % (shown, measured, budget["tasks"]))
    return problems
