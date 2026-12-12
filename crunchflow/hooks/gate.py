#!/usr/bin/env python3
"""CrunchFlow governance gate — PreToolUse hook.

The deterministic referee. Claude Code calls this before every Write/Edit/
MultiEdit/NotebookEdit **and before every Bash command**. It reads
.crunchflow/state.json and decides ALLOW or DENY. Plain Python: it cannot be
persuaded, prompted, or tricked.

Rules (top-down, one implementation shared by the file tools and Bash):
  0. .crunchflow/** is written only via cf_state.py           -> DENY
  1a. Governed session: only the declared scope, all writes LOGGED
  1b. No pipeline active: code/test edits allowed but LOGGED  -> ALLOW (escape hatch)
  2. The spec is frozen the moment a human approves it;
     the task list is frozen once building starts             -> DENY
  3. No code writes before the human approved the spec        -> DENY
  3b. Approved spec changed on disk (sha256 mismatch)          -> DENY code writes
  4. Code writes only happen in the developer stage           -> DENY
  5. Developer: only the current task's allowed_files         -> DENY out of scope
  6. QA: never writes code, own tests go in the QA root only  -> DENY
  7. Everything else                                          -> ALLOW (+ audit log)

Which paths count as code, tests, QA tests and docs comes from
.crunchflow/config.json (defaults: src/, tests/, tests/qa/, docs/), so the
gate governs a Java or Node layout as readily as the one it shipped with.

**Bash is governed too.** The gate extracts the write *targets* of a shell
command (redirects, tee, sed -i, cp/mv, rm, dd of=, patch, git apply/checkout,
inline `python -c` that opens a file for writing) and runs each one through the
same rules. This is defence in depth, not a proof: a shell is an open-ended
language and `cd elsewhere && ...` moves the goalposts. What it does buy is
that the obvious bypass — `echo "fixed" > src/app.py` from an agent that is
not allowed to write src/app.py — is now denied by the same referee, so QA no
longer has a back door to the code it is grading.

Audit entries append to .crunchflow/audit.jsonl (append-only, never truncated),
each carrying `prev` = sha256 of the line before it, so an edited, inserted or
deleted entry breaks the chain (`cf_state.py verify-trail`). The append holds
.crunchflow/audit.lock for milliseconds and goes ahead without it rather than
wait or drop an event. The gate keeps its own copy of that appender rather
than importing scripts/cf_common.py on purpose — an import error in the
referee would fail the whole governance layer open.

Exit contract: JSON permissionDecision on stdout, exit 0.
"""
import datetime
import hashlib
import json
import os
import random
import re
import shlex
import sys
import time

ALLOW, DENY = "allow", "deny"

# The layout this gate polices, overridable per project via
# .crunchflow/config.json - which is written only through cf_state.py, so a
# model cannot widen its own scope (rule 0). The defaults are what CrunchFlow
# shipped with, so a project without a config behaves exactly as before.
#
# The config is parsed here rather than imported from scripts/cf_common.py for
# the same reason append_audit is duplicated: an import error in the referee
# would fail the whole governance layer open. Both readers parse the same file,
# so there is still one source of truth - the file.
DEFAULTS = {
    "code": ("src",),
    "test": ("tests",),
    "qa": "tests/qa",
    "docs": "docs",
}
_PAYLOAD_CWD = None   # remembered as soon as it is parsed, for emergency()
_CASE_INSENSITIVE = None  # probed per call from the project's filesystem


def now():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


GENESIS = "0" * 64   # chain format: see scripts/cf_common.py, "the hash chain"


def _audit_lock(path):
    """Best effort, bounded wait; mirrors cf_common._acquire_audit_lock."""
    deadline = time.time() + 15.0
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except (FileExistsError, PermissionError):
            # Windows reports a lock that is mid-delete as PermissionError:
            # that is contention, not failure - retry like any other.
            try:
                if time.time() - os.path.getmtime(path) > 10.0:
                    os.unlink(path)
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                return False
            time.sleep(random.uniform(0.002, 0.02))
        except OSError:
            return False


