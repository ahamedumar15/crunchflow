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


def merge_usage(base, delta):
    """base + delta, per model. Neither argument is mutated."""
    merged = dict((model, dict(counters)) for model, counters in (base or {}).items())
    for model, counters in (delta or {}).items():
        bucket = merged.setdefault(model, {"messages": 0, "input": 0, "output": 0,
                                           "cache_read": 0, "cache_write": 0})
        for key, value in counters.items():
            bucket[key] = bucket.get(key, 0) + value
    return merged


def parse_transcript(path, offset=0):
    """(usage per model, next offset) from a Claude Code transcript JSONL.

    Incremental on purpose. The Stop hook runs after every turn, so parsing the
    file front-to-back each time is O(n^2) over a session - by the end of a long
    run the hook re-reads tens of megabytes to learn about one new line. Starting
    from the caller's byte offset makes each refresh O(what changed).

    A trailing line without its newline is a write still in progress: it is left
    unconsumed so the next call picks it up whole, rather than being parsed half
    and then counted again.

    Tolerant by design: transcript shapes change, and a metric that crashes is
    worse than a metric that reports what it could find.
    """
    totals = {}
    if not path or not os.path.exists(path):
        return totals, offset
    try:
        handle = open(path, "rb")
    except OSError:
        return totals, offset

    consumed = max(0, int(offset or 0))
    with handle as f:
        try:
            f.seek(consumed)
        except (OSError, ValueError):
            f.seek(0)
            consumed = 0
        for raw in f:
            if not raw.endswith(b"\n"):
                break                      # partial line; the writer is mid-write
            consumed += len(raw)
            line = raw.decode("utf-8", errors="replace").strip()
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
    return totals, consumed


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
# The Command Center's live server is opt-in, per project. Installing a plugin
# must never silently open a listening socket on someone's machine, so the
# default is off and a human turns it on by writing this block by hand.
COMMAND_CENTER_DEFAULTS = {"autostart": False, "port": 7717,
                           "open_browser": True}
MIN_PORT, MAX_PORT = 1024, 65535

