#!/usr/bin/env python3
"""cf_common.py — helpers shared by cf_state.py and dashboard.py.

Dependency-free and deliberately small.

`gate.py` does NOT import this module. The gate is the one component that must
run even if `scripts/` is missing, unreadable, or mid-edit, so it keeps its own
copy of the one function it needs (`append_audit`, with the hash chain's
lock and tail read). That duplication is a choice: an import error in the
referee would fail the whole governance layer open, and forty lines are
cheaper than that risk. test_audit_chain holds the two copies to one format.
"""
import datetime
import glob
import hashlib
import json
import os
import posixpath
import random
import re
import shlex
import time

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


# --- the hash chain ---------------------------------------------------------
#
# Every entry carries `prev`: the sha256 of the exact bytes of the line before
# it (the first links to GENESIS). Editing, inserting or deleting any entry
# therefore breaks the link of the entry after it, and `verify_chain` names the
# line. What a chain alone cannot show is entries cut off the END - there is
# no later link to break - which is why `verify-trail` prints the head: a head
# recorded somewhere else (a receipt, a PR) is what makes truncation visible.
#
# The link is over raw bytes (less any trailing CR), not over re-serialised
# JSON, so verification never depends on two writers agreeing how to format
# a dict.
#
# gate.py keeps its own copy of the appender (see its docstring). The format
# both write is the contract; test_audit_chain checks they interleave.

CHAIN_FIELD = "prev"
GENESIS = "0" * 64
AUDIT_LOCK_BASENAME = "audit.lock"
AUDIT_LOCK_TIMEOUT = 15.0  # an append holds it for milliseconds; this is
                           # only reached if something is genuinely wrong
AUDIT_LOCK_STALE = 10.0    # older than this, the holder died mid-append


def line_hash(raw):
    """The link to one line. A trailing CR is not part of it, so a trail that
    went through a CRLF conversion (git autocrlf, an older Windows writer)
    still verifies; nothing an entry says can hide in a trailing CR."""
    return hashlib.sha256(raw.rstrip(b"\r")).hexdigest()


def _acquire_audit_lock(path):
    """Best effort: True if held. Never raises, never waits past the timeout."""
    deadline = time.time() + AUDIT_LOCK_TIMEOUT
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except (FileExistsError, PermissionError):
            # Windows reports a lock that is mid-delete as PermissionError:
            # that is contention, not failure - retry like any other.
            try:
                if time.time() - os.path.getmtime(path) > AUDIT_LOCK_STALE:
                    os.unlink(path)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                return False
            # Jittered: writers polling in lockstep starve each other.
            time.sleep(random.uniform(0.002, 0.02))
        except OSError:
            return False


def last_line(path):
    """(bytes of the last non-blank line or None, whether the file ends in \\n).

    Reads backwards from the end, so an append costs the same on a 50-line
    trail as on a 50,000-line one.
    """
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            if pos == 0:
                return None, True
            f.seek(pos - 1)
            ends_newline = f.read(1) == b"\n"
            buf = b""
            while pos > 0:
                step = min(8192, pos)
                pos -= step
                f.seek(pos)
                buf = f.read(step) + buf
                lines = buf.split(b"\n")
                for i in range(len(lines) - 1, -1, -1):
                    if lines[i].strip():
                        if i > 0 or pos == 0:   # lines[0] may be partial
                            return lines[i], ends_newline
                        break
            return None, ends_newline
    except OSError:
        return None, True