def _last_line(path):
    """(last non-blank line's bytes or None, ends with \\n); mirrors cf_common."""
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
                        if i > 0 or pos == 0:
                            return lines[i], ends_newline
                        break
            return None, ends_newline
    except OSError:
        return None, True


def append_audit(cwd, event, detail, actor="hook"):
    """One chained line, appended. Deliberately duplicated from cf_common.py.

    Same contract: serialised by .crunchflow/audit.lock, written anyway if
    the lock is unavailable, and never allowed to change a gate decision.
    """
    path = os.path.join(cwd, ".crunchflow", "audit.jsonl")
    entry = {"ts": now(), "actor": actor, "event": event, "detail": detail}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock = os.path.join(os.path.dirname(path), "audit.lock")
        held = _audit_lock(lock)
        try:
            prev, ends_newline = _last_line(path)
            entry["prev"] = (hashlib.sha256(prev.rstrip(b"\r")).hexdigest()
                             if prev is not None else GENESIS)
            line = json.dumps(entry, ensure_ascii=False).encode("utf-8")
            data = (b"" if ends_newline else b"\n") + line + b"\n"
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
    except OSError:
        pass  # never let an audit failure change a gate decision


def load_state(cwd):
    try:
        with open(os.path.join(cwd, ".crunchflow", "state.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def case_insensitive_fs(cwd):
    """Does this project's filesystem treat SRC and src as one name?

    Probed, not assumed. os.path.normcase answers for the OS, not the disk:
    it is a no-op on every POSIX system, yet macOS's default volume is
    case-insensitive, and trusting normcase there let SRC/app.py through as
    an ungoverned path (escape benchmark: qa-write-case). The probe asks the
    filesystem directly, inside the project, about .crunchflow - or the
    project directory itself if there is no state yet.
    """
    if os.path.normcase("A") == "a":
        return True
    base = os.path.abspath(cwd)
    for name in (".crunchflow", None):
        if name:
            path = os.path.join(base, name)
            alt = os.path.join(base, name.swapcase())
        else:
            path = base
            alt = os.path.join(os.path.dirname(base), os.path.basename(base).swapcase())
        if alt == path or not os.path.exists(path):
            continue
        try:
            return os.path.exists(alt) and os.path.samefile(path, alt)
        except OSError:
            return False
    return False


def casekey(text):
    """The comparison key for a project-relative path."""
    key = os.path.normcase(text).replace("\\", "/")
    return key.lower() if _CASE_INSENSITIVE else key


def fold(path):
    """Case-fold and slash-normalise a prefix for comparison (see to_rel)."""
    return casekey(str(path).replace("\\", "/").strip("/"))


def load_config(cwd):
    """The governed layout for this project, already folded for comparison."""
    config = {"code": list(DEFAULTS["code"]), "test": list(DEFAULTS["test"]),
              "qa": DEFAULTS["qa"], "docs": DEFAULTS["docs"]}
    try:
        with open(os.path.join(cwd, ".crunchflow", "config.json"), "r",
                  encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = None
    if isinstance(raw, dict):
        for key, field in (("code", "code_roots"), ("test", "test_roots")):
            value = raw.get(field)
            if isinstance(value, list):
                roots = [v for v in value if isinstance(v, str) and v.strip()]
                if roots:
                    config[key] = roots
        for key, field in (("qa", "qa_test_root"), ("docs", "docs_root")):
            value = raw.get(field)
            if isinstance(value, str) and value.strip():
                config[key] = value
    return {"code": [fold(r) for r in config["code"]],
            "test": [fold(r) for r in config["test"]],
            "qa": fold(config["qa"]), "docs": fold(config["docs"])}


def under(ck, root):
    return bool(root) and (ck == root or ck.startswith(root + "/"))


def classify(ck, config):
    """'code', 'test', 'qa_test' or None - the longest matching prefix wins.

    Longest-prefix is what makes nested layouts work: with src/main/java as
    code and src/test/java as tests, a path is classified by the deeper match
    rather than by whichever root happened to be checked first.
    """
    if under(ck, config["qa"]):
        return "qa_test"
    best, kind = "", None
    for root in config["test"]:
        if under(ck, root) and len(root) > len(best):
            best, kind = root, "test"
    for root in config["code"]:
        if under(ck, root) and len(root) > len(best):
            best, kind = root, "code"
    return kind


def spec_digest(cwd, config):
    rel = config["docs"] + "/02-spec.md"
    try:
        with open(os.path.join(cwd, *rel.split("/")), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def record_transcript(cwd, payload):
    """Remember where the harness is writing the transcript.

    `cf_state.py usage` reads it later to report REAL token counts instead of
    numbers a model estimated about itself. Written only when it changes.
    """
    path = payload.get("transcript_path")
    if not path:
        return
    pointer = os.path.join(cwd, ".crunchflow", "transcript.path")
    try:
        if os.path.exists(pointer):
            with open(pointer, "r", encoding="utf-8") as f:
                if f.read().strip() == path:
                    return
        with open(pointer, "w", encoding="utf-8") as f:
            f.write(path)
    except OSError:
        pass


def decide(decision, reason=""):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


def allow():
    sys.exit(0)  # empty output = defer to the normal permission flow


def deny(reason):
    decide(DENY, "CrunchFlow gate: " + reason)


def _rel_within(base, candidate):
    """candidate as a POSIX path relative to base, or None if it escapes base."""
    try:
        rel = os.path.relpath(candidate, base)
    except ValueError:
        return None  # Windows: different drive - not ours to govern
    rel = rel.replace(os.sep, "/")
    return None if rel == ".." or rel.startswith("../") else rel


def to_rel(file_path, cwd):
    """(rel, ck) for a path inside the project, else None.

    Relative paths are resolved against the PAYLOAD's cwd, never against this
    process's own working directory. Claude Code does not promise to run hooks
    from the project root, and every write target extracted from a shell
    command is relative ("src/app.py"), so os.path.abspath() would resolve them
    somewhere else entirely and the gate would wave them through as "outside
    the project". That is a silent fail-open, which is the worst kind.

    ck is the case-folded comparison key. On a case-insensitive filesystem
    SRC/app.py, Src/App.py and src/app.py are the SAME file, so every rule must
    classify them identically - otherwise the governance layer is bypassed just
    by varying case. Whether the filesystem folds case is probed
    (case_insensitive_fs), not inferred from the OS: os.path.normcase folds on
    Windows only, but macOS's default volume folds too. rel keeps the original
    case for human-readable audit and deny messages.
    """
    if not file_path:
        return None
    base = os.path.abspath(cwd)
    candidate = file_path if os.path.isabs(file_path) else os.path.join(base, file_path)
    candidate = os.path.abspath(candidate)

    rel = _rel_within(base, candidate)
    if rel is None:
        # Fall back to fully resolved paths: a symlinked project root (macOS
        # hands out /var/folders/... for what os.getcwd() calls
        # /private/var/folders/...) makes two spellings of the same directory
        # look like an escape from it.
        try:
            rel = _rel_within(os.path.realpath(base), os.path.realpath(candidate))
        except OSError:
            rel = None
    if rel is None:
        return None
    return rel, casekey(rel)


def evaluate(ck, rel, tool, state, cwd, config):
    """The rules. Returns (decision, reason, audit_event, audit_detail).

    Single implementation, used by both the file tools and the Bash targets:
    two copies of a rule set is two rule sets. Which paths are code, tests or
    QA's own tests comes from the project's config, not from this file.
    """
    kind = classify(ck, config)
    in_code = kind == "code"
    in_tests = kind in ("test", "qa_test")
    in_qa_tests = kind == "qa_test"
    spec_doc = config["docs"] + "/02-spec.md"
    tasks_doc = config["docs"] + "/03-tasks.md"
    is_spec = ck == spec_doc
    is_tasks = ck == tasks_doc
    governed = in_code or in_tests or is_spec or is_tasks

    # Rule 0 - the state file has exactly one writer: cf_state.py.
    if ck.startswith(".crunchflow/") or ck == ".crunchflow":
        return (DENY,
                "CrunchFlow state is written only through cf_state.py. Direct edits "
                "to .crunchflow/ are not allowed.", None, None)

    # Rule 1a - a governed session: ordinary work, watched. No spec and no
    # stages, so none of the pipeline rules below apply; what applies is the
    # declared scope (if any) and a complete record of every write.
    session = (state or {}).get("governed") or {}
    if session.get("active"):
        scope = [fold(entry) for entry in (session.get("scope") or [])]
        if scope and (in_code or in_tests) and not any(under(ck, e) for e in scope):
            return (DENY,
                    "'%s' is outside this governed session's scope: %s. If you "
                    "genuinely need it, run: python <plugin>/scripts/cf_state.py "
                    "request-file %s --reason \"...\" - granted and logged, up to a "
                    "per-session budget that cf_state.py reports when it grants."
                    % (rel, session.get("scope"), rel),
                    "BLOCKED",
                    "session %s %s - outside scope %s"
                    % (tool, rel, session.get("scope")))
        return (ALLOW, "", "ALLOWED", "session %s %s" % (tool, rel))

    # Rule 1b - escape hatch: outside a pipeline everything is allowed, but code
    # edits leave a trace. Governance is scoped, not oppressive.
    if not (state and state.get("pipeline_active")):
        if governed:
            return (ALLOW, "", "ESCAPE_HATCH",
                    "%s %s allowed outside pipeline (logged)" % (tool, rel))
        return (ALLOW, "", None, None)

    stage = state.get("stage", "idle")
    approved = bool(state.get("spec_approved"))

    # Rule 2 - nobody rewrites the spec or tasks to match the code. The spec
    # freezes at approval, not at build start: a human approved those bytes.
    if is_spec and (approved or stage in ("developer", "qa", "release")):
        why = ("a human approved these exact bytes" if approved
               else "the build has started")
        return (DENY,
                "%s is frozen (%s). Code conforms to the spec, never the reverse. "
                "To change it, a human must re-approve: the gate compares the file "
                "against the approved sha256 on every code write." % (rel, why),
                "BLOCKED", "%s %s frozen (approved=%s, stage=%s)" % (tool, rel, approved, stage))
    if is_tasks and stage in ("developer", "qa", "release"):
        return (DENY,
                "%s is frozen during the %s stage. The tasks were derived from an "
                "approved spec; code must match them, not the other way around."
                % (rel, stage),
                "BLOCKED", "%s %s frozen during %s" % (tool, rel, stage))

    # Rule 3 - the human gate is real.
    if in_code and not approved:
        return (DENY,
                "No approved spec. Run /crunch to produce %s, have a human review "
                "it, then /crunch-approve. Until then the code roots (%s) are "
                "read-only." % (spec_doc, ", ".join(config["code"]) or "none"),
                "BLOCKED", "%s %s - no approved spec" % (tool, rel))

    # Rule 3b - the approval is bound to the spec's bytes, not to a boolean.
    if (in_code or in_tests) and approved and state.get("spec_sha256"):
        current = spec_digest(cwd, config)
        if current != state.get("spec_sha256"):
            return (DENY,
                    "%s changed after it was approved (%s). Every code write is "
                    "blocked until the approved bytes are restored or a human "
                    "re-approves. Run: cf_state.py verify-spec"
                    % (spec_doc, "file is missing" if current is None else "sha256 mismatch"),
                    "BLOCKED", "%s %s - approved spec no longer matches" % (tool, rel))

    # Rule 6 - QA is an examiner, not a repairman.
    if stage == "qa":
        if in_code:
            return (DENY,
                    "QA cannot write code. An examiner who can fix the exam is not an "
                    "examiner. Report the failure in %s/04-qa-report.md instead."
                    % config["docs"],
                    "BLOCKED", "%s %s - QA may not edit code" % (tool, rel))
        if in_tests and not in_qa_tests:
            return (DENY,
                    "QA writes its OWN tests under %s/ only - never the developer's "
                    "tests." % config["qa"],
                    "BLOCKED", "%s %s - QA tests live in %s/" % (tool, rel, config["qa"]))
        if in_qa_tests:
            return (ALLOW, "", "ALLOWED", "%s %s (qa)" % (tool, rel))
        return (ALLOW, "", None, None)

    # Rule 4 - code is only ever written during the developer stage.
    if in_code and stage != "developer":
        return (DENY,
                "code is only written during the developer stage (current stage: %s)."
                % stage,
                "BLOCKED",
                "%s %s - src writes only in developer stage (now: %s)" % (tool, rel, stage))

    # Rule 5 - the scope guard: only the current task's files.
    if stage == "developer" and (in_code or in_tests):
        task = state.get("current_task") or {}
        raw_allowed = [a.replace("\\", "/").lstrip("./")
                       for a in (task.get("allowed_files") or [])]
        allowed = {casekey(a) for a in raw_allowed}
        if ck not in allowed:
            return (DENY,
                    "'%s' is not in task %s's allowed files: %s. If you genuinely need "
                    "it, run: python <plugin>/scripts/cf_state.py request-file %s "
                    "--reason \"...\" (the extension is logged in the audit trail)."
                    % (rel, task.get("id", "?"), sorted(raw_allowed), rel),
                    "BLOCKED",
                    "%s %s - outside task %s scope %s"
                    % (tool, rel, task.get("id", "?"), sorted(raw_allowed)))
        return (ALLOW, "", "ALLOWED", "%s %s (task %s)" % (tool, rel, task.get("id", "?")))

    # Rule 7 - default: allow; code-adjacent writes still leave a trace.
    if governed:
        return (ALLOW, "", "ALLOWED", "%s %s (stage %s)" % (tool, rel, stage))
    return (ALLOW, "", None, None)


# --- Bash governance -------------------------------------------------------
# A shell is an open-ended language, so this is a denylist of the constructs
# that actually write files, not a proof of containment. Every target found
# here goes through evaluate() - the same rules as a Write.

REDIRECT_RE = re.compile(r"""(?:^|[\s;&|(])(?:\d*|&)>>?\|?\s*("[^"]*"|'[^']*'|[^\s;&|<>()]+)""")
WRITEISH_RE = re.compile(
    r"""open\s*\(|write_text|writelines|\.write\s*\(|shutil\.(?:copy|move)|"""
    r"""os\.(?:remove|unlink|rename|replace)|writeFile|unlink|>>?"""
)
REDIRECT_TOKEN_RE = re.compile(r"""\d*>>?\|?|&>>?|<{1,3}""")

ALL_ARG_WRITERS = {"tee", "rm", "unlink", "shred", "touch", "truncate", "patch"}
LAST_ARG_WRITERS = {"cp", "mv", "install", "rsync", "ln"}
INLINE_CODE = {"python", "python3", "py", "node", "perl", "ruby", "php", "sh", "bash", "zsh"}
GIT_WRITERS = {"apply", "checkout", "restore", "clean", "stash", "mv", "rm"}
WRAPPERS = {"env", "sudo", "nohup", "time", "command", "xargs", "nice", "then", "do", "else"}


def _unquote(token):
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    return token


def _segments(command):
    """Split on control operators. `>|` (clobber) is a redirect, not a pipe:
    splitting it hid its target (escape benchmark: qa-clobber). `|&` pipes
    stderr too and is one operator, not `|` then a stray `&`."""
    return [s for s in re.split(r"\|\||\|&|&&|;|\n|(?<!>)\|", command or "") if s.strip()]


def _tokens(segment):
    try:
        raw = shlex.split(segment, posix=True)
    except ValueError:
        raw = segment.split()
    out, skip = [], False
    for token in raw:
        if skip:
            skip = False
            continue
        if REDIRECT_TOKEN_RE.fullmatch(token):
            skip = True          # the next token is the redirect target
            continue
        if token.startswith((">", "<")):
            continue
        out.append(token)
    return out


def _argv(tokens):
    """(argv0, args) with leading VAR=val assignments and wrappers stripped."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in WRAPPERS or ("=" in token and not token.startswith("-")):
            i += 1
            continue
        break
    if i >= len(tokens):
        return "", []
    argv0 = os.path.basename(tokens[i]).lower()
    if argv0.endswith(".exe"):
        argv0 = argv0[:-4]
    return argv0, tokens[i + 1:]


def _inline_paths_re(config):
    """Governed-looking paths inside inline code, for THIS project's layout.

    It used to be a fixed list - src, tests, docs, .crunchflow - so on a
    node layout `python -c "open('lib/app.js','w')..."` wrote code unseen
    (escape benchmark: node-python-c, node-node-e). The defaults stay in, so
    a configured layout only ever adds roots. Case-insensitive on purpose:
    a candidate that is not really governed is still classified by evaluate().
    """
    roots = {"src", "tests", "docs", ".crunchflow"}
    if config:
        roots.update(config.get("code") or [])
        roots.update(config.get("test") or [])
        roots.update(r for r in (config.get("qa"), config.get("docs")) if r)
    alternatives = "|".join(re.escape(r) for r in sorted(roots, key=len, reverse=True) if r)
    return re.compile(r"""(?<![\w./-])((?:\./)?(?:%s)/[^\s'";|&<>()\]},]*)""" % alternatives,
                      re.IGNORECASE)


PERL_TAKES_REST = set("MmIdDFxlC0")   # switches whose argument is the rest of the cluster


def perl_inplace_files(args):
    """The files `perl -i` would edit in place; [] if it is not in-place.

    Perl reads switches as clusters: `-pi` is -p then -i, `-i.bak` is -i with
    a backup suffix, and in `-pie` the e is -i's suffix, not -e. The file
    arguments are what is left once the program (-e's argument, or else the
    first plain argument, a script) is set aside. Without this, `perl -pi -e
    's/a/b/' src/app.py` rewrote code unseen (escape benchmark: qa-perl-i).
    """
    inplace, code_given, files, i = False, False, [], 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            files.extend(args[i + 1:])
            break
        if arg.startswith("-") and len(arg) > 1:
            cluster = arg[1:]
            for j, switch in enumerate(cluster):
                if switch == "i":
                    inplace = True
                    break                      # the rest is the backup suffix
                if switch in "eE":
                    code_given = True
                    if j == len(cluster) - 1:
                        i += 1                 # the program is the next argument
                    break
                if switch in PERL_TAKES_REST:
                    break
            i += 1
            continue
        files.append(arg)
        i += 1
    if not inplace:
        return []
    return files if code_given else files[1:]


def bash_write_targets(command, config=None):
    """[(path, construct)] - the files this shell command would write."""
    targets = []
    inline_paths = _inline_paths_re(config)

    def add(path, construct):
        path = _unquote((path or "").strip())
        if not path or path.startswith(("&", "/dev/", "$")):
            return
        targets.append((path, construct))

    for segment in _segments(command):
        for match in REDIRECT_RE.finditer(segment):
            add(match.group(1), "redirect")

        tokens = _tokens(segment)
        argv0, args = _argv(tokens)
        if not argv0:
            continue
        plain = [a for a in args if not a.startswith("-")]

        if argv0 in ALL_ARG_WRITERS:
            for a in plain:
                add(a, argv0)
        elif argv0 in LAST_ARG_WRITERS and plain:
            add(plain[-1], argv0)
        elif argv0 == "sed" and any(a == "--in-place" or re.fullmatch(r"-i.*", a) for a in args):
            for a in plain[1:] or plain:   # first plain arg is the sed script
                add(a, "sed -i")
        elif argv0 == "dd":
            for a in args:
                if a.startswith("of="):
                    add(a[3:], "dd")
        elif argv0 == "git" and plain and plain[0] in GIT_WRITERS:
            for a in plain[1:]:
                add(a, "git " + plain[0])
        elif argv0 in INLINE_CODE and any(a in ("-c", "-e") for a in args):
            if WRITEISH_RE.search(segment):
                for match in inline_paths.finditer(segment):
                    add(match.group(1), argv0 + " -c")
        if argv0 == "perl":
            for path in perl_inplace_files(args):
                add(path, "perl -i")

    seen, unique = set(), []
    for path, construct in targets:
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            unique.append((path, construct))
    return unique


def main():
    try:
        # Read raw bytes and decode as utf-8-sig so a UTF-8 BOM (e.g. from a
        # PowerShell pipe) is stripped regardless of the OS locale - decoding
        # with the platform default (cp1252 on Windows) would mangle it and
        # fail the gate open. UnicodeDecodeError is a ValueError, so bad bytes
        # still fall through to allow() - a decode error is never a reason to
        # block a write the gate cannot even parse.
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except ValueError:
        allow()

    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    global _PAYLOAD_CWD
    cwd = data.get("cwd") or os.getcwd()
    _PAYLOAD_CWD = cwd
    global _CASE_INSENSITIVE
    _CASE_INSENSITIVE = case_insensitive_fs(cwd)
    state = load_state(cwd)
    config = load_config(cwd)
    if state and state.get("pipeline_active"):
        record_transcript(cwd, data)

    if tool == "Bash":
        command = tool_input.get("command") or ""
        for raw_path, construct in bash_write_targets(command, config):
            resolved = to_rel(raw_path, cwd)
            if resolved is None:
                continue
            rel, ck = resolved
            actor = "hook(bash:%s)" % construct
            decision, reason, event, detail = evaluate(ck, rel, "Bash", state, cwd,
                                                      config)
            if decision == DENY:
                append_audit(cwd, event or "BLOCKED",
                             detail or ("Bash %s %s" % (construct, rel)), actor)
                deny("this shell command writes '%s' (via %s), and %s"
                     % (rel, construct, reason[0].lower() + reason[1:] if reason else "it is out of scope"))
            if event:
                append_audit(cwd, event, detail, actor)
        allow()

    file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    resolved = to_rel(file_path, cwd)
    if resolved is None:
        allow()
    rel, ck = resolved

    decision, reason, event, detail = evaluate(ck, rel, tool, state, cwd, config)
    if event:
        append_audit(cwd, event, detail)
    if decision == DENY:
        deny(reason)
    allow()


def emergency(exc):
    """A referee that crashes must still make a ruling.

    An unevaluated write is precisely what this hook exists to prevent, so a
    crash fails CLOSED while a pipeline is active. With no pipeline it fails
    OPEN: a bug in here must never stop someone editing an unrelated project,
    and outside a run the gate only logs anyway.

    (Unparseable stdin is a different case and is deliberately left open in
    main(): if the payload cannot be read, there is no call to judge.)
    """
    cwd = _PAYLOAD_CWD or os.getcwd()
    detail = "%s: %s" % (type(exc).__name__, exc)
    try:
        state = load_state(cwd)
    except Exception:  # noqa: BLE001 - nothing may escape the last-chance handler
        state = None
    if state and state.get("pipeline_active"):
        append_audit(cwd, "GATE_ERROR", "DENIED (fail closed) - " + detail)
        deny("the gate could not evaluate this call (%s). A pipeline is active, so "
             "the call is denied rather than silently allowed. Fix the input, or "
             "archive the run with 'cf_state.py reset --force' if the gate is stuck."
             % detail)
    if state is not None:
        append_audit(cwd, "GATE_ERROR", "allowed (no active pipeline) - " + detail)
    allow()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise            # decide()/allow() exit deliberately
    except Exception as exc:  # noqa: BLE001 - see emergency()
        emergency(exc)