DEFAULT_CONFIG = {
    "version": 1,
    "code_roots": ["src"],
    "test_roots": ["tests"],
    "qa_test_root": "tests/qa",
    "docs_root": "docs",
    "command_center": dict(COMMAND_CENTER_DEFAULTS),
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
    config = {k: (list(v) if isinstance(v, list) else
                  dict(v) if isinstance(v, dict) else v)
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
    center = raw.get("command_center")
    if isinstance(center, dict):
        # `is True` on purpose: 1 and "yes" are not a human saying yes, and a
        # truthy typo must not be what opens a socket.
        if center.get("autostart") is True:
            config["command_center"]["autostart"] = True
        port = center.get("port")
        if isinstance(port, int) and not isinstance(port, bool)                 and MIN_PORT <= port <= MAX_PORT:
            config["command_center"]["port"] = port
        # `is False` on purpose, and deliberately the mirror image of the rule
        # above. `autostart` opens a listening socket nobody asked for, so it
        # demands an explicit yes. A browser tab opens only on --launch, which
        # runs because a human typed a CrunchFlow command - so it is the
        # requested behaviour, and this flag is how you opt OUT of it.
        if center.get("open_browser") is False:
            config["command_center"]["open_browser"] = False
    return config


def doc_paths(config=None):
    """{brief, spec, tasks, qa_report, designs} as project-relative paths."""
    config = config or DEFAULT_CONFIG
    root = config.get("docs_root") or "docs"
    return {key: "%s/%s" % (root, name) for key, name in DOC_FILES.items()}


def governed_roots(config):
    """Every prefix the gate will police, for display and validation."""
    return list(config.get("code_roots") or []) + list(config.get("test_roots") or [])


def classify_path(rel, config=None):
    """'code', 'test', 'qa_test' or None - the longest matching prefix wins.

    Longest-prefix is what makes nested layouts work: with src/main/java as
    code and src/test/java as tests, a path is classified by the deeper match
    rather than by whichever root happened to be checked first.

    gate.py deliberately keeps its own copy of this rule rather than importing
    it - an import error in the referee would fail the whole governance layer
    open. This copy is for everything that is NOT the referee, and it must stay
    in step with the gate's: both read the same config, and test_gate.py pins
    the gate's behaviour independently.
    """
    config = config or DEFAULT_CONFIG
    key = os.path.normcase((rel or "").replace("\\", "/").strip("/")).replace("\\", "/")

    def under(root):
        # normcase turns "/" into "\" on Windows, so the separators have to be
        # folded back BOTH sides of the comparison - otherwise "tests\qa" never
        # matches "tests/qa/..." and every QA test is classified as an ordinary
        # developer test on exactly one platform.
        root = os.path.normcase(
            (root or "").replace("\\", "/").strip("/")).replace("\\", "/")
        return bool(root) and (key == root or key.startswith(root + "/"))

    if under(config.get("qa_test_root")):
        return "qa_test"
    best, kind = "", None
    for group, name in ((config.get("test_roots") or [], "test"),
                        (config.get("code_roots") or [], "code")):
        for root in group:
            if under(root) and len(root) > len(best):
                best, kind = root, name
    return kind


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

# Below this many lines a file is cheaper to hand over whole than to describe:
# a symbol map plus the follow-up read the developer makes anyway costs more
# than the file did. Above it the map is the point. One number, shared by the
# index (which marks each file inline_eligible) and the briefing (which obeys
# that mark), so the two can never disagree about what "small" means.
INLINE_MAX_LINES = 150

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


# --- artifact parsing -----------------------------------------------------
# FR and AC IDs are the traceability spine: requirement -> criterion -> task ->
# code -> test. Everything downstream hangs off them, so they are parsed in
# exactly ONE place. cf_lint scores against these functions and cf_index builds
# its indices from them; two implementations would be two spines that agree
# right up until the day they matter.

FR_RE = re.compile(r"\bFR-(\d+)\b")
AC_RE = re.compile(r"\bAC-(\d+)\.(\d+)\b")
# An ID is DEFINED when a label follows it - "FR-1:", "**FR-1**:", "FR-1 - ".
# A bare mention ("as required by FR-1") defines nothing, which is what stops a
# spec's prose from inventing requirements the brief never stated.
LABEL_RE = re.compile(r"\**\s*[:—–-]")
# The Planner's per-task fields, as a single alternation: one field ends where
# the next begins, so a description may run over several lines without a
# continuation marker.
# The trailing `\**` matters: the Planner's template writes `**Covers:**`, so
# the closing asterisks fall AFTER the colon. Without consuming them a
# description arrives as "** the real text".
TASK_FIELD_RE = re.compile(
    r"^\s*[-*]\s*\**(covers|description|test\s+criteria|allowed\s+files)\**\s*:\**",
    re.IGNORECASE)
ID_STRIP = " :-—–*\t"

# Vocabulary that marks an acceptance criterion as exercising an edge rather
# than the happy path. Deliberately broad: a false positive here costs less
# than a false negative that sends a correct spec back round the loop.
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


def read_text(path):
    """A document's text, or None if it is not there / not readable."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def is_edge(text):
    """Does this criterion exercise an edge rather than the happy path?"""
    lowered = (text or "").lower()
    for match in EDGE_RE.finditer(lowered):
        if not NEGATED_RE.search(lowered[:match.start()]):
            return True
    return False


def fr_entries(text):
    """{n: text} for every FR the document DEFINES, else every one it mentions.

    The fallback matters for a brief that lists requirements in a table or a
    numbered list without a colon: under-reading the brief would silently pass
    a spec that covers nothing at all.
    """
    defined, mentioned = {}, {}
    for line in (text or "").splitlines():
        for match in FR_RE.finditer(line):
            number = int(match.group(1))
            rest = line[match.end():].strip(ID_STRIP)
            if number not in mentioned or (rest and not mentioned[number]):
                mentioned[number] = rest
            if LABEL_RE.match(line[match.end():]):
                if number not in defined or (rest and not defined[number]):
                    defined[number] = rest
    return defined or mentioned


def fr_ids(text):
    """The set of FR numbers a document declares."""
    return set(fr_entries(text))


def ac_entries(text):
    """{(fr, n): the text that follows the ID} for every AC in the document."""
    found = {}
    for line in (text or "").splitlines():
        for match in AC_RE.finditer(line):
            key = (int(match.group(1)), int(match.group(2)))
            rest = line[match.end():].strip(ID_STRIP)
            if key not in found or (rest and not found[key]):
                found[key] = rest
    return found


def parse_tasks(text):
    """The Planner's task blocks, as dicts.

    Returns [{id, title, covers:{fr}, criteria:{(fr,n)}, allowed_files:[...],
    description}] in document order - the order the build loop runs them in.
    """
    tasks, current, field = [], None, None
    for line in (text or "").splitlines():
        stripped = line.strip()
        heading = TASK_HEADING_RE.match(stripped)
        if heading:
            current = {"id": "T" + heading.group(1),
                       "title": stripped[heading.end():].strip(ID_STRIP),
                       "covers": set(), "criteria": set(),
                       "allowed_files": [], "description": ""}
            tasks.append(current)
            field = None
            continue
        if current is None:
            continue
        match = TASK_FIELD_RE.match(line)
        if match:
            field = re.sub(r"\s+", "_", match.group(1).strip().lower())
            body = line[match.end():]
        elif field and stripped and not stripped.startswith("#"):
            body = line          # a continuation of the field above
        else:
            if not stripped:
                field = None
            continue
        if field == "covers":
            current["covers"].update(int(n) for n in FR_RE.findall(body))
        elif field == "test_criteria":
            current["criteria"].update(
                (int(a), int(b)) for a, b in AC_RE.findall(body))
        elif field == "allowed_files":
            # De-duplicated, order preserved. A Planner that lists src/app.py
            # twice is harmless to the gate (it compares against a set) but not
            # to a briefing, which would inline that file's entire contents
            # once per mention.
            for path in CODE_SPAN_RE.findall(body):
                path = path.strip()
                if path and path not in current["allowed_files"]:
                    current["allowed_files"].append(path)
        elif field == "description":
            current["description"] = (current["description"] + " "
                                      + body.strip()).strip()
    return tasks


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