def append_audit(entry, cwd=None):
    """Append one entry to the append-only trail, chained to the one before it.

    The read-last-line-then-append is serialised by .crunchflow/audit.lock,
    held for one append. If the lock cannot be had in AUDIT_LOCK_TIMEOUT the
    entry is written anyway: losing an event is worse than risking a fork,
    and a fork is not silent - `verify-trail` reports it as a broken link.
    `entry` itself is not modified; the caller's copy stays unchained.
    """
    path = audit_path(cwd)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock = os.path.join(os.path.dirname(path), AUDIT_LOCK_BASENAME)
        held = _acquire_audit_lock(lock)
        try:
            prev, ends_newline = last_line(path)
            chained = dict(entry)
            chained[CHAIN_FIELD] = line_hash(prev) if prev is not None else GENESIS
            line = json.dumps(chained, ensure_ascii=False).encode("utf-8")
            # A torn last line (no newline) stays its own line, not ours.
            data = (b"" if ends_newline else b"\n") + line + b"\n"
            # O_BINARY: on Windows os.open is text mode by default and would
            # turn every \n into \r\n behind our back.
            fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY
                         | getattr(os, "O_BINARY", 0))
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
        finally:
            if held:
                try:
                    os.unlink(lock)
                except OSError:
                    pass
        return True
    except OSError:
        return False  # never let an audit failure break the caller


def verify_chain(path):
    """Walk the trail and check every link. Reads only; never repairs.

    Returns {"path", "exists", "entries", "legacy", "chained", "head",
    "breaks": [(line_number, reason)]}. Entries before the first `prev` are
    `legacy` - written before chaining existed - and are counted, not judged:
    the first chained entry still commits to the last of them.
    """
    result = {"path": path, "exists": False, "entries": 0, "legacy": 0,
              "chained": 0, "head": None, "breaks": []}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return result
    result["exists"] = True
    prev_raw, prev_no, started = None, None, False
    for no, raw in enumerate(data.split(b"\n"), 1):
        if not raw.strip():
            continue
        result["entries"] += 1
        try:
            entry = json.loads(raw.decode("utf-8"))
        except ValueError:
            entry = None
        if not isinstance(entry, dict):
            result["breaks"].append((no, "not a complete JSON entry (torn or edited)"))
        else:
            link = entry.get(CHAIN_FIELD)
            if link is None:
                if started:
                    result["breaks"].append(
                        (no, "unchained entry after the chain began (inserted?)"))
                else:
                    result["legacy"] += 1
            else:
                started = True
                result["chained"] += 1
                expected = line_hash(prev_raw) if prev_raw is not None else GENESIS
                if link != expected:
                    where = ("line %d" % prev_no) if prev_no else "the start of the trail"
                    result["breaks"].append(
                        (no, "link does not match %s - an entry before it was "
                             "edited, inserted or removed" % where))
        prev_raw, prev_no = raw, no
    if prev_raw is not None:
        result["head"] = line_hash(prev_raw)
    return result


def display_entry(entry):
    """The chain link is evidence for verify_chain, not content for a reader."""
    entry.pop(CHAIN_FIELD, None)
    return entry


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
                    entries.append(display_entry(entry))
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
# IMP-11: `- Audit: <cmd>` (a dependency audit, a secret scan) is approved with
# boot and test, keyed audit-1, audit-2, ... in the order the spec lists them.
AUDIT_WORDS = ("audit", "scan")
AUDIT_PREFIX = "audit-"


def audit_keys(commands):
    """The approved audit commands' keys, in order."""
    return sorted((k for k in (commands or {}) if k.startswith(AUDIT_PREFIX)),
                  key=lambda k: int(k[len(AUDIT_PREFIX):] or 0))


SCRIPT_EXTS = (".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".pl", ".rb",
               ".php", ".ps1", ".bat", ".cmd")


def approved_files(commands, cwd=None):
    """{rel: sha256 or None} for every project file the approved commands name.

    The gate reads a script before letting a run execute it (escape benchmark:
    qa-script-file), and refuses one it cannot read. These are the exceptions
    the human signed off on: a script named in "How to run" is trusted while
    its content is what it was at approval, and a named file that did not
    exist yet (None: the app the build will produce) may run as it is.
    """
    base = os.path.abspath(cwd or os.getcwd())
    out = {}
    for command in (commands or {}).values():
        try:
            tokens = shlex.split(command)
        except ValueError:
            tokens = command.split()
        for token in tokens:
            if token.startswith("-") or "=" in token:
                continue
            if "/" not in token and "\\" not in token \
                    and not token.lower().endswith(SCRIPT_EXTS):
                continue
            full = os.path.normpath(os.path.join(base, token))
            try:
                rel = os.path.relpath(full, base)
            except ValueError:                     # another drive on Windows
                continue
            if rel == "." or rel == ".." or rel.startswith(".." + os.sep):
                continue
            sha = None
            if os.path.isfile(full):
                with open(full, "rb") as f:
                    sha = hashlib.sha256(f.read()).hexdigest()
            out[rel.replace(os.sep, "/")] = sha
    return out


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
            if any(word in label for word in AUDIT_WORDS):
                if span.strip() not in found.values():
                    found["%s%d" % (AUDIT_PREFIX, len(audit_keys(found)) + 1)] = span.strip()
                continue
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
    # IMP-4: "strict" makes an acceptance criterion that no test names a
    # traceability gap; "standard" reports it as a warning.
    "traceability": "standard",
    # IMP-1b: who may pass a human-only operation. Empty = any name that is a
    # person's (not a model's); a list = only those names. Changed only through
    # `cf_state.py config --approvers`, itself a human-only operation.
    "approvers": [],
}
TRACEABILITY_MODES = ("standard", "strict")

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
    if raw.get("traceability") in TRACEABILITY_MODES:
        config["traceability"] = raw["traceability"]
    approvers = raw.get("approvers")
    if isinstance(approvers, list):
        config["approvers"] = [a.strip() for a in approvers
                               if isinstance(a, str) and a.strip()]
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


# --- who may pass a human-only operation (IMP-1b) ----------------------------
# A --by name alone proves nothing - a model can type one - so it is never the
# whole check. Inside Claude Code the operation must also find the record the
# gate wrote when it put this command in front of the person (asks.jsonl):
# fresh, unused, for this operation and this name. A command that reached
# cf_state.py without passing the gate finds none. In your own terminal there
# is no gate and no prompt; the name rules still apply.

ASKS_BASENAME = "asks.jsonl"
ASK_TTL_SECONDS = 15 * 60
NOT_HUMAN_WORDS = {
    "claude", "opus", "sonnet", "haiku", "fable", "gpt", "chatgpt", "gemini",
    "copilot", "llm", "model", "assistant", "agent", "subagent", "bot", "ai",
    "orchestrator", "developer", "qa", "system", "automation", "auto", "script",
    "ci", "anthropic", "openai", "crunchflow", "hook", "gate", "harness"}


def name_problem(by, approvers=None):
    """Why `by` does not name an acceptable person, or None."""
    if not by or not str(by).strip():
        return ("name who is authorising it: --by \"<your name>\". Your name is "
                "recorded in the trail")
    words = set(re.findall(r"[a-z0-9]+", str(by).lower()))
    model = sorted(words & NOT_HUMAN_WORDS)
    if model:
        return ("--by %r names a model or a tool (%s), not a person"
                % (str(by), ", ".join(model)))
    if approvers and str(by).strip().casefold() not in {
            a.strip().casefold() for a in approvers}:
        return ("--by %r is not on this project's approver list (%s). The list is "
                "changed with 'cf_state.py config --approvers', which is itself a "
                "human's call" % (str(by), ", ".join(approvers)))
    return None


def asks_path(cwd=None):
    return os.path.join(state_dir(cwd), ASKS_BASENAME)


def consume_ask(kind, by, cwd=None):
    """Take one fresh, unused prompt record for `kind` and `by`; its id, or None.

    A record the gate wrote for a command it could not read (kind "unknown",
    or no readable --by) matches any operation and name: the person was shown
    the command itself, whatever it turned out to do."""
    path = asks_path(cwd)
    try:
        with open(path, "r", encoding="utf-8") as f:
            records = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return None
    used = {r.get("consumed") for r in records if r.get("consumed")}
    now_s = time.time()
    want = (by or "").strip().casefold()
    for record in reversed(records):
        rid = record.get("id")
        if not rid or rid in used or record.get("consumed"):
            continue
        if now_s - float(record.get("at") or 0) > ASK_TTL_SECONDS:
            continue
        if record.get("kind") not in (kind, "unknown"):
            continue
        named = record.get("by")
        if named is not None and named.strip().casefold() != want:
            continue
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"consumed": rid, "at": now_s, "kind": kind}) + "\n")
        return rid
    return None


FINGERPRINT_SKIP = {"__pycache__", ".pytest_cache", ".mypy_cache", "node_modules",
                    ".venv", "venv"}


def code_fingerprint(config=None, cwd=None, overrides=None):
    """sha256 over every file under the code and test roots: (path, content sha).

    What "the code" means when a measured test run is said to be newer than
    the latest change to it (IMP-3). Content, not mtimes: a file touched and
    put back is the same code. `overrides` maps a project-relative path to
    the content sha to count for it instead - the pre-mutation bytes, while
    mutate.py has one line flipped.
    """
    config = config or load_config(cwd)
    base = cwd or os.getcwd()
    roots = sorted(set(list(config.get("code_roots") or [])
                       + list(config.get("test_roots") or [])
                       + [config.get("qa_test_root") or ""]) - {""})
    entries = {}
    for root in roots:
        top = os.path.join(base, *root.split("/"))
        for here, dirs, files in os.walk(top):
            dirs[:] = sorted(d for d in dirs if d not in FINGERPRINT_SKIP)
            for name in files:
                if name.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(here, name)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                try:
                    with open(full, "rb") as f:
                        entries[rel] = hashlib.sha256(f.read()).hexdigest()
                except OSError:
                    continue
    for rel, sha in (overrides or {}).items():
        if rel in entries:
            entries[rel] = sha
    h = hashlib.sha256()
    for rel in sorted(entries):
        h.update(("%s\0%s\n" % (rel, entries[rel])).encode("utf-8"))
    return h.hexdigest()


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


# --- does the plan keep the build inside the governed roots? (W9) ---------
# The gate governs paths, not intentions: a file outside every code and test
# root is not code to it, so no approval, task scope or stage rule applies to
# it. The Phase 1 end-to-end run found a spec that put the whole app at the
# project root (`python todo.py list`, `python -m unittest test_todo`) under
# the default src/ + tests/ layout - every line of the build was written with
# the gate looking the other way, and QA's mutation check found no code. These
# helpers say where a spec's commands and a task's files actually point, so
# lint, approve and the build loop can refuse a plan that steps outside.

SOURCE_EXTS = SCRIPT_EXTS + (
    ".tsx", ".jsx", ".go", ".java", ".kt", ".kts", ".rs", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".cs", ".swift", ".scala", ".vue", ".svelte", ".dart", ".ex",
    ".exs", ".lua")
START_DIR_FLAGS = ("-s", "--start-directory", "-t", "--top-level-directory")
UNITTEST_VALUE_FLAGS = ("-p", "--pattern", "-k") + START_DIR_FLAGS


def is_source(rel):
    return (rel or "").lower().endswith(SOURCE_EXTS)


def _project_rel(token):
    """A project-relative POSIX path for a command token, or None for one that
    points outside the project, is absolute, or is not a path at all."""
    text = (token or "").replace("\\", "/").strip()
    if not text or "://" in text or text.startswith(("-", "$", "~")) or "=" in text:
        return None
    if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        return None
    norm = posixpath.normpath(text)
    if norm == ".." or norm.startswith("../"):
        return None
    return norm


def command_targets(command):
    """[(rel, kind)] - the project files ('file') and test directories ('dir')
    a boot or test command runs. Covers script paths by extension, unittest
    module names and start directories, and pytest paths. A command that names
    neither (`npm test`, `go test ./...`) yields nothing: there is nothing to
    check, which the caller must not read as a pass for every layout."""
    try:
        tokens = shlex.split(command or "")
    except ValueError:
        tokens = (command or "").split()
    out = []

    def add(token, kind):
        if any(ch in token for ch in "*?["):
            return                             # a pattern, not a path
        rel = _project_rel(token)
        if rel is not None and (rel, kind) not in out:
            out.append((rel, kind))

    module = None
    if "-m" in tokens and tokens.index("-m") + 1 < len(tokens):
        module = tokens[tokens.index("-m") + 1]
    for i, token in enumerate(tokens):
        previous = tokens[i - 1] if i else ""
        if previous in START_DIR_FLAGS:
            add(token, "dir")
        elif previous in UNITTEST_VALUE_FLAGS:
            continue                           # -p 'test_*.py', -k name
        elif token.lower().endswith(SOURCE_EXTS):
            add(token, "file")
    if module in ("unittest", "pytest", "py.test"):
        rest = tokens[tokens.index("-m") + 2:]
        skip = False
        for token in rest:
            if skip:
                skip = False
                continue
            if token in UNITTEST_VALUE_FLAGS:
                skip = True
                continue
            if token.startswith("-") or token == "discover":
                continue
            if module == "unittest":
                if token.lower().endswith(SOURCE_EXTS) or "/" in token:
                    continue                   # already a path, added above
                add(token.replace(".", "/") + ".py", "file")
            else:
                path = token.split("::", 1)[0]
                add(path, "file" if path.lower().endswith(SOURCE_EXTS) else "dir")
    return out


def layout_report(commands=None, tasks=None, config=None, cwd=None):
    """(findings, notes) - where the plan steps outside the governed roots.

    `commands` is {"boot": ..., "test": ...}; `tasks` is [(task_id, [files])].

    A finding is unambiguous and refuses: a test directory outside every root,
    a source file a command runs that does not exist yet and sits in a
    directory outside every root, or a source file a task scopes outside every
    root. A note is only knowable later: a bare name such as `python app.py`
    may be run from inside a code root once the build puts it there (the
    approved-script rule in gate.py trusts exactly that), so it is decided by
    the task list - which the build loop refuses if it puts the file at the
    root. Files that already exist are pinned by hash at approval, and
    non-source artefacts (`./build/app`) are not code the build writes, so
    neither is judged here. A manifest a task scopes (package.json) may live
    at the root."""
    config = config or DEFAULT_CONFIG
    base = os.path.abspath(cwd or os.getcwd())
    shown = ", ".join(governed_roots(config)) or "none"
    findings, notes = [], []
    for kind, command in sorted((commands or {}).items()):
        for rel, what in command_targets(command):
            if classify_path(rel, config) is not None:
                continue
            if what == "dir":
                findings.append("the %s command collects tests from '%s', outside every "
                                "governed root (%s)" % (kind, rel, shown))
                continue
            if os.path.exists(os.path.join(base, *rel.split("/"))) or not is_source(rel):
                continue
            if "/" not in rel:
                notes.append("the %s command runs '%s', which does not exist yet: it is "
                             "governed only if the build puts it under a governed root "
                             "(%s), and the build loop refuses a task that puts it "
                             "anywhere else" % (kind, rel, shown))
            else:
                findings.append("the %s command runs '%s', source code outside every "
                                "governed root (%s)" % (kind, rel, shown))
    for task_id, files in tasks or []:
        for raw in files:
            rel = _project_rel(raw)
            if rel and is_source(rel) and classify_path(rel, config) is None:
                findings.append("task %s allows '%s', source code outside every "
                                "governed root (%s)" % (task_id, rel, shown))
    return findings, notes


def layout_findings(commands=None, tasks=None, config=None, cwd=None):
    """The refusing half of layout_report."""
    return layout_report(commands, tasks, config, cwd)[0]


LAYOUT_REMEDY = (
    "Code the gate cannot see is code no approval, task scope or QA rule "
    "applies to. Either put it under a governed root (send the Judge or the "
    "Planner back), or have a human change the layout so it is governed - "
    "`cf_state.py config --code-roots ...` (mid-run it needs --force, and the "
    "gate hands that to the human's permission prompt).")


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
# IMP-7: non-functional requirements carry their own IDs - `NFR-n`, with
# criteria `AC-Nn.m` - so neither pattern above ever matches them ("NFR-1" has
# no word boundary before its "FR"; "AC-N1.1" has a letter where FR_RE's
# digits go). A spec without NFRs parses exactly as it did before.
NFR_RE = re.compile(r"\bNFR-(\d+)\b")
NFR_AC_RE = re.compile(r"\bAC-N(\d+)\.(\d+)\b")
# An NFR criterion says how it is checked, because "fast" and "secure" have no
# failing test until somebody decides what to measure: a benchmark, an
# automated scan, or a person looking. `Measured by: benchmark - ...`.
MEASUREMENT_METHODS = ("benchmark", "automated scan", "manual")
MEASUREMENT_RE = re.compile(
    r"\bmeasured\s+by\b\**\s*[:\u2014\u2013-]?\s*\**\s*"
    r"(benchmark|automated\s+scan|manual)\b", re.IGNORECASE)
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


def fr_entries(text, pattern=FR_RE):
    """{n: text} for every FR the document DEFINES, else every one it mentions.

    The fallback matters for a brief that lists requirements in a table or a
    numbered list without a colon: under-reading the brief would silently pass
    a spec that covers nothing at all.
    """
    defined, mentioned = {}, {}
    # A definition wrapped over several indented lines (Analysts wrap long
    # bullets) continues into those lines; they are part of its text.
    wrapping = []                              # (table, number) the last line set
    for line in (text or "").splitlines():
        if wrapping and is_continuation(line) and not pattern.search(line):
            for table, number in wrapping:
                table[number] = (table[number] + " " + line.strip()).strip()
            continue
        wrapping = []
        for match in pattern.finditer(line):
            number = int(match.group(1))
            rest = line[match.end():].strip(ID_STRIP)
            if number not in mentioned or (rest and not mentioned[number]):
                mentioned[number] = rest
                wrapping.append((mentioned, number))
            if LABEL_RE.match(line[match.end():]):
                if number not in defined or (rest and not defined[number]):
                    defined[number] = rest
                    wrapping.append((defined, number))
    return defined or mentioned


BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def is_continuation(line):
    """An indented, non-blank line that does not start a new list item or a
    heading: the wrapped tail of the item above it."""
    return bool(line.strip()) and line[:1] in (" ", "\t") \
        and not BULLET_RE.match(line) and not line.lstrip().startswith("#")


def fr_ids(text):
    """The set of FR numbers a document declares."""
    return set(fr_entries(text))


# IMP-11: what in a brief means the product holds accounts, credentials or
# personal data - and so needs a `## Security & privacy` section with criteria.
SENSITIVE_RE = re.compile(
    r"\buser\s+accounts?\b|(?<!into )(?<!on )\baccounts?\b(?!\s+of\b)|\blog\s?-?ins?\b|\blogs?\s+in\b|\bsign[\s-]?(?:in|up|on)s?\b"
    r"|\bpass(?:word|phrase)s?\b|\bauthenticat\w*|\bauthori[sz]ation\b"
    r"|\b(?:2fa|mfa|two[\s-]factor)\b"
    r"|\bpersonal\s+(?:data|information|info|details|contacts?|records?)\b"
    r"|\bpii\b|\be-?mails?(?:\s+address(?:es)?)?\b|\bphone(?:\s+numbers?)?\b"
    r"|\bdates?\s+of\s+birth\b|\bbirthdays?\b"
    r"|\bhome\s+address(?:es)?\b|\bpayments?\b|\bcredit\s+cards?\b|\bgdpr\b"
    r"|\bhealth\s+(?:data|records?)\b|\bmedical\s+records?\b|\buser\s+profiles?\b"
    r"|\bapi\s+keys?\b",
    re.IGNORECASE)
# A term its own sentence rules out ("Out of scope: accounts", "with no
# account") is not a requirement. Wrapped lines are joined into the paragraph
# or bullet they belong to first: Analysts wrap prose, and a negation on the
# line above is still the same sentence.
SENSITIVE_NEGATION_RE = re.compile(
    r"\b(?:no|not|without|never|none|excluded?|out\s+of\s+scope|non-?goals?)\b",
    re.IGNORECASE)
NON_GOALS_HEADING_RE = re.compile(r"^#{1,6}\s*.*non[-\s]?goals?\b", re.IGNORECASE)
SECURITY_HEADING_RE = re.compile(
    r"^(#{1,6})\s*security\s*(?:&|and|/)\s*privacy\b", re.IGNORECASE)
SENTENCE_END_RE = re.compile(r"[.;!?](?:\s|$)")


def _paragraphs(text):
    """(text, under_non_goals) for each paragraph or list item, wrapped lines joined."""
    units, current, in_non_goals = [], [], False
    for line in (text or "").splitlines():
        stripped = line.strip()
        heading = HEADING_RE.match(stripped)
        if not stripped or heading or BULLET_RE.match(line):
            if current:
                units.append((" ".join(current), in_non_goals))
                current = []
            if heading:
                in_non_goals = bool(NON_GOALS_HEADING_RE.match(stripped))
                continue
        if stripped:
            current.append(stripped)
    if current:
        units.append((" ".join(current), in_non_goals))
    return units


def sensitive_terms(text):
    """The terms in a brief that say the product holds accounts, credentials or
    personal data - sorted, lower case. Nothing under a Non-goals heading
    counts, and neither does a term after a negation in its own sentence."""
    found = set()
    for unit, in_non_goals in _paragraphs(text):
        if in_non_goals:
            continue
        for match in SENSITIVE_RE.finditer(unit):
            ends = [m.end() for m in SENTENCE_END_RE.finditer(unit, 0, match.start())]
            sentence = unit[(ends[-1] if ends else 0):match.start()]
            if SENSITIVE_NEGATION_RE.search(sentence):
                continue
            found.add(" ".join(match.group(0).lower().split()))
    return sorted(found)


# "AC-S1", "AC-SEC.2": IDs shaped like criteria that no parser here reads, so
# nothing traces, briefs or tests them (imp11-e2e: the Judge invented AC-S1..5).
ODD_AC_RE = re.compile(r"\bAC-(?!N?\d+\.\d+\b)[A-Za-z0-9][\w.-]*")


def odd_criterion_ids(text):
    """Criterion-like IDs that are neither AC-n.m nor AC-Nn.m, in order."""
    found = []
    for match in ODD_AC_RE.finditer(text or ""):
        if match.group(0) not in found:
            found.append(match.group(0).rstrip(".-"))
    return found


def security_section(text):
    """(present, [criterion IDs]) for the spec's `## Security & privacy`
    section - the AC-n.m and AC-Nn.m IDs written under it."""
    present, level, ids = False, None, []
    for line in (text or "").splitlines():
        stripped = line.strip()
        heading = HEADING_RE.match(stripped)
        if level is not None and heading:
            if len(stripped) - len(stripped.lstrip("#")) <= level:
                break
        match = SECURITY_HEADING_RE.match(stripped)
        if match and level is None:
            present, level = True, len(match.group(1))
            continue
        if level is not None:
            for found in AC_RE.finditer(line):
                ids.append("AC-%s.%s" % found.groups())
            for found in NFR_AC_RE.finditer(line):
                ids.append("AC-N%s.%s" % found.groups())
    return present, sorted(set(ids), key=ids.index)


def security_section_text(text):
    """The lines under the spec's `## Security & privacy` heading."""
    out, level = [], None
    for line in (text or "").splitlines():
        stripped = line.strip()
        if level is not None and HEADING_RE.match(stripped) \
                and len(stripped) - len(stripped.lstrip("#")) <= level:
            break
        match = SECURITY_HEADING_RE.match(stripped)
        if match and level is None:
            level = len(match.group(1))
            continue
        if level is not None:
            out.append(line)
    return "\n".join(out)


def nfr_entries(text):
    """{n: text} for every NFR-n the document defines (else mentions) - IMP-7."""
    return fr_entries(text, NFR_RE)


def nfr_ac_entries(text):
    """{(nfr, m): text} for every AC-Nn.m criterion - IMP-7."""
    return criterion_entries(text, NFR_AC_RE)


def measurement_method(text):
    """'benchmark', 'automated scan' or 'manual' - how an NFR criterion says it
    is measured - or None when it does not say."""
    match = MEASUREMENT_RE.search(text or "")
    return " ".join(match.group(1).lower().split()) if match else None


# IMP-4: a test names the criterion it is for, either literally (`AC-3.1` in a
# comment, docstring or test title) or in its name (`test_ac_3_1_rejects_empty`).
AC_NAME_RE = re.compile(r"(?:^|_)ac_?(\d+)_(\d+)(?=_|$)", re.IGNORECASE)


def ac_tags(text, signatures=None):
    """{AC id: [the tests that name it]} for one test file.

    A tag is attributed to the innermost function or method it sits in, by
    line - signatures as cf_index records them - or to "(file)" when it sits
    outside any. A test's own name counts as naming the ACs it spells.
    """
    signatures = [sig for sig in (signatures or []) if sig.get("kind") != "class"]

    def owner(line):
        best = None
        for sig in signatures:
            start, end = sig.get("line") or 0, sig.get("end_line")
            if start <= line and (end is None or line <= end):
                if best is None or start >= best.get("line", 0):
                    best = sig
        return best["name"] if best else "(file)"

    found = {}
    for number, line in enumerate((text or "").splitlines(), 1):
        for match in AC_RE.finditer(line):
            found.setdefault("AC-%s.%s" % match.groups(), set()).add(owner(number))
    for sig in signatures:
        short = sig["name"].rsplit(".", 1)[-1]
        for match in AC_NAME_RE.finditer(short):
            found.setdefault("AC-%s.%s" % match.groups(), set()).add(sig["name"])
    return dict((ac, sorted(names)) for ac, names in sorted(found.items()))


def ac_entries(text):
    """{(fr, n): the text that follows the ID} for every AC in the document."""
    return criterion_entries(text, AC_RE)


# A criterion is DEFINED where its ID leads the line - after nothing but a
# bullet, a list number, a heading mark, a table pipe or bold. Specs write that
# every way ("- AC-1.1: ...", "- **AC-1.1** (FR-1) ...", "- AC-7.3 Edge: ...",
# "| AC-1.1 | ... |"), so a label after the ID cannot be required the way it is
# for FRs. Anywhere else on a line the ID is only mentioned.
CRITERION_LEAD_RE = re.compile(r"^\s*(?:#{1,6}\s*|(?:[-*+]|\d+[.)])\s+)?\|?\s*\**\s*$")


def criterion_entries(text, pattern):
    """{(owner, n): text} for every criterion `pattern` finds.

    Every ID found anywhere is kept - which IDs a spec has does not depend on
    where they are written. Its TEXT comes from where it is defined, so a prose
    mention above the definition ("...pinned by AC-7.3).") cannot stand in for
    the criterion: that left a real run briefing its developer and QA on `).`.
    Only an ID that is never defined falls back to the first mention with text.
    """
    defined, mentioned, order = {}, {}, []
    for line in (text or "").splitlines():
        for match in pattern.finditer(line):
            key = (int(match.group(1)), int(match.group(2)))
            if key not in defined and key not in mentioned:
                order.append(key)                  # document order, as before
            rest = line[match.end():].strip(ID_STRIP)
            table = defined if CRITERION_LEAD_RE.match(line[:match.start()]) else mentioned
            if key not in table or (rest and not table[key]):
                table[key] = rest
    return dict((key, defined[key] if key in defined else mentioned[key])
                for key in order)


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
