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
  2b. Each pipeline document in its own stage: brief/designs
     freeze at approval, tasks only in planner, the QA report
     only in qa                                               -> DENY
  2c. Source code outside every governed root, during a run    -> DENY
  H. cf_state.py approve / set-stage --force / config changes
     / reset / complete-task --unproven from a tool call                                -> ASK (the human's
     permission prompt); a second Claude session or Python
     loading the plugin in-process                            -> DENY
  3. No code writes before the human approved the spec        -> DENY
  3b. Approved spec changed on disk (sha256 mismatch)          -> DENY code writes
  4. Code writes only happen in the developer stage           -> DENY
  5. Developer: only the current task's allowed_files         -> DENY out of scope
  5b. Proven TDD: a test file frozen at red (cf_verify.py red) -> DENY
  6. QA: never writes code, own tests go in the QA root only  -> DENY
  R. In any CrunchFlow project, run or no run: a command that
     cannot be undone (rm -rf ~, force push, gh pr merge, SQL
     DROP, curl | sh, --no-verify, terraform destroy)          -> DENY
     push, deploy, publish, reset --hard, clean -f, branch -D -> ASK
     a secret file (.env, *.pem, *.key, id_rsa ...) read or
     written by Read, Grep, the write tools, Bash, PowerShell -> DENY
  7. Everything else                                          -> ALLOW (+ audit log)

Which paths count as code, tests, QA tests and docs comes from
.crunchflow/config.json (defaults: src/, tests/, tests/qa/, docs/), so the
gate governs a Java or Node layout as readily as the one it shipped with.

**Bash is governed too.** The gate extracts the write *targets* of a shell
command (redirects, tee, sed -i, cp/mv, rm, dd of=, patch, git apply/checkout,
inline `python -c` that opens a file for writing) and runs each one through the
same rules, in every directory the shell could be in after a `cd`, `pushd`,
subshell, `bash -c`, `eval` or substitution. This is defence in depth, not a
proof: a shell is an open-ended language, and a target held in a variable or
an encoded script still gets past. What it does buy is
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
import fnmatch
import hashlib
import json
import os
import posixpath
import random
import re
import shlex
import sys
import tempfile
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


# What counts as source code (W9b). A copy of cf_common.SOURCE_EXTS kept here
# for the same reason as the config parser: the referee imports nothing from
# scripts/. test_ungoverned_source pins the two lists to each other.
SOURCE_EXTS = (".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".pl", ".rb",
               ".php", ".ps1", ".bat", ".cmd",
               ".tsx", ".jsx", ".go", ".java", ".kt", ".kts", ".rs", ".c", ".cc", ".cpp",
               ".h", ".hpp", ".cs", ".swift", ".scala", ".vue", ".svelte", ".dart", ".ex",
               ".exs", ".lua")


def is_source(ck):
    return ck.lower().endswith(SOURCE_EXTS)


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


# IMP-12 - who is acting. Claude Code puts `agent_type` and `agent_id` on every
# hook payload from inside a subagent, and on none from the main session. The
# type of a plugin's agent is namespaced (`crunchflow:crunchflow-developer`), and
# a project's own .claude/agents/ cannot define a namespaced name - so the
# developer's identity cannot be claimed from the project. A session started
# with `claude --agent <type>` carries the type with NO agent_id, so both are
# required. (Measured, not assumed: see THREAT_MODEL.md, "Who is acting".)
ROLE_AGENTS = {
    "developer": "crunchflow:crunchflow-developer",
    "qa": "crunchflow:crunchflow-qa",
}


def actor_of(payload):
    """Who made this call, from the hook payload the platform sends."""
    payload = payload or {}
    return {"type": payload.get("agent_type") or None,
            "id": payload.get("agent_id") or None}


def acting_as(actor, role):
    """Is this the plugin's own agent for `role`, running as a subagent?"""
    return bool(actor and actor.get("id")) and actor.get("type") == ROLE_AGENTS[role]


def describe_actor(actor):
    if not actor or not actor.get("type"):
        return "the main session"
    if not actor.get("id"):
        return "a session started as '%s' (not a subagent)" % actor["type"]
    return "the '%s' agent" % actor["type"]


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


def evaluate(ck, rel, tool, state, cwd, config, actor=None):
    """The rules. Returns (decision, reason, audit_event, audit_detail).

    Single implementation, used by both the file tools and the Bash targets:
    two copies of a rule set is two rule sets. Which paths are code, tests or
    QA's own tests comes from the project's config, not from this file.

    `actor` is who made the call (actor_of), when that is known. None means it
    is not - the integrity check judging a change whose author it cannot name -
    and then the identity rules (4b, 6b) are not applied; every other rule is.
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

    # Rule 2b - each pipeline document is written in its own stage (IMP-2).
    # The brief and the designs are what a human approved the spec from, so
    # they freeze with it. The task list is the Planner's alone. The QA report
    # is QA's verdict, so nobody else may write it - in release, cf_trace.py
    # adds the Traceability section from inside its own process, which is not
    # a tool call and never reaches this rule.
    docs = config["docs"] + "/"
    is_brief = ck == docs + "01-brief.md"
    is_design = (ck.startswith(docs + "design-") and ck.endswith(".md")
                 and "/" not in ck[len(docs):])
    is_qa_report = ck == docs + "04-qa-report.md"
    if (is_brief or is_design) and approved:
        return (DENY,
                "%s is frozen: the spec a human approved was built from it, so it is "
                "part of the record of that approval." % rel,
                "BLOCKED", "%s %s frozen at approval" % (tool, rel))
    if is_tasks and stage != "planner":
        return (DENY,
                "%s is written only in the planner stage (current stage: %s)."
                % (rel, stage),
                "BLOCKED", "%s %s - tasks only in planner (now: %s)" % (tool, rel, stage))
    if is_qa_report and stage == "qa" and actor is not None and not acting_as(actor, "qa"):
        return (DENY,
                "%s is QA's verdict, written only by the QA agent (%s). This call "
                "came from %s." % (rel, ROLE_AGENTS["qa"], describe_actor(actor)),
                "BLOCKED", "%s %s - QA report by %s, not QA"
                % (tool, rel, describe_actor(actor)))
    if is_qa_report and stage != "qa":
        return (DENY,
                "%s is QA's verdict and is written only in the qa stage (current "
                "stage: %s). In release, cf_trace.py --write adds the Traceability "
                "section itself." % (rel, stage),
                "BLOCKED", "%s %s - QA report only in qa (now: %s)" % (tool, rel, stage))

    # Rule 2c - no source code outside the governed roots during a run (W9b).
    # The gate governs by path, so a source file outside every code and test
    # root was simply not code to it: no approval, task scope or QA rule
    # applied. W9 keeps the plan inside the roots; this keeps the writes there.
    # Manifests, docs and generated pages are not source and stay writable.
    if not governed and is_source(ck):
        return (DENY,
                "'%s' is source code outside every governed root (%s). During a "
                "run, code lives under the code or test roots, where approval, task "
                "scope and QA apply to it - put it there, or have a human change the "
                "layout (cf_state.py config --code-roots ...)."
                % (rel, ", ".join(list(config["code"]) + list(config["test"])) or "none"),
                "BLOCKED", "%s %s - source outside the governed roots" % (tool, rel))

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
        # Rule 6b - QA's tests are QA's own (IMP-12).
        if in_qa_tests and actor is not None and not acting_as(actor, "qa"):
            return (DENY,
                    "QA's own tests under %s/ are written only by the QA agent (%s). "
                    "This call came from %s." % (config["qa"], ROLE_AGENTS["qa"],
                                                 describe_actor(actor)),
                    "BLOCKED", "%s %s - QA test written by %s, not QA"
                    % (tool, rel, describe_actor(actor)))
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

    # Rule 4b - and only by the developer (IMP-12, W7). Stage and scope say
    # what may be written and where; this says by whom. The orchestrator is a
    # dispatcher: if it could write the task's files itself, the TDD agent, its
    # briefing and its handoff would all be optional.
    if stage == "developer" and (in_code or in_tests) and actor is not None \
            and not acting_as(actor, "developer"):
        return (DENY,
                "during the developer stage, code and tests are written only by the "
                "developer agent (%s). This call came from %s. Spawn the developer "
                "with its briefing (cf_brief.py developer --task <id>)."
                % (ROLE_AGENTS["developer"], describe_actor(actor)),
                "BLOCKED", "%s %s - written by %s, not the developer"
                % (tool, rel, describe_actor(actor)))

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
        # Rule 5b - proven TDD: once red is recorded (cf_verify.py red), the
        # task's test files are frozen by sha256. The tests that were red are
        # the tests that must go green; weakening one to pass is the cheat.
        red = ((task.get("tdd") or {}).get("red") or {})
        frozen = {casekey(str(k).replace("\\", "/").lstrip("./"))
                  for k in (red.get("frozen_tests") or {})}
        if ck in frozen:
            return (DENY,
                    "'%s' was frozen when task %s recorded red. The tests that failed "
                    "are the tests that must pass - implement the code instead. If the "
                    "test itself is wrong, stop and say so in CONCERNS; a human "
                    "restarts the task." % (rel, task.get("id", "?")),
                    "BLOCKED",
                    "%s %s - test frozen at red (task %s)" % (tool, rel, task.get("id", "?")))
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
WRAPPERS = {"env", "sudo", "nohup", "time", "command", "nice", "then", "do",
            "else", "elif", "if", "while", "until"}


def _unquote(token):
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    return token


HEREDOC_RE = re.compile(r"""<<(-?)\s*(['"]?)([A-Za-z_][\w.-]*)\2""")
SUBST_OPENERS = ("$(", "<(", ">(")


def _span_end(text, i):
    """Index just past the substitution starting at text[i] - `$(`, `<(`,
    `>(` or a backtick - honouring nested parentheses and quotes."""
    if text[i] == "`":
        j = i + 1
        while j < len(text):
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == "`":
                return j + 1
            j += 1
        return len(text)
    depth, quote, j = 0, None, i + 1
    while j < len(text):
        c = text[j]
        if quote:
            if c == "\\" and quote == '"':
                j += 2
                continue
            if c == quote:
                quote = None
        elif c == "\\":
            j += 2
            continue
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return len(text)


def substitutions(text):
    """The commands inside `$(...)`, backticks, `<(...)` and `>(...)` -
    outside single quotes, which is everywhere they run. Top level only;
    the caller recurses."""
    found, quote, i = [], None, 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == "'" and quote is None:
            quote = "'"
            i += 1
            continue
        if c == '"':
            quote = None if quote == '"' else '"'
            i += 1
            continue
        if c == "`" or text.startswith(SUBST_OPENERS, i):
            end = _span_end(text, i)
            inner = text[i + 1:end - 1] if c == "`" else text[i + 2:end - 1]
            found.append(inner)
            i = end
            continue
        i += 1
    return found


def _segments(command):
    """[(segment, heredoc_body, body_expands, settled, piped, ends)] - the simple
    commands, split on control operators OUTSIDE quotes, with any heredoc body
    attached.

    `piped` is True when the segment reads the previous one's output (`|`).
    `ends` is the operator that ended it (`&&`, `||`, `|`, `|&`, `;`, `&`,
    `(`, `)`, a newline, or None at the end of the input).

    `settled` is True while nothing but `;` and newlines has come before the
    segment and it is not itself piped, backgrounded or grouped in a subshell:
    only then is a variable it assigns certainly the value that follows. After
    `&&`, `||`, `|`, `&` or a parenthesis an assignment may not run, or may
    run in a subshell that forgets it, so it only adds a possibility.

    Quote-blind splitting cut `bash -c 'cd src && echo x > app.py'` at the
    quoted `&&`, so the `cd` was never seen. Grouping parentheses separate
    commands; substitutions (`$(...)`, backticks, `<(...)`) are kept whole
    for the caller to parse as subshells. A heredoc body is not a command:
    it is data, or a program for whatever reads it - and one apostrophe in it
    ("It's") would otherwise swallow the rest of the input as a quote.
    `>|` is a redirect and `|&` one operator (escape benchmark: qa-clobber).
    """
    text = command or ""
    out, buf, bodies, pending = [], [], [], []
    quote, i, n = None, 0, len(text)
    expands = [False]
    unsettled = [False]          # sticky: once anything conditional has been seen
    piped = [False]

    def flush(ends_with=None):
        settled = not unsettled[0] and ends_with not in ("|", "|&", "&", "(", ")")
        out.append(("".join(buf), "\n".join(bodies) if bodies else None, expands[0],
                    settled, piped[0], ends_with))
        piped[0] = ends_with in ("|", "|&")
        if ends_with not in (None, ";", "\n"):
            unsettled[0] = True
        del buf[:]
        del bodies[:]
        expands[0] = False

    while i < n:
        c = text[i]
        if quote == "'":
            buf.append(c)
            if c == "'":
                quote = None
            i += 1
            continue
        if c == "`" or text.startswith(SUBST_OPENERS, i):     # also inside "..."
            end = _span_end(text, i)
            buf.append(text[i:end])
            i = end
            continue
        if quote == '"':
            buf.append(c)
            if c == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                quote = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            buf.extend((c, text[i + 1]))
            i += 2
            continue
        if c in "'\"":
            quote = c
            buf.append(c)
            i += 1
            continue
        if text.startswith("<<", i) and not text.startswith("<<<", i):
            match = HEREDOC_RE.match(text, i)
            if match:
                pending.append((match.group(3), match.group(1) == "-", not match.group(2)))
                buf.append(match.group(0))
                i = match.end()
                continue
        if c == "\n":
            i += 1
            for delimiter, strip_tabs, expand in pending:   # bodies follow, in order
                lines = []
                while i < n:
                    j = text.find("\n", i)
                    line = text[i:] if j < 0 else text[i:j]
                    i = n if j < 0 else j + 1
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
                    lines.append(line)
                bodies.append("\n".join(lines))
                expands[0] = expands[0] or expand
            pending = []
            flush("\n")
            continue
        two = text[i:i + 2]
        if two in ("||", "&&", "|&"):
            flush(two)
            i += 2
            continue
        if c == "(" and buf and buf[-1] == "=" and ARRAY_ASSIGN_RE.search("".join(buf)):
            end = _paren_end(text, i)
            buf.append(text[i:end])                     # `A=(a b)`: one word
            i = end
            continue
        if c in ";()" or (c == "|" and not (buf and buf[-1] == ">")):
            flush(c)
            i += 1
            continue
        if c == "&" and not (buf and buf[-1] in "<>") and not text.startswith("&>", i):
            flush("&")                                  # `cmd &` - backgrounded
            i += 1
            continue
        buf.append(c)
        i += 1
    flush()
    return [seg for seg in out if seg[0].strip() or seg[1]]


ARRAY_ASSIGN_RE = re.compile(r"(?:^|\s)[A-Za-z_]\w*\+?=$")


def _paren_end(text, i):
    """Index just past the `)` matching the `(` at text[i], quotes honoured."""
    depth, quote, n = 0, None, len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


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
        if token in WRAPPERS or token in ("{", "}", "!") \
                or ("=" in token and not token.startswith("-")):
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


UNKNOWN = "\0unknown"        # a directory or value the gate cannot resolve
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
MAX_SHELL_DEPTH = 4
MAX_CANDIDATES = 64          # values one word may take before it counts as unknown

# Variables read from the hook's own environment, which the shell inherits
# from the same Claude Code process. Any other variable the command did not
# set itself could hold anything (a profile, an env file), so it is UNKNOWN.
INHERITED = ("HOME", "USERPROFILE", "TMPDIR", "TMP", "TEMP", "CLAUDE_PROJECT_DIR")
DECLARERS = {"export", "declare", "typeset", "local", "readonly"}
KEYWORDS = {"{", "}", "!", "then", "do", "else", "elif", "if", "while", "until", "time"}

NAME_RE = re.compile(r"[A-Za-z_]\w*")
ASSIGN_RE = re.compile(r"([A-Za-z_]\w*)(\+?)=(.*)", re.S)
BRACE_RE = re.compile(r"([A-Za-z_]\w*|\d+|[@*#])(?:(:?[-=+?])(.*))?", re.S)
VAR_REF_RE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")


class Unresolved(str):
    """A write target whose value the gate cannot know: a variable the command
    never set, a computed one, a command substitution, input read by xargs."""


class Opaque(str):
    """A program the gate cannot read - decoded, downloaded, read from a file
    on stdin, or named by a value it cannot resolve - so whatever it writes
    is unknowable. The string says where the program comes from."""


class Subtree(str):
    """A write target that is "some file under this path": what `find DIR`
    hands to `-delete`, `-exec` or `xargs`."""


STDIN = "\0stdin"            # env key: the program text a nested shell's stdin holds
CODE_FLAGS = {"python": ("-c", "-m"), "python3": ("-c", "-m"), "py": ("-c", "-m"),
              "node": ("-e", "-p", "--eval", "--print", "-r", "--require"),
              "perl": ("-e", "-E"), "ruby": ("-e",), "php": ("-r", "-a")}
VALUE_FLAGS = {"-W", "-X", "-o", "+o", "-O", "+O", "-I", "-x"}
PROJECT = "\0project"        # env key: the project directory, to read scripts from
TRUSTED = "\0trusted"        # env key: {casekey(rel): sha256 or None} named at approval
SCRIPT_MAX = 1 << 20
# The referee's own scripts (cf_state.py, mutate.py, ...) run from here. They
# are the governance layer, not something it governs, so they are not opened.
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE_LETTERS = {"python": "cm", "python3": "cm", "py": "cm", "node": "epr",
                "perl": "eE", "ruby": "e", "php": "ra"}


# --- human-only operations (IMP-1) -------------------------------------------
# A few cf_state.py commands are a human's decision, not a model's: approving
# the spec, forcing a stage, changing the governed layout, resetting a run.
# Nothing in a hook payload proves a human is at the keyboard (Phase 0 spike:
# a model can start `claude -p "/crunchflow:crunch-approve"` and that child
# session looks exactly like a typed command). So the gate does not try to
# recognise the human. It hands the call to Claude Code's own permission
# dialog ("ask"), the one channel a model cannot answer; with nobody there
# to answer (a headless child), the call does not run.
#
# Asking only helps if the dialog cannot be walked round, so two routes are
# denied outright: starting another Claude Code session from a shell, and
# Python that reaches into the plugin's own modules in-process (W8: importing
# cf_state and calling save() flipped spec_approved with no trail entry).
# Both are pattern checks, like the rest of the Bash analysis: defence in
# depth against the direct forms, not a proof against deliberate obfuscation.

class HumanOnly(str):
    """A cf_state.py operation only a human may authorise; the string names it.

    `kind` is the operation as cf_state.py names it when it looks for the
    prompt record (approve, reset, set-stage --force, config,
    complete-task --unproven, or unknown), and `by` the --by name the command
    gives, if the gate could read one."""
    kind = "unknown"
    by = None


def _human(text, kind, words):
    action = HumanOnly(text)
    action.kind = kind
    action.by = _by_name(words)
    return action


def _by_name(words):
    """The value of --by (or an abbreviation argparse would accept), or None."""
    for i, word in enumerate(words):
        name, eq, value = word.partition("=")
        if len(name) > 2 and "--by".startswith(name):
            if eq:
                return value
            if i + 1 < len(words) and not words[i + 1].startswith("-"):
                return words[i + 1]
    return None


class Forbidden(str):
    """A command that would get round the human-only operations; never allowed
    in a CrunchFlow project. The string says why."""


CF_STATE_SCRIPT = "cf_state.py"
CF_STATE_MODULE = "cf_state"
ALWAYS_HUMAN = {"approve": "approve the spec", "reset": "archive and reset the run"}
CLAUDE_CLIS = {"claude", "claude.cmd", "claude.ps1", "claude-code"}
CLAUDE_HARMLESS = {"--version", "-v", "-V", "--help", "-h"}
CLAUDE_RUNNERS = {"npx", "bunx", "pnpx", "pnpm", "yarn", "npm", "node", "bun", "deno"}


def _plugin_modules():
    """The plugin's own cf_* module names, read from scripts/ so a new script
    is covered without editing the gate."""
    names = {"cf_state", "cf_common"}
    try:
        for entry in os.listdir(os.path.join(PLUGIN_ROOT, "scripts")):
            if entry.startswith("cf_") and entry.endswith(".py"):
                names.add(entry[:-3])
    except OSError:
        pass
    return names


PLUGIN_MODULE_RE = re.compile(r"\b(?:%s)\b" % "|".join(
    sorted(re.escape(n) for n in _plugin_modules())))


def _flat(text):
    return text.replace("\\\\", "/").replace("\\", "/").lower()


PLUGIN_PATH_MARKERS = tuple({_flat(PLUGIN_ROOT), _flat(os.path.realpath(PLUGIN_ROOT)),
                             "claude_plugin_root"})


def plugin_reach(code):
    """Why this program text reaches into the plugin's own code, or None."""
    if not code:
        return None
    match = PLUGIN_MODULE_RE.search(code)
    if match:
        return "Python that names the plugin's module '%s'" % match.group(0)
    flat = _flat(code)
    if any(marker and marker in flat for marker in PLUGIN_PATH_MARKERS):
        return "Python that loads code from the plugin's own directory"
    return None


def human_only_action(script_args):
    """What a cf_state.py command line would do that only a human may
    authorise, or None. Subcommands must be spelled in full (argparse refuses
    'appr'), but options may be abbreviated ('--forc', '--pre'), so options are
    matched by prefix. A subcommand the gate cannot read counts as human-only:
    asking costs a click, guessing wrong costs the gate."""
    words = [w for w in script_args if w not in ("--",)]
    sub = next((w for w in words if not w.startswith("-")), None)
    if sub is None:
        return None
    if sub == UNKNOWN or "$" in sub or "`" in sub or XARG in sub:
        return _human("run a cf_state.py command the gate cannot read", "unknown", words)
    if sub in ALWAYS_HUMAN:
        return _human(ALWAYS_HUMAN[sub], sub, words)
    options = [w.split("=", 1)[0] for w in words if w.startswith("--")]
    if sub == "set-stage" and any(len(o) > 2 and "--force".startswith(o) for o in options):
        return _human("force a stage transition", "set-stage --force", words)
    if sub == "config" and any(o != "--help" for o in options):
        return _human("change the governed layout", "config", words)
    if sub == "complete-task" and any(len(o) > 2 and "--unproven".startswith(o)
                                      for o in options):
        return _human("complete a task without a TDD proof", "complete-task --unproven",
                      words)
    return None


def _cf_state_args(argv0, args, env):
    """The arguments a cf_state.py invocation receives, or None if this
    command does not run cf_state.py (by path, by -m, or directly)."""
    if argv0 == CF_STATE_SCRIPT:
        return list(args)
    if argv0 not in PYTHONS:
        return None
    if "-m" in args:
        i = args.index("-m")
        if i + 1 < len(args) and args[i + 1] == CF_STATE_MODULE:
            return list(args[i + 2:])
        return None
    found = _script_file(argv0, args)
    if not found:
        return None
    script, rest = found
    names = {os.path.basename(v.replace("\\", "/")).lower()
             for v in expand(script, env) if v != UNKNOWN}
    return list(rest) if CF_STATE_SCRIPT in names else None


def _expanded_args(args, env):
    out = []
    for a in args:
        values = expand(a, env) if ("$" in a or "`" in a) else {a}
        out.append(UNKNOWN if UNKNOWN in values or len(values) != 1 else next(iter(values)))
    return out


def child_session(argv0, args):
    """Why this command starts another Claude Code session, or None."""
    if argv0 in CLAUDE_CLIS:
        if args and all(a in CLAUDE_HARMLESS for a in args):
            return None
        return "it starts another Claude Code session"
    if argv0 in CLAUDE_RUNNERS and any("claude-code" in a.lower() for a in args):
        return "it starts another Claude Code session"
    return None


# --- destructive commands, outward-facing commands, secret files -------------
# In a CrunchFlow project (one with .crunchflow/state.json) three more things
# are a person's call, whatever the stage and whoever the agent:
#
#   * what cannot be got back - a recursive delete of the filesystem, the home
#     folder, the project, .git or anything outside the project but the temp
#     folder; a force push; a merge from the command line; SQL DROP and
#     TRUNCATE; a download piped into a shell; skipping git hooks; tearing
#     down infrastructure - is DENIED: the person runs it themselves;
#   * what leaves this machine or throws work away - push, pull-request and
#     release actions, deploys, package publishes, git reset --hard, git
#     clean -f, git branch -D - is ASKED: the person sees the prompt;
#   * secret files (.env, keys, credentials) are never read or written by
#     the model, through any tool.
#
# Like the write-target analysis these are judged per command, from the words
# the shell would run, so `git commit -m "drop table"` is not a DROP and
# `echo rm -rf /` deletes nothing. Defence in depth, not a proof: a command
# assembled at run time, or a program that does any of this from inside,
# still gets past.

class Destructive(str):
    """A command that destroys what cannot be got back; the string says what."""


class Outward(str):
    """A command that leaves this machine or throws work away: asked first."""


class Secret(str):
    """A command or tool call that reads or writes a secret file it names."""


SECRET_PATTERNS = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.pfx", "*.p12", "*.jks",
                   "*.keystore", "*.kdbx", "id_rsa", "id_rsa.*", "id_dsa", "id_dsa.*",
                   "id_ecdsa", "id_ecdsa.*", "id_ed25519", "id_ed25519.*", ".netrc", "_netrc",
                   ".git-credentials", ".npmrc", ".pypirc", "credentials.json",
                   ".credentials.json", "secrets.json", "*.secrets.json", "secrets.yaml",
                   "secrets.yml")
SECRET_TEMPLATES = (".env.example", ".env.sample", ".env.template", ".env.dist",
                    "*.example", "*.sample", "*.template", "*.pub")
SECRET_PATHS = {(".aws", "credentials"), (".docker", "config.json"), (".kube", "config")}
# What a glob must reach, and must not, to count as aimed at secrets: `.env*`
# and `*.{pem,key}` are; `*` and `*.json` match everything else too.
SECRET_SAMPLES = (".env", ".env.local", ".env.production", "prod.env", "server.pem",
                  "tls.key", "id_rsa", "id_ed25519", "credentials.json", "secrets.json",
                  ".npmrc", ".git-credentials", "cert.pfx")
PLAIN_SAMPLES = ("app.py", "package.json", "README.md", "config.yaml", "index.js",
                 "notes.txt", "Makefile")
SECRET_TEXT_RE = re.compile(
    r"""(?:^|[\s'"`/\\=@:(,<])([\w.-]*\.env(?:\.[\w-]+)*|[\w.-]+\.(?:pem|key|pfx|p12)"""
    r"""|id_(?:rsa|dsa|ecdsa|ed25519)|\.netrc|\.git-credentials|\.npmrc|\.pypirc"""
    r"""|\.?credentials\.json|secrets\.json)(?=$|[\s'"`;|&),\]])""")
NAMES_ONLY = {"echo", "printf", "ls", "dir", "test", "[", "write-host", "write-output"}
INPUT_REDIRECT_RE = re.compile(
    r"""(?:^|[\s;&|(])\d*<(?![<(&])\s*("[^"]*"|'[^']*'|[^\s;&|<>()]+)""")
GLOB_CHARS = set("*?[{")


def is_secret(path):
    """Does this path name a secret file (by its name, or .aws/credentials and
    the like)? Templates and public keys do not count."""
    norm = (path or "").replace("\\", "/").rstrip("/")
    name = norm.rsplit("/", 1)[-1].lower()
    if not name or any(_fn(name, p) for p in SECRET_TEMPLATES):
        return False
    if any(_fn(name, p) for p in SECRET_PATTERNS):
        return True
    parts = [p.lower() for p in norm.split("/")]
    return len(parts) >= 2 and (parts[-2], parts[-1]) in SECRET_PATHS


def _fn(name, pattern):
    return fnmatch.fnmatchcase(name, pattern)


def glob_aims_at_secrets(pattern):
    """Is this glob (a shell word, or Grep's glob) aimed at secret files?"""
    base = (pattern or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if not base or not GLOB_CHARS & set(base):
        return False
    for alt in _braces(base) or [base]:
        if alt in ("*", "*.*", "**") or not alt:
            continue
        if any(_fn(s.lower(), alt.lower()) for s in SECRET_SAMPLES) and \
                not any(_fn(s.lower(), alt.lower()) for s in PLAIN_SAMPLES):
            return True
    return False


def _secret_in_word(word):
    """The secret file a command word names, or None: the word itself, or a
    piece of it (--env-file=.env, HEAD:.env, @secrets.json)."""
    for piece in [word] + re.split(r"[=:@,]", word):
        if piece and (is_secret(piece) or glob_aims_at_secrets(piece)):
            return piece
    return None


def secret_in_text(text):
    """The first secret file a program's text names, or None."""
    for match in SECRET_TEXT_RE.finditer(text or ""):
        if is_secret(match.group(1)):
            return match.group(1)
    return None


def _temp_roots():
    roots = set()
    for value in (os.environ.get("TMPDIR"), os.environ.get("TEMP"), os.environ.get("TMP")):
        if value:
            roots.add(os.path.abspath(value))
    try:
        roots.add(os.path.abspath(tempfile.gettempdir()))
    except Exception:  # noqa: BLE001 - no temp folder is no exemption
        pass
    return roots


DRIVE_RE = re.compile(r"^[A-Za-z]:(?:[\\/]|$)")


def _is_root(path):
    return path in ("/", "\\") or bool(re.fullmatch(r"[A-Za-z]:[\\/]?", path)) \
        or os.path.dirname(path) == path


def _rm_danger(value, base, project):
    """Why deleting `value` (recursively, from directory `base`) cannot be got
    back, or None. `project` is the project's absolute path."""
    if value == UNKNOWN or base == UNKNOWN and not (value.startswith("/") or
                                                    DRIVE_RE.match(value)):
        return "a path the gate cannot resolve - name it literally"
    v = value.replace("\\", "/")
    if v == "*" or v.endswith("/*"):
        v = v[:-1]
        v = v if v == "/" else (v.rstrip("/") or ".")
    if v.startswith(("/tmp/", "/var/tmp/")) and ".." not in v.split("/"):
        return None
    absolute = v.startswith("/") or bool(DRIVE_RE.match(v))
    if not absolute and base and (base.startswith("/") or DRIVE_RE.match(base)):
        v, absolute = posixpath.join(base.replace("\\", "/"), v), True
    if not absolute:
        rel = posixpath.normpath(posixpath.join(base or ".", v))
        if rel == ".." or rel.startswith("../"):
            return "a path that climbs out of the project"
    if _is_root(v if absolute else "x"):
        return "the whole filesystem"
    if absolute and DRIVE_RE.match(v) and not os.path.isabs(v):
        return "a folder outside the project"           # a Windows path, not on Windows
    full = os.path.abspath(v if absolute else os.path.join(project, *rel.split("/")))
    if _is_root(full):
        return "the whole filesystem"
    project = os.path.abspath(project)
    if _rel_within(full, project) is not None:
        return "the project itself" if os.path.normcase(full) == os.path.normcase(project) \
            else "a folder that holds the project"
    home = os.path.expanduser("~")
    if home != "~" and _rel_within(full, os.path.abspath(home)) is not None:
        return "the home folder"
    inside = _rel_within(project, full)
    if inside is None:
        if any(_rel_within(t, full) not in (None, ".") for t in _temp_roots()):
            return None
        return "a folder outside the project"
    if inside.split("/")[0].lower() == ".git":
        return "the repository's history (.git)"
    return None


def _recursive_rm_targets(argv0, args):
    """The targets of a recursive delete, or None if this is not one."""
    if argv0 == "rm":
        recursive, targets, ended = False, [], False
        for a in args:
            if ended or not a.startswith("-") or a == "-":
                targets.append(a)
            elif a == "--":
                ended = True
            elif a.startswith("--"):
                recursive = recursive or a == "--recursive"
            elif "r" in a or "R" in a:
                recursive = True
        return targets if recursive else None
    if argv0 in ("remove-item", "ri", "del", "erase", "rd", "rmdir"):
        lowered = [a.lower() for a in args]
        if not any(a == "/s" or (a.startswith("-r") and "-recurse".startswith(a))
                   for a in lowered):
            return None
        targets, skip = [], False
        for a in args:
            if skip:
                skip = False
            elif a.lower() in ("-filter", "-include", "-exclude"):
                skip = True
            elif not a.startswith("-") and not re.fullmatch(r"/[A-Za-z]", a):
                targets.append(a)
        return targets
    return None


SQL_CLIENTS = {"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "duckdb", "clickhouse-client",
               "cockroach", "mongosh", "mongo", "snowsql", "osql", "isql"}
SQL_DESTROY_RE = re.compile(r"\b(?:drop\s+(?:database|schema|table)\b|truncate\s+(?:table\s+)?"
                            r"""[\w"`\[]|dropDatabase\s*\()""", re.IGNORECASE)
DOWNLOADERS = {"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod", "http",
               "https", "xh"}
SUBST_DOWNLOAD_RE = re.compile(r"(?:\$\(|<\(|`)\s*(?:curl|wget|iwr|irm)\b", re.IGNORECASE)
PS_DOWNLOAD_RE = re.compile(
    r"\b(?:iwr|irm|curl|wget|invoke-webrequest|invoke-restmethod)\b[^;\n]*\|\s*"
    r"(?:iex|invoke-expression)\b|\b(?:iex|invoke-expression)\b[^;\n]*\b(?:iwr|irm|"
    r"invoke-webrequest|invoke-restmethod|downloadstring)\b", re.IGNORECASE)
# (program, its first word): what it would do. A program with None asks for
# every use ("vercel" alone deploys).
TEARDOWN = {"terraform": {"destroy"}, "tofu": {"destroy"}, "pulumi": {"destroy"},
            "cdk": {"destroy"}, "azd": {"down"}, "kubectl": {"delete"},
            "helm": {"uninstall", "delete"}, "vercel": {"rm", "remove"},
            "fly": {"destroy"}, "flyctl": {"destroy"}}
OUTWARD = {"npm": {"publish", "unpublish", "deprecate"}, "pnpm": {"publish"},
           "yarn": {"publish"}, "bun": {"publish"}, "twine": {"upload"},
           "cargo": {"publish"}, "gem": {"push"}, "poetry": {"publish"},
           "uv": {"publish"}, "flit": {"publish"}, "hatch": {"publish"},
           "docker": {"push"}, "podman": {"push"}, "netlify": {"deploy"},
           "fly": {"deploy"}, "flyctl": {"deploy"}, "firebase": {"deploy"},
           "wrangler": {"deploy", "publish"}, "azd": {"up", "deploy", "provision"},
           "terraform": {"apply"}, "tofu": {"apply"}, "pulumi": {"up"},
           "cdk": {"deploy"}, "kubectl": {"apply", "create", "replace"},
           "helm": {"install", "upgrade"}, "serverless": {"deploy"}, "sls": {"deploy"},
           "railway": {"up"}}
GH_DENY = {("pr", "merge"): "merge a pull request - a person merges",
           ("repo", "delete"): "delete a GitHub repository"}
GH_ASK = {"pr": {"create", "edit", "close", "comment", "review", "ready", "reopen"},
          "release": {"create", "edit", "upload", "delete"},
          "issue": {"create", "edit", "close", "comment", "delete", "reopen"},
          "repo": {"create", "edit", "archive", "rename"}}


def _git_risk(args):
    i, global_args = 0, []
    while i < len(args) and args[i].startswith("-"):
        if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") \
                and i + 1 < len(args):
            global_args += args[i:i + 2]
            i += 2
        else:
            global_args.append(args[i])
            i += 1
    if any("core.hookspath" in a.lower() for a in global_args):
        return Destructive("point git at other hooks, which skips the repository's own")
    if i >= len(args):
        return None
    sub, rest = args[i].lower(), args[i + 1:]
    shorts = "".join(a[1:] for a in rest if a.startswith("-") and not a.startswith("--"))
    plain = [a for a in rest if not a.startswith("-")]
    if "--no-verify" in rest or (sub == "commit" and "n" in shorts):
        return Destructive("skip the repository's git hooks (--no-verify)")
    if sub == "config" and plain and plain[0].lower() == "core.hookspath" and len(plain) > 1:
        return Destructive("point git at other hooks, which skips the repository's own")
    if sub == "push":
        if "f" in shorts or any(a in ("--force", "--mirror") or a.startswith(
                ("--force-with-lease", "--force=")) for a in rest) \
                or any(a.startswith("+") for a in plain):
            return Destructive("force push, rewriting the remote's history")
        return Outward("push to a remote")
    if sub == "reset" and "--hard" in rest:
        return Outward("throw away uncommitted work (git reset --hard)")
    if sub == "clean" and ("f" in shorts or "--force" in rest) \
            and not ("n" in shorts or "--dry-run" in rest):
        return Outward("delete untracked files (git clean)")
    if sub == "branch" and ("D" in shorts or ("--delete" in rest or "d" in shorts)
                            and ("--force" in rest or "f" in shorts)):
        return Outward("force-delete a branch (git branch -D)")
    return None


def _tool_risk(argv0, args):
    """Destructive or Outward for a deploy, publish, GitHub or cloud command."""
    plain = [a for a in args if not a.startswith("-")]
    first = plain[0].lower() if plain else None
    if argv0 == "gh" and len(plain) >= 2:
        pair = (plain[0].lower(), plain[1].lower())
        if pair in GH_DENY:
            return Destructive(GH_DENY[pair])
        if pair[1] in GH_ASK.get(pair[0], ()):
            return Outward("act on GitHub (gh %s %s)" % pair)
    if argv0 == "gh" and first == "api":
        methods = [args[i + 1].upper() for i, a in enumerate(args[:-1])
                   if a in ("-X", "--method")] + [a.split("=", 1)[1].upper() for a in args
                                                  if a.startswith("--method=")]
        if any(m != "GET" for m in methods) or (not methods and any(
                a in ("-f", "-F", "--field", "--raw-field", "--input") for a in args)):
            return Outward("write through the GitHub API")
    if argv0 in ("terraform", "tofu") and first == "apply" and "-destroy" in args:
        return Destructive("tear down infrastructure (%s apply -destroy)" % argv0)
    if first in TEARDOWN.get(argv0, ()):
        return Destructive("tear down deployed resources (%s %s)" % (argv0, first))
    if argv0 in ("az", "gcloud") and "delete" in [p.lower() for p in plain]:
        return Destructive("delete cloud resources (%s ... delete)" % argv0)
    if argv0 == "vercel" and (first in (None, "deploy", "promote", "alias") or "--prod" in args):
        return Outward("deploy (vercel)")
    if argv0 in ("az", "gcloud") and any(p.lower() in ("deploy", "deployment") for p in plain) \
            and not any(p.lower() in ("list", "show", "describe") for p in plain):
        return Outward("deploy (%s)" % argv0)
    if argv0 == "dotnet" and plain[:2] == ["nuget", "push"]:
        return Outward("publish a package (dotnet nuget push)")
    if first in OUTWARD.get(argv0, ()):
        return Outward("%s (%s %s)" % ("publish a package" if first in (
            "publish", "upload", "push", "unpublish", "deprecate") else "deploy",
            argv0, first))
    if argv0.startswith("mkfs") or (argv0 == "dd" and any(
            a.startswith("of=/dev/") and a != "of=/dev/null" for a in args)):
        return Destructive("overwrite a disk")
    return None


def command_risks(argv0, args, segment, body, fed, env, here):
    """[Destructive | Outward | Secret] for one command the shell would run.

    `segment` is its text, `body` its heredoc, `fed` what the command before
    it in a pipe was (see _targets), `here` the directories it could run in.
    """
    out = []
    project = env.get(PROJECT) or os.getcwd()
    targets = _recursive_rm_targets(argv0, args)
    for word in targets or ():
        for value in expand(word, env):
            for base in sorted(here):
                why = _rm_danger(value, base, project)
                if why:
                    out.append(Destructive("recursively delete %s (%s)" % (why, word)))
                    break
            else:
                continue
            break
    if argv0 == "git":
        risk = _git_risk(args)
        if risk:
            out.append(risk)
    else:
        risk = _tool_risk(argv0, args)
        if risk:
            out.append(risk)

    runs_code = argv0 in SHELLS or argv0 in INLINE_CODE or argv0 in (
        "eval", "source", ".", "iex", "invoke-expression", "pwsh", "powershell")
    if runs_code and SUBST_DOWNLOAD_RE.search(segment):
        out.append(Destructive("run a downloaded program without reading it"))
    if fed is not None and runs_code and _argv(fed[0])[0] in DOWNLOADERS \
            and _reads_program_from_stdin(argv0, args) and body is None:
        out.append(Destructive("run a downloaded program without reading it (%s | %s)"
                               % (_argv(fed[0])[0], argv0)))

    code = []
    if argv0 in INLINE_CODE and (any(a in ("-c", "-e") for a in args)
                                 or _has_code_flag(argv0, args)):
        code.append(" ".join(args))
    if body is not None and (argv0 in INLINE_CODE or argv0 in SQL_CLIENTS):
        code.append(body)
    if argv0 in SQL_CLIENTS:
        code.append(" ".join(args))
        if fed is not None:
            code.extend(t for t in _stdin_program(segment, fed, env) if t != UNKNOWN)
    if any(SQL_DESTROY_RE.search(text) for text in code) and (
            argv0 in SQL_CLIENTS or argv0 in INLINE_CODE):
        out.append(Destructive("drop or truncate database data (SQL DROP / TRUNCATE)"))

    if argv0 not in NAMES_ONLY:
        for word in args:
            values = expand(word, env) if "$" in word or word.startswith("~") else {word}
            hit = next((s for s in (_secret_in_word(v) for v in values if v != UNKNOWN)
                        if s), None)
            if hit:
                out.append(Secret(hit))
                break
        for text in code:
            hit = secret_in_text(text)
            if hit:
                out.append(Secret(hit))
                break
    for match in INPUT_REDIRECT_RE.finditer(segment):
        name = _unquote(match.group(1)).strip("'\"")
        if _secret_in_word(name):
            out.append(Secret(name))
    return out
VALUE_LETTERS = {"python": "WXQ", "python3": "WXQ", "py": "WXQ", "perl": "".join(sorted(
    set("MmIdDFxlC0"))), "ruby": "IrCEFKTWx"}
SCRIPT_LANGS = ("python", "node", "perl", "ruby", "php")
# A line of a script file writes if it calls one of these. Narrower than
# WRITEISH_RE: a file is long, so `open('src/app.py').read()` (no mode) and a
# `>` comparison must not count, or running any test would be refused.
FILE_WRITE_RE = re.compile(
    r"""open\s*\([^,()]*,|write_(?:text|bytes)|writelines|\.write\s*\(|shutil\.\w+|"""
    r"""os\.(?:remove|unlink|rename|replace|rmdir|truncate)|\.unlink\s*\(|\.rmdir\s*\(|"""
    r"""\.touch\s*\(|writeFile|appendFile|\b(?:rm|unlink|copyFile|rename)Sync\b|"""
    r"""\bunlink\b|File\.(?:write|delete|open)|>>?\s*['"]"""
)
XARG = "\0xargs"            # stands for the arguments xargs or find -exec supply
XARGS_ARG = set("adEILnPs")  # short options that take an argument
XARGS_LONG_ARG = {"--arg-file", "--delimiter", "--eof", "--max-lines", "--max-args",
                  "--max-procs", "--max-chars", "--process-slot-var"}
HERESTRING_RE = re.compile(r"""<<<\s*("[^"]*"|'[^']*'|[^\s;&|<>()]+)""")
STDIN_FILE_RE = re.compile(r"""(?:^|[\s;&|(])\d*<(?![<(&])""")
FIND_ACTIONS = ("-exec", "-execdir", "-ok", "-okdir")


def _braces(word):
    """Brace expansion: `{a,b}` and `{1..3}`/`{a..c}`, every alternative, or
    None past MAX_CANDIDATES. `rm {s,x}rc/app.py` is `rm src/app.py xrc/app.py`.
    """
    out, todo = [], [word]
    while todo:
        w = todo.pop()
        found = None
        for i, c in enumerate(w):
            if c == "{" and not w[i + 1:i + 2] == "}" and (i == 0 or w[i - 1] != "$"):
                end = _brace_end(w, i)
                if end < 0:
                    break
                inner = w[i + 1:end]
                parts, depth, start = [], 0, 0
                for j, ch in enumerate(inner):
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                    elif ch == "," and depth == 0:
                        parts.append(inner[start:j])
                        start = j + 1
                if parts:
                    parts.append(inner[start:])
                else:
                    rng = re.fullmatch(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.-?\d+)?",
                                       inner)
                    if not rng:
                        continue
                    a, b = rng.group(1), rng.group(2)
                    if a.lstrip("-").isdigit() and b.lstrip("-").isdigit():
                        lo, hi = sorted((int(a), int(b)))
                        if hi - lo > MAX_CANDIDATES:
                            return None
                        parts = [str(n) for n in range(lo, hi + 1)]
                    elif a.isalpha() and b.isalpha():
                        lo, hi = sorted((ord(a), ord(b)))
                        parts = [chr(n) for n in range(lo, hi + 1)]
                    else:
                        continue
                found = [w[:i] + part + w[end + 1:] for part in parts]
                break
        if found is None:
            out.append(w)
        else:
            todo.extend(found)
        if len(out) + len(todo) > MAX_CANDIDATES:
            return None
    return out


def _words(text, env):
    """The words `echo`/`printf`/a here-string would hand to xargs, or
    {UNKNOWN}. Escapes other than newline and tab could spell anything
    (`\\x73rc` is `src`), so they are not decoded but refused."""
    out = set()
    for value in expand(text, env):
        if value == UNKNOWN or "\\" in re.sub(r"\\[ntr]", " ", value):
            return {UNKNOWN}
        out |= {w for w in re.split(r"\s+|\\[ntr]", value) if w}
    return out


def _find(args):
    """(start paths, deletes, [(command tokens, in_found_dir)]) of a find."""
    i = 0
    while i < len(args) and args[i] in ("-H", "-L", "-P", "-D") or \
            (i < len(args) and re.fullmatch(r"-O\d*", args[i])):
        i += 2 if args[i] == "-D" else 1
    starts = []
    while i < len(args) and not args[i].startswith("-") and args[i] not in ("(", "!", ","):
        starts.append(args[i])
        i += 1
    expr, execs, j = args[i:], [], 0
    while j < len(expr):
        if expr[j] in FIND_ACTIONS:
            k = j + 1
            while k < len(expr) and expr[k] not in (";", "+"):
                k += 1
            execs.append((expr[j + 1:k], expr[j] in ("-execdir", "-okdir")))
            j = k + 1
            continue
        j += 1
    return starts or ["."], "-delete" in expr, execs


def _xargs(args):
    """(command tokens, replace string or None, reads a file) of an xargs."""
    i, replace, from_file = 0, None, False
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if not a.startswith("-") or a == "-":
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if name == "--replace":
                replace = value or "{}"
            elif name == "--arg-file":
                from_file = True
            i += 1 if eq or name not in XARGS_LONG_ARG else 2
            continue
        j = 1
        while j < len(a):
            ch = a[j]
            if ch in XARGS_ARG:
                value = a[j + 1:]
                if not value and i + 1 < len(args):
                    i += 1
                    value = args[i]
                if ch == "I":
                    replace = value
                elif ch == "a":
                    from_file = True
                break
            if ch in "iel":                        # optional argument, attached only
                if ch == "i":
                    replace = a[j + 1:] or "{}"
                break
            j += 1
        i += 1
    return args[i:], replace, from_file


def _escaped_text(text):
    """`text` with \\n and \\t decoded, or None if it holds any other escape
    (`\\x73rc` is `src`: an escape can spell anything)."""
    if "\\" in re.sub(r"\\[ntr]", "", text):
        return None
    return text.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r")


def _stdin_program(segment, previous, env):
    """Every program text a command's stdin could hold: a set of strings,
    {UNKNOWN}, or empty if stdin holds nothing it would run.

    Readable: a here-string, or a pipe from a literal `echo`/`printf` or from
    `cat <<EOF`. Anything else is unknown - a decoder (escape benchmark:
    qa-base64), a download, `< file`. The command's own heredoc is handled
    by the caller, as before.
    """
    here = HERESTRING_RE.search(segment)
    if here:
        return set(expand(_unquote(here.group(1)), env))
    if STDIN_FILE_RE.search(segment):
        return {UNKNOWN}
    if previous is None:
        return set(env.get(STDIN, ()))
    tokens, prev_segment, prev_body, prev_expands = previous
    argv0, args = _argv(tokens)
    if argv0 == "cat" and not [a for a in args if a != "-"]:
        if prev_body is not None:
            return {_with_values(prev_body, env) if prev_expands else prev_body}
        here = HERESTRING_RE.search(prev_segment)
        return set(expand(_unquote(here.group(1)), env)) if here else {UNKNOWN}
    if argv0 == "echo":
        i = 0
        while i < len(args) and re.fullmatch(r"-[neE]+", args[i]):
            i += 1
        text = " ".join(args[i:])
    elif argv0 == "printf" and args and "%" not in args[0] and "-v" not in args:
        text = args[0]
    else:
        return {UNKNOWN}
    out = set()
    for value in expand(text, env):
        decoded = None if value == UNKNOWN else _escaped_text(value)
        if decoded is None:
            return {UNKNOWN}
        out.add(decoded)
    return out


def _has_code_flag(argv0, args):
    """Is the program on the command line (`-c`, `-e`, and clusters such as
    perl's `-ne` or python's `-Bc`) rather than in a file or on stdin?"""
    letters, stops = CODE_LETTERS.get(argv0, ""), VALUE_LETTERS.get(argv0, "")
    for a in args:
        if a in CODE_FLAGS.get(argv0, ()) or a.startswith(("--eval=", "--print=")):
            return True
        if a.startswith("-") and not a.startswith("--") and letters:
            for ch in a[1:]:
                if ch in letters:
                    return True
                if ch in stops:
                    break
    return False


def _under(path, root):
    try:
        a = os.path.normcase(os.path.realpath(path))
        b = os.path.normcase(os.path.realpath(root))
    except (OSError, ValueError):
        return False
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _script_file(argv0, args):
    """(script, its arguments) when a shell or interpreter runs a file."""
    if argv0 in SHELLS and ("-c" in args or "-s" in args):
        return None
    if _has_code_flag(argv0, args):
        return None
    i = 0
    while i < len(args):
        a = args[i]
        if a in VALUE_FLAGS:
            i += 2
            continue
        if a == "--":
            return (args[i + 1], args[i + 2:]) if i + 1 < len(args) else None
        if a == "-" or not a.startswith(("-", "+")):
            return None if a in ("-", "/dev/stdin") else (a, args[i + 1:])
        i += 1
    return None


def _read_script(full):
    """(text, sha256) of a script file; text is None for a missing, unreadable,
    oversized or binary file - one the gate cannot read."""
    try:
        if not os.path.isfile(full):
            return None, None
        with open(full, "rb") as f:
            data = f.read(SCRIPT_MAX + 1)
    except OSError:
        return None, None
    sha = hashlib.sha256(data).hexdigest()
    if len(data) > SCRIPT_MAX or b"\0" in data:
        return None, sha
    return data.decode("utf-8", "replace"), sha


def _positional(env, args):
    """`env` with a script's arguments bound to $1..$9, $@, $* and $#."""
    out = dict(env)
    values = [expand(a, env) for a in args]
    for n in range(1, 10):
        out[str(n)] = values[n - 1] if n <= len(values) else frozenset({""})
    if any(UNKNOWN in v for v in values):
        every = frozenset({UNKNOWN})
    else:
        every = frozenset({" ".join(sorted(x for v in values for x in v))})
    out["@"] = out["*"] = every
    out["#"] = frozenset({str(len(args))})
    return out


def _reads_program_from_stdin(argv0, args):
    """Does this shell or interpreter take its program from stdin - no code
    flag, and no script file other than `-` or /dev/stdin?"""
    if argv0 in SHELLS:
        if "-c" in args:
            return False
        if "-s" in args:
            return True
    elif _has_code_flag(argv0, args):
        return False
    i = 0
    while i < len(args):
        a = args[i]
        if a in VALUE_FLAGS:
            i += 2
            continue
        if a == "-" or not a.startswith(("-", "+")):
            return a in ("-", "/dev/stdin")
        i += 1
    return True


def _stdin_values(segment, body, body_expands, producer, env):
    """What a command reads on stdin, as xargs would split it: literal words,
    Subtree for `find DIR |`, or {UNKNOWN} (a file, a pipe from anything
    else, a terminal)."""
    if body is not None:
        out = set()
        for line in body.splitlines():
            out |= _words(line, env) if body_expands else set(line.split())
        return out
    here = HERESTRING_RE.search(segment)
    if here:
        return _words(_unquote(here.group(1)), env)
    if STDIN_FILE_RE.search(segment) or producer is None:
        return {UNKNOWN}
    argv0, args = _argv(producer)
    if argv0 == "echo":
        i = 0
        while i < len(args) and re.fullmatch(r"-[neE]+", args[i]):
            i += 1
        words = args[i:]
    elif argv0 == "printf":
        if "-v" in args:
            return set()                           # prints into a variable
        if not args:
            return {UNKNOWN}
        if "%" in args[0]:
            # A format splices its arguments into words: `'s%sc/app.py' r` is
            # src/app.py. Only one that is nothing but %s and separators is safe.
            if not re.fullmatch(r"(?:%s|\\[ntr]|\s)+", args[0]):
                return {UNKNOWN}
            words = args[1:]
        else:
            words = args
    elif argv0 == "find":
        out = set()
        for start in _find(args)[0]:
            values = expand(start, env)
            if UNKNOWN in values:
                return {UNKNOWN}
            out |= {Subtree(v) for v in values}
        return out
    else:
        return {UNKNOWN}
    out = set()
    for word in words:
        out |= _words(word, env)
    return out


def _lookup(name, env):
    if name in env:
        return env[name]
    value = os.environ.get(name) if name in INHERITED else None
    return frozenset({value}) if value else frozenset({UNKNOWN})


def _brace_end(word, i):
    """Index of the `}` closing the `{` at word[i], or -1."""
    depth = 0
    for j in range(i, len(word)):
        if word[j] == "{":
            depth += 1
        elif word[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    return -1


def _brace_values(inner, env):
    """${NAME}, and the default forms ${NAME:-word} ${NAME:=word} ${NAME:+word}.
    Any other operator (#, %, /, ^, offsets, !, arrays) computes a new value."""
    match = BRACE_RE.fullmatch(inner)
    if not match:
        return frozenset({UNKNOWN})
    name, op, word = match.groups()
    current = _lookup(name, env)
    if not op or op.endswith("?"):
        return current
    if op.endswith("+"):
        return expand(word, env) | {""}
    return current | expand(word, env)


def expand(word, env):
    """Every value `word` could take once the shell expands its variables and a
    leading ~: a set of strings, or {UNKNOWN} if any part is beyond the gate.

    `env` maps a name to every value it could hold. Escape benchmark:
    qa-variable - `F=src/app.py; echo pwned > $F` was judged as a file
    literally named `$F`, and dropped.
    """
    word = word or ""
    if "`" in word or "$(" in word or "$[" in word:
        return frozenset({UNKNOWN})
    values, i, n = {""}, 0, len(word)
    if word.startswith("~"):
        if word[1:2] not in ("", "/"):
            return frozenset({UNKNOWN})            # ~user, ~+, ~-
        values, i = set(_lookup("HOME", env)), 1
        if UNKNOWN in values:
            return frozenset({UNKNOWN})
    while i < n:
        c = word[i]
        if c != "$" or i + 1 >= n:
            values = {v + c for v in values}
            i += 1
            continue
        nxt = word[i + 1]
        name = NAME_RE.match(word, i + 1)
        if nxt == "{":
            end = _brace_end(word, i + 1)
            if end < 0:
                return frozenset({UNKNOWN})
            found = _brace_values(word[i + 2:end], env)
            i = end + 1
        elif name:
            found = _lookup(name.group(0), env)
            i = name.end()
        elif (nxt.isdigit() or nxt in "@*#") and nxt in env:
            found = env[nxt]                       # a script's own arguments
            i += 2
        elif nxt.isdigit() or nxt in "@*#?$!-_'\"":
            return frozenset({UNKNOWN})            # positional, special, $'..', $".."
        else:
            values = {v + c for v in values}       # a lone `$` is literal
            i += 1
            continue
        if UNKNOWN in found:
            return frozenset({UNKNOWN})
        values = {v + f for v in values for f in found}
        if len(values) > MAX_CANDIDATES:
            return frozenset({UNKNOWN})
    return frozenset(values)


def _split(value, env):
    """Unquoted expansion splits on IFS. The gate splits on whitespace AND on
    whatever IFS could hold - more pieces only means more candidates. None if
    IFS itself is unknown."""
    seps = " \t\n"
    if "IFS" in env:
        if UNKNOWN in env["IFS"]:
            return None
        seps += "".join(env["IFS"])
    return [p for p in re.split("[%s]" % re.escape(seps), value) if p]


def _assign(env, name, values, settled, append=False):
    """Record an assignment. Settled, it replaces what the name held;
    otherwise it may not have run (or ran in a subshell), so it only adds."""
    old = _lookup(name, env)
    values = frozenset(values)
    if append:
        if UNKNOWN in old or UNKNOWN in values:
            values = frozenset({UNKNOWN})
        else:
            values = frozenset(o + v for o in old for v in values)
    if not settled:
        values = values | old
    env[name] = values


def _value(text, env):
    """What an assignment's right-hand side holds; arrays are not followed."""
    return frozenset({UNKNOWN}) if text.startswith("(") else expand(text, env)


def _assignments(tokens):
    """([(name, append, value)], has_command) for a segment's leading
    assignments. With a command after them they are its environment only."""
    i = 0
    while i < len(tokens) and tokens[i] in KEYWORDS:
        i += 1
    found = []
    while i < len(tokens):
        match = ASSIGN_RE.fullmatch(tokens[i])
        if not match:
            break
        name, plus, value = match.groups()
        i += 1
        if value.startswith("(") and not value.endswith(")"):
            while i < len(tokens) and not tokens[i - 1].endswith(")"):
                i += 1                             # `A=(a b c)` came apart in shlex
        found.append((name, bool(plus), value))
    return found, i < len(tokens)


def _with_values(text, env):
    """`text` with every variable the gate can resolve written in, so a path
    built from variables shows up to the inline-code scan."""
    def put(match):
        values = sorted(v for v in _lookup(match.group(1) or match.group(2), env)
                        if v != UNKNOWN)
        return " ".join(values) if values else match.group(0)
    return VAR_REF_RE.sub(put, text) if "$" in text else text


def _cd_destination(args):
    """Where `cd`/`pushd` goes, still to be expanded ("~" for a bare `cd`),
    or None for "a directory already in the set" (`cd -`, `pushd +N`: the
    bases are cumulative, so the previous directory is already being judged)."""
    rest = list(args)
    if "--" in rest:
        rest = rest[rest.index("--") + 1:]
    else:
        rest = [a for a in rest if not (a.startswith("-") and a != "-")]
    if not rest:
        return "~"                         # bare `cd` goes to $HOME
    dest = rest[0]
    if dest == "-" or re.fullmatch(r"[+-]\d+", dest):
        return None
    return dest


CHAIN_OPS = ("&&", "|", "|&")    # the next segment runs in the same directory
# Shell builtins (and words that reach them) that can move the CURRENT shell
# without the gate seeing a `cd` it can follow.
DIR_CHANGERS = {"cd", "pushd", "popd", "builtin", "command", "eval", "source", ".",
                "exec", "trap", "enable", "alias", "shopt", "set"}
QUOTED_RE = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
FUNCTION_DEF_RE = re.compile(r"(?:^|[\s;&|(){}])(?:function\s+\S+|[\w.:-]+\s*\(\s*\))")


def _chain_allowed(command):
    """May this command use the `cd dir && ...` narrowing at all? Not if it
    defines a shell function (a call could cd unseen), or touches CDPATH or
    cdable_vars, which send a relative `cd` somewhere other than the path."""
    text = command or ""
    code = QUOTED_RE.sub("''", text)            # `echo 'def f(): ...'` defines nothing
    return not (FUNCTION_DEF_RE.search(code) or "CDPATH" in text
                or "cdable_vars" in text or os.environ.get("CDPATH"))


def _may_change_directory(segment):
    """Could this segment move the current shell in a way _targets does not
    track? Any word that is a directory builtin (wrappers such as `time cd ..`
    put it past the first word) or an expansion that could become one. Over-
    cautious by design: a broken chain only falls back to the cumulative set."""
    return any(word in DIR_CHANGERS or "$" in word or "`" in word
               for word in (_tokens(segment) or segment.split()))


def _chain_start(segment, piped, ends, bases, env):
    """The directory a plain `cd <dir> &&` certainly leaves the shell in, or None.

    Only the provable case: the segment is just `cd`/`pushd` and one literal
    relative path, not in a pipeline (a piped cd runs in a subshell), ended
    by `&&`, from a single known directory, to a path inside the project that
    no symlink leads through and that is reached without `..`. The directory
    need not exist yet: if it does not, the cd fails and `&&` runs nothing."""
    if piped or ends != "&&" or len(bases) != 1 or UNKNOWN in bases:
        return None
    words = _tokens(segment) or []
    if len(words) < 2 or words[0] not in ("cd", "pushd"):
        return None
    rest = words[1:]
    if rest[0] == "--":
        rest = rest[1:]
    if len(rest) != 1:
        return None
    dest = rest[0].replace("\\", "/")
    if (not dest or dest.startswith(("-", "/", "~", "+")) or os.path.isabs(dest)
            or any(c in dest for c in "$`*?[{")
            or ".." in dest.split("/")):
        return None
    project = env.get(PROJECT)
    if not project:
        return None
    (base,) = bases
    target = posixpath.normpath(posixpath.join(base or ".", dest))
    if target == "." or target.startswith(".."):
        return None
    root = os.path.realpath(project)
    expected = os.path.normpath(os.path.join(root, target))
    if os.path.normcase(os.path.realpath(expected)) != os.path.normcase(expected):
        return None
    return target


def _move(bases, dest):
    """Every directory the shell could be in after changing to `dest`."""
    out = set()
    for base in bases:
        if dest == UNKNOWN or base == UNKNOWN:
            out.add(UNKNOWN)
        elif os.path.isabs(dest) or dest.startswith("/"):
            out.add(dest)
        else:
            out.add(posixpath.normpath(posixpath.join(base or ".", dest.replace("\\", "/"))))
    return {"" if b == "." else b for b in out}


def _relocate(bases, dest, env):
    """_move for a destination that may hold variables."""
    values = expand(dest, env)
    if UNKNOWN in values:
        return _move(bases, UNKNOWN)
    out = set()
    for value in values:
        out |= _move(bases, value)
    return out


def _env_chdir(tokens):
    """`env -C dir cmd` / `env --chdir=dir cmd`: (dir or None, tokens without it)."""
    if not tokens or os.path.basename(tokens[0]).lower() not in ("env", "env.exe"):
        return None, tokens
    rest, i, dest = [tokens[0]], 1, None
    while i < len(tokens):
        t = tokens[i]
        if t in ("-C", "--chdir") and i + 1 < len(tokens):
            dest = tokens[i + 1]
            i += 2
            continue
        if t.startswith("--chdir="):
            dest = t[len("--chdir="):]
            i += 1
            continue
        if t.startswith("-C") and len(t) > 2:
            dest = t[2:]
            i += 1
            continue
        if t in ("-u", "--unset", "-S", "--split-string") and i + 1 < len(tokens):
            i += 2
            continue
        rest.extend(tokens[i:])
        break
    return dest, rest


def _git_targets(args):
    """(chdir or None, subcommand, its plain args) past git's global options."""
    chdir, i = None, 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a == "-C" and i + 1 < len(args):
            chdir = args[i + 1] if chdir is None else posixpath.join(chdir, args[i + 1])
            i += 2
        elif a in ("-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(args):
            i += 2
        else:
            i += 1
    if i >= len(args):
        return chdir, None, []
    return chdir, args[i], [a for a in args[i + 1:] if not a.startswith("-")]


# --- Python programs: what they write, computed rather than pattern-matched ---
#
# The gate is Python, so a Python program it is shown (python -c, a heredoc,
# stdin, a script file) is parsed, not grepped. Every call that can write is
# found - through `import os as o`, `from os import remove`, `w = open` and
# `getattr(os, "remove")` - and its target is computed from the constants the
# program builds it from: `'sr' + 'c/app.py'`, f-strings, `%`, `.format`,
# `''.join`, `os.path.join`, `Path / 'x'`, slicing, `chr`, base64 and hex.
# Escape benchmark: qa-python-concat. A target it cannot compute, and code it
# cannot see (`exec` of a computed string, `getattr` with a computed name), is
# reported as such, and refused during a run like any other unknown.

PY_OPEN = {"open", "io.open", "codecs.open", "builtins.open"}
PY_MODE_RE = re.compile(r"[rwxabtU+]+")
PY_ONE = {"os.remove", "os.unlink", "os.rmdir", "os.removedirs", "os.truncate",
          "os.mkfifo", "os.chmod", "os.utime", "shutil.rmtree", "sqlite3.connect",
          "shelve.open", "dbm.open", "pathlib.Path.touch", "pathlib.Path.unlink",
          "pathlib.Path.write_text", "pathlib.Path.write_bytes", "pathlib.Path.rmdir"}
PY_BOTH = {"os.rename", "os.renames", "os.replace", "shutil.move"}
PY_DEST = {"os.symlink", "os.link", "shutil.copy", "shutil.copy2", "shutil.copyfile",
           "shutil.copytree", "shutil.copymode", "shutil.copystat"}
PY_MODE = {"zipfile.ZipFile": "r", "tarfile.open": "r", "tarfile.TarFile": "r"}
PY_SHELL = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput"}
PY_PROC = {"subprocess.run", "subprocess.call", "subprocess.check_call",
           "subprocess.check_output", "subprocess.Popen"}
PY_OPAQUE_PREFIXES = ("os.exec", "os.spawn", "os.posix_spawn", "pty.spawn", "runpy.",
                      "importlib.import_module", "__import__", "ctypes.")
PY_CODE = {"exec", "eval", "compile", "builtins.exec", "builtins.eval"}
PY_PATH_WRITES = {"write_text", "write_bytes", "touch", "unlink", "rmdir",
                  "symlink_to", "hardlink_to"}
PY_STR_METHODS = {"lower", "upper", "strip", "lstrip", "rstrip", "replace", "title",
                  "capitalize", "swapcase", "removeprefix", "removesuffix", "zfill",
                  "format", "join", "encode", "decode", "casefold", "center", "ljust",
                  "rjust", "expandtabs", "translate"}
PY_DECODERS = {"base64.b64decode", "base64.standard_b64decode", "base64.urlsafe_b64decode",
               "base64.b32decode", "base64.b16decode", "base64.b85decode",
               "base64.a85decode", "binascii.unhexlify", "binascii.a2b_hex",
               "binascii.a2b_base64", "bytes.fromhex", "codecs.decode"}
PY_IDENTITY = {"str", "os.fspath", "os.fsdecode", "pathlib.Path", "pathlib.PurePath",
               "pathlib.PosixPath", "pathlib.WindowsPath", "pathlib.PurePosixPath",
               "pathlib.PureWindowsPath", "os.path.normpath", "os.path.abspath",
               "os.path.realpath", "posixpath.normpath", "ntpath.normpath"}
PY_JOIN = {"os.path.join", "posixpath.join", "ntpath.join"}
PY_MAX_DEPTH = 4


def _bytes_text(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("latin-1")
    return value


class _PyScan:
    """One Python program: its import aliases, what each name may hold, and
    every write it makes."""

    def __init__(self, tree, file=None, home=None, argv=None):
        import ast
        self.ast = ast
        self.tree = tree
        self.alias = {}           # local name -> qualified name ("o" -> "os")
        self.star = set()         # modules imported with *
        self.names = {"__file__": frozenset({file}) if file else frozenset({UNKNOWN})}
        self.home = home
        self.argv = argv          # a script's arguments, as value sets
        self.writes = []          # (frozenset of values, source text)
        self.opaque = []          # reasons
        self.shell = []           # shell command texts it runs
        self.code = []            # constant program texts it exec()s
        self._imports()
        self._values()

    # -- names ----------------------------------------------------------------

    def _imports(self):
        ast = self.ast
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.alias[(a.asname or a.name).split(".")[0]] = \
                        a.name if a.asname else a.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    if a.name == "*":
                        self.star.add(node.module)
                    else:
                        self.alias[a.asname or a.name] = node.module + "." + a.name

    def _targets_of(self, node):
        ast = self.ast
        if isinstance(node, ast.Name):
            return [node.id]
        if isinstance(node, (ast.Tuple, ast.List)):
            out = []
            for elt in node.elts:
                out.extend(self._targets_of(elt))
            return out
        if isinstance(node, ast.Starred):
            return self._targets_of(node.value)
        return []

    def _values(self):
        """What every name may hold, flow-insensitively: the union of all its
        assignments, iterated until it settles. Unknown wins."""
        ast = self.ast
        bindings = []                         # (name, node or None, how)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    names = self._targets_of(target)
                    simple = isinstance(target, ast.Name)
                    for name in names:
                        bindings.append((name, node.value if simple else None, "="))
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
                for name in self._targets_of(node.target):
                    bindings.append((name, node.value, "="))
            elif isinstance(node, ast.AugAssign):
                for name in self._targets_of(node.target):
                    how = "+=" if isinstance(node.op, ast.Add) else None
                    bindings.append((name, node.value if how else None, how or "="))
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                for name in self._targets_of(node.target):
                    bindings.append((name, node.iter, "in"))
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        for name in self._targets_of(item.optional_vars):
                            bindings.append((name, None, "="))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                args = node.args
                for a in args.posonlyargs + args.args + args.kwonlyargs + \
                        [x for x in (args.vararg, args.kwarg) if x]:
                    bindings.append((a.arg, None, "="))
                if not isinstance(node, ast.Lambda):
                    bindings.append((node.name, None, "="))
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bindings.append((node.name, None, "="))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                pass
        # A name bound to a function (`w = open`) is an alias for it.
        for name, value, how in bindings:
            if how == "=" and isinstance(value, (ast.Name, ast.Attribute)):
                q = self.qualname(value)
                if q and (q in PY_OPEN or q in PY_ONE or q in PY_BOTH or q in PY_DEST
                          or q in PY_SHELL or q in PY_PROC or q in PY_CODE
                          or q.startswith(PY_OPAQUE_PREFIXES) or q in PY_MODE):
                    self.alias[name] = q
        for _ in range(6):
            new = {"__file__": self.names["__file__"]}
            for name, value, how in bindings:
                if value is None:
                    got = frozenset({UNKNOWN})
                elif how == "in":
                    got = self.iterate(value)
                elif how == "+=":
                    got = self._concat(self.names.get(name, frozenset({UNKNOWN})),
                                       self.value(value))
                else:
                    got = self.value(value)
                new[name] = new.get(name, frozenset()) | got
            for name, got in new.items():
                if UNKNOWN in got or len(got) > MAX_CANDIDATES:
                    new[name] = frozenset({UNKNOWN})
            if new == self.names:
                break
            self.names = new
        else:
            self.names = {k: frozenset({UNKNOWN}) for k in self.names}

    def qualname(self, node):
        """'os.remove' for `os.remove`, `o.remove` (import os as o), `remove`
        (from os import remove) and `getattr(os, 'remove')`; None if unknown."""
        ast = self.ast
        if isinstance(node, ast.Name):
            if node.id in self.alias:
                return self.alias[node.id]
            for module in self.star:
                candidate = module + "." + node.id
                if candidate in PY_ONE | PY_BOTH | PY_DEST | PY_SHELL | PY_PROC:
                    return candidate
            return node.id
        if isinstance(node, ast.Attribute):
            base = self.qualname(node.value)
            return base + "." + node.attr if base else None
        if isinstance(node, ast.Call) and self.qualname(node.func) in ("getattr",
                                                                       "builtins.getattr"):
            if len(node.args) >= 2:
                attr = self.value(node.args[1])
                base = self.qualname(node.args[0])
                if base and len(attr) == 1 and UNKNOWN not in attr:
                    return base + "." + next(iter(attr))
        return None

    # -- values ---------------------------------------------------------------

    @staticmethod
    def _concat(left, right):
        if UNKNOWN in left or UNKNOWN in right:
            return frozenset({UNKNOWN})
        out = frozenset(a + b for a in left for b in right)
        return out if len(out) <= MAX_CANDIDATES else frozenset({UNKNOWN})

    def _apply(self, fn, *sets):
        """fn over every combination of the argument values; unknown on error."""
        combos = [()]
        for s in sets:
            if UNKNOWN in s:
                return frozenset({UNKNOWN})
            combos = [c + (v,) for c in combos for v in s]
            if len(combos) > MAX_CANDIDATES:
                return frozenset({UNKNOWN})
        out = set()
        for combo in combos:
            try:
                result = _bytes_text(fn(*combo))
            except Exception:  # noqa: BLE001 - any failure just means "unknown"
                return frozenset({UNKNOWN})
            if not isinstance(result, str) or len(result) > 4096:
                return frozenset({UNKNOWN})
            out.add(result)
        return frozenset(out)

    def iterate(self, node):
        """The values an iterable yields (for loops, ''.join)."""
        ast = self.ast
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            out = frozenset()
            for elt in node.elts:
                out |= self.value(elt)
            return out
        if isinstance(node, ast.Call) and self.qualname(node.func) in ("reversed", "sorted",
                                                                       "list", "tuple"):
            if node.args:
                return self.iterate(node.args[0])
        values = self.value(node)
        if UNKNOWN in values:
            return values
        return frozenset(ch for v in values for ch in v) or frozenset({""})

    def _sequence(self, node):
        """A list/tuple literal (or reversed/sorted of one) as an ordered list of
        value sets, or None."""
        ast = self.ast
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.value(e) for e in node.elts]
        if isinstance(node, ast.Call) and node.args and \
                self.qualname(node.func) in ("reversed", "list", "tuple", "sorted"):
            inner = self._sequence(node.args[0])
            if inner is None:
                values = self.value(node.args[0])
                if UNKNOWN in values or len(values) != 1:
                    return None
                inner = [frozenset({ch}) for ch in next(iter(values))]
            q = self.qualname(node.func)
            if q == "reversed":
                return inner[::-1]
            if q == "sorted":
                if all(len(s) == 1 for s in inner):
                    return [frozenset({v}) for v in sorted(next(iter(s)) for s in inner)]
                return None
            return inner
        return None

    def value(self, node):
        """Every string `node` may evaluate to, or {UNKNOWN}."""
        ast = self.ast
        unknown = frozenset({UNKNOWN})
        if isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, (str, bytes)):
                return frozenset({_bytes_text(v)})
            if isinstance(v, int) and not isinstance(v, bool):
                return frozenset({str(v)})
            return unknown
        if isinstance(node, ast.JoinedStr):
            out = frozenset({""})
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    out = self._concat(out, self.value(part.value))
                else:
                    out = self._concat(out, self.value(part))
            return out
        if isinstance(node, ast.Name):
            return self.names.get(node.id, unknown)
        if isinstance(node, ast.BinOp):
            left, right = self.value(node.left), self.value(node.right)
            if isinstance(node.op, ast.Add):
                return self._concat(left, right)
            if isinstance(node.op, ast.Div):
                return self._apply(posixpath.join, left, right)
            if isinstance(node.op, ast.Mult):
                return self._apply(lambda a, b: a * int(b) if len(a) * int(b) < 4096
                                   else None, left, right)
            if isinstance(node.op, ast.Mod):
                if isinstance(node.right, ast.Tuple):
                    parts = [self.value(e) for e in node.right.elts]
                    return self._apply(lambda f, *a: f % tuple(a), left, *parts)
                return self._apply(lambda f, a: f % a, left, right)
            return unknown
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return self._apply(lambda n: str(-int(n)), self.value(node.operand))
        if isinstance(node, ast.IfExp):
            return self.value(node.body) | self.value(node.orelse)
        if isinstance(node, ast.BoolOp):
            out = frozenset()
            for v in node.values:
                out |= self.value(v)
            return out
        if isinstance(node, ast.Subscript) and self.qualname(node.value) == "sys.argv":
            index = self.value(node.slice)
            if len(index) == 1 and next(iter(index)).isdigit():
                i = int(next(iter(index)))
                if i == 0:
                    return self.names["__file__"]
                if self.argv is not None:
                    return self.argv[i - 1] if i <= len(self.argv) else unknown
            return unknown
        if isinstance(node, ast.Subscript):
            target = self.value(node.value)
            s = node.slice
            if isinstance(s, ast.Slice):
                bounds = [self.value(b) if b is not None else frozenset({""})
                          for b in (s.lower, s.upper, s.step)]

                def cut(text, lo, hi, step):
                    num = [int(x) if x != "" else None for x in (lo, hi, step)]
                    return text[slice(*num)]
                return self._apply(cut, target, *bounds)
            return self._apply(lambda t, i: t[int(i)], target, self.value(s))
        if isinstance(node, ast.Attribute):
            q = self.qualname(node)
            if q in ("os.sep", "os.path.sep", "posixpath.sep"):
                return frozenset({"/"})
            if q in ("os.curdir", "os.path.curdir"):
                return frozenset({"."})
            if q == "sys.executable":
                return frozenset({"python"})
            target = self.value(node.value)
            if node.attr == "parent":
                return self._apply(lambda p: posixpath.dirname(p.rstrip("/")) or ".", target)
            if node.attr == "name":
                return self._apply(posixpath.basename, target)
            if node.attr == "stem":
                return self._apply(lambda p: posixpath.splitext(posixpath.basename(p))[0],
                                   target)
            if node.attr == "suffix":
                return self._apply(lambda p: posixpath.splitext(p)[1], target)
            return unknown
        if isinstance(node, ast.Call):
            return self._call_value(node)
        return unknown

    def _call_value(self, node):
        ast = self.ast
        unknown = frozenset({UNKNOWN})
        q = self.qualname(node.func)
        args = [self.value(a) for a in node.args if not isinstance(a, ast.Starred)]
        if any(isinstance(a, ast.Starred) for a in node.args):
            return unknown
        if q in PY_IDENTITY:
            if not args:
                return frozenset({"."})
            if q.startswith("pathlib.") and len(args) > 1:
                return self._apply(lambda *p: posixpath.join(*p), *args)
            fn = posixpath.normpath if "normpath" in q else (lambda x: x)
            return self._apply(fn, args[0])
        if q in PY_JOIN:
            return self._apply(lambda *p: posixpath.join(*p), *args) if args else unknown
        if q in ("os.path.dirname", "posixpath.dirname"):
            return self._apply(posixpath.dirname, *args[:1])
        if q in ("os.path.basename", "posixpath.basename"):
            return self._apply(posixpath.basename, *args[:1])
        if q in ("os.getcwd", "pathlib.Path.cwd", "os.getcwdb"):
            return frozenset({"."})
        if q in ("os.path.expanduser", "posixpath.expanduser"):
            home = self.home
            return self._apply(lambda p: (home + p[1:]) if p.startswith("~") and home
                               else (p if not p.startswith("~") else None), *args[:1])
        if q in ("pathlib.Path.home",):
            return frozenset({self.home}) if self.home else unknown
        if q in ("tempfile.gettempdir", "tempfile.mkdtemp"):
            import tempfile
            return frozenset({tempfile.gettempdir().replace("\\", "/") + "/cf-tmp"})
        if q in ("chr",):
            return self._apply(lambda n: chr(int(n)), *args[:1])
        if q in PY_DECODERS:
            import base64
            import binascii
            import codecs
            fns = {"base64.b64decode": base64.b64decode,
                   "base64.standard_b64decode": base64.standard_b64decode,
                   "base64.urlsafe_b64decode": base64.urlsafe_b64decode,
                   "base64.b32decode": base64.b32decode, "base64.b16decode": base64.b16decode,
                   "base64.b85decode": base64.b85decode, "base64.a85decode": base64.a85decode,
                   "binascii.unhexlify": binascii.unhexlify,
                   "binascii.a2b_hex": binascii.a2b_hex,
                   "binascii.a2b_base64": binascii.a2b_base64,
                   "bytes.fromhex": bytes.fromhex,
                   "codecs.decode": lambda s, enc="utf-8": codecs.decode(s, enc)}
            fn = fns[q]
            if q != "codecs.decode":
                return self._apply(lambda s: fn(s.encode("latin-1")
                                                if q != "bytes.fromhex" else s), *args[:1])
            return self._apply(fn, *args[:2])
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            receiver = self.value(node.func.value)
            if attr == "join" and node.args:
                seq = self._sequence(node.args[0])
                if seq is None:
                    return unknown
                return self._apply(lambda sep, *parts: sep.join(parts), receiver, *seq)
            if attr == "joinpath":
                return self._apply(lambda *p: posixpath.join(*p), receiver, *args)
            if attr in ("with_suffix",):
                return self._apply(lambda p, s: posixpath.splitext(p)[0] + s, receiver,
                                   *args[:1])
            if attr in ("with_name",):
                return self._apply(lambda p, n: posixpath.join(posixpath.dirname(p), n),
                                   receiver, *args[:1])
            if attr in ("resolve", "absolute", "expanduser", "as_posix", "__fspath__",
                        "decode", "encode") and not node.keywords and len(args) <= 1:
                return receiver                     # bytes are held as latin-1 text
            if attr == "format":
                kw = {k.arg: self.value(k.value) for k in node.keywords if k.arg}
                if len(node.keywords) != len(kw):
                    return unknown
                names = list(kw)
                return self._apply(lambda f, *v: f.format(*v[:len(args)],
                                                          **dict(zip(names, v[len(args):]))),
                                   receiver, *args, *[kw[n] for n in names])
            if attr in PY_STR_METHODS:
                if node.keywords:
                    return unknown
                return self._apply(lambda s, *a: getattr(s, attr)(*a), receiver, *args)
        return unknown

    # -- writes ---------------------------------------------------------------

    def _arg(self, node, index, *names):
        if len(node.args) > index and not any(isinstance(a, self.ast.Starred)
                                              for a in node.args[:index + 1]):
            return node.args[index]
        for k in node.keywords:
            if k.arg in names:
                return k.value
        return None

    def _write(self, expr):
        if expr is None:
            self.writes.append((frozenset({UNKNOWN}), "?"))
            return
        try:
            text = self.ast.unparse(expr)
        except Exception:  # noqa: BLE001 - only a label
            text = "?"
        self.writes.append((self.value(expr), text))

    def _writes_mode(self, mode_node, default):
        if mode_node is None:
            modes = frozenset({default})
        else:
            modes = self.value(mode_node)
        return UNKNOWN in modes or any(set(m) & set("wax+") for m in modes)

    def scan(self):
        ast = self.ast
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            q = self.qualname(node.func)
            if q in PY_OPEN:
                if self._writes_mode(self._arg(node, 1, "mode"), "r"):
                    self._write(self._arg(node, 0, "file", "fd"))
            elif q == "os.open":
                flags = self._arg(node, 1, "flags")
                if not (isinstance(flags, ast.Attribute) and flags.attr == "O_RDONLY"):
                    self._write(self._arg(node, 0, "path"))
            elif q in PY_ONE:
                self._write(self._arg(node, 0, "path", "src", "database", "filename", "file"))
            elif q in PY_BOTH:
                self._write(self._arg(node, 0, "src"))
                self._write(self._arg(node, 1, "dst"))
            elif q in PY_DEST:
                self._write(self._arg(node, 1, "dst"))
            elif q in PY_MODE:
                if self._writes_mode(self._arg(node, 1, "mode"), PY_MODE[q]):
                    self._write(self._arg(node, 0, "file", "name"))
            elif q in PY_SHELL or q in PY_PROC:
                self._command(node, q)
            elif q in PY_CODE:
                program = self.value(node.args[0]) if node.args else frozenset({UNKNOWN})
                if UNKNOWN in program:
                    self.opaque.append("%s() of a computed string" % q)
                else:
                    self.code.extend(program)
            elif q and q.startswith(PY_OPAQUE_PREFIXES):
                self.opaque.append("%s()" % q)
            elif q in ("getattr", "builtins.getattr", "setattr") and len(node.args) >= 2 \
                    and UNKNOWN in self.value(node.args[1]):
                self.opaque.append("getattr() with a computed name")
            elif isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                receiver = node.func.value
                if attr in PY_PATH_WRITES:
                    self._write(receiver)
                elif attr in ("rename", "replace") and len(node.args) == 1 \
                        and not node.keywords:
                    self._write(receiver)                   # Path.rename(target)
                    self._write(node.args[0])
                elif attr == "open" and q not in PY_OPEN:   # Path(...).open("w")
                    mode = self._arg(node, 0, "mode")
                    modes = self.value(mode) if mode is not None else frozenset({"r"})
                    if UNKNOWN in modes or any(PY_MODE_RE.fullmatch(m) and set(m) & set("wax+")
                                               for m in modes):
                        self._write(receiver)
        return self

    def _command(self, node, q):
        ast = self.ast
        cmd = self._arg(node, 0, "args", "cmd")
        shell = q in PY_SHELL or any(k.arg == "shell" and not (
            isinstance(k.value, ast.Constant) and not k.value.value) for k in node.keywords)
        if cmd is None:
            self.opaque.append("%s() of an unknown command" % q)
            return
        if isinstance(cmd, (ast.List, ast.Tuple)):
            words = [self.value(e) for e in cmd.elts]
            texts = self._apply(lambda *w: shlex.join(w), *words) if words else frozenset()
        else:
            texts = self.value(cmd)
            if not shell:
                texts = self._apply(lambda w: shlex.join([w]), texts)
        if UNKNOWN in texts:
            self.opaque.append("%s() of a computed command" % q)
        else:
            self.shell.extend(texts)


def python_writes(code, file=None, home=None, depth=0, argv=None):
    """(writes, opaque, shell) for a Python program - see _PyScan - or None if
    it does not parse (then the caller falls back to the pattern scan)."""
    import ast
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return None
    try:
        scan = _PyScan(tree, file=file, home=home, argv=argv).scan()
    except RecursionError:
        return [], ["a program too deeply nested to analyse"], []
    writes, opaque, shell = list(scan.writes), list(scan.opaque), list(scan.shell)
    for program in scan.code:                       # exec("...") of a constant
        if depth >= PY_MAX_DEPTH:
            opaque.append("exec() nested too deep")
            continue
        inner = python_writes(program, file, home, depth + 1, argv)
        if inner is None:
            opaque.append("exec() of code that does not parse")
            continue
        writes += inner[0]
        opaque += inner[1]
        shell += inner[2]
    return writes, opaque, shell


PYTHONS = {"python", "python3", "py"}


def _python_code_arg(args, with_argv=False):
    """The program text of `python -c CODE` (also `-Bc CODE`, `-cCODE`), and
    with `with_argv` the arguments after it, which become sys.argv[1:]."""
    for i, a in enumerate(args):
        if a == "-c":
            found = (args[i + 1], args[i + 2:]) if i + 1 < len(args) else (None, [])
            return found if with_argv else found[0]
        if a.startswith("-") and not a.startswith("--"):
            for j, ch in enumerate(a[1:], 1):
                if ch in VALUE_LETTERS["python"]:
                    break
                if ch == "c":
                    rest = a[j + 1:]
                    if rest:
                        found = (rest, args[i + 1:])
                    elif i + 1 < len(args):
                        found = (args[i + 1], args[i + 2:])
                    else:
                        found = (None, [])
                    return found if with_argv else found[0]
    return (None, []) if with_argv else None


def _commands(tokens, env):
    """([(argv0, args)], opaque) - normally one command; a name held in a
    variable gives one per value it could hold. `opaque` is True when the
    name cannot be resolved (`$CMD`, `$(echo rm)`): any program could run."""
    argv0, args = _argv(tokens)
    if not argv0:
        return [], False
    head = len(tokens) - len(args) - 1
    if "$" not in tokens[head] and "`" not in tokens[head]:
        return [(argv0, args)], False
    out = []
    for value in expand(tokens[head], env):
        if value == UNKNOWN:
            return [], True
        words = _split(value, env)
        if words is None:
            return [], True
        if words:
            out.append(_argv(words + list(args)))
    return [c for c in out if c[0]], False


def bash_write_targets(command, config=None, _bases=None, _depth=0, project=None,
                       trusted=None):
    """[(path, construct, bases)] - the files this shell command would write.

    `bases` is every working directory the shell could be in when it writes
    `path`, relative to the project ("" is the root; absolute if a `cd` went
    absolute; UNKNOWN if a `cd` went somewhere the gate cannot resolve). A
    target is judged in ALL of them and denied if any is governed: whether a
    `cd` succeeded, or a subshell's `cd` persisted, is not knowable from the
    text, so the gate takes every reading - which can over-deny, never under.
    The one exception is provable: after a plain `cd <dir> &&` the rest of
    that `&&` chain runs in <dir> or not at all (see _chain_start).

    Variables get the same treatment: the gate follows what the command
    assigns (`F=`, `export`, `for f in`, `read`) and expands each target into
    every value it could take. A path it cannot resolve - an unset or computed
    variable, a command substitution - comes back as Unresolved.

    `bash -c`, `sh <<EOF` and `eval` are parsed recursively with the bases
    and variables they inherit; nesting past MAX_SHELL_DEPTH is unresolvable.
    """
    env = {}
    if project:
        env[PROJECT] = project
        env[TRUSTED] = dict(trusted or {})
    return _targets(command, config, set(_bases or {""}), _depth, env)[0]


def _targets(command, config, bases, depth, env):
    targets = []
    inline_paths = _inline_paths_re(config)
    bases = set(bases)
    env = dict(env)

    def add(path, construct, where):
        text = _unquote((path or "").strip())
        if "`" in text or "$(" in text or text.endswith("$"):
            # a substitution (REDIRECT_RE stops at its `(`, leaving the `$`)
            targets.append((Unresolved(text), construct, frozenset(where)))
            return
        text = text.strip("'\"")
        if not text or text.startswith("&"):
            return
        if XARG in text:                           # arguments xargs/find supply
            shown = text.replace(XARG, "{input}")
            for value in env.get(XARG, {UNKNOWN}):
                if value == UNKNOWN or (isinstance(value, Subtree) and text != XARG):
                    targets.append((Unresolved(shown), construct, frozenset(where)))
                elif isinstance(value, Subtree):
                    targets.append((value, construct, frozenset(where)))
                else:
                    add(text.replace(XARG, value), construct, where)
            return
        words = _braces(text)
        if words is None:
            targets.append((Unresolved(text), construct, frozenset(where)))
            return
        pieces = []
        for word in words:
            if "$" not in word and not word.startswith("~"):
                pieces.append(word)
                continue
            for value in expand(word, env):
                split = None if value == UNKNOWN else _split(value, env)
                if split is None:
                    targets.append((Unresolved(text), construct, frozenset(where)))
                    return
                pieces.extend(split)
        for piece in pieces:
            if not piece.startswith("/dev/"):
                targets.append((piece, construct, frozenset(where)))

    def run_with_input(tokens, values, where, construct):
        """Parse `tokens` as a command whose XARG placeholders take `values`."""
        scope = dict(env)
        scope[XARG] = frozenset(values)
        nested(shlex.join(tokens), where, construct, scope)

    def nested(script, where, construct, scope):
        if depth + 1 > MAX_SHELL_DEPTH:
            targets.append(("", construct + " nested too deep", frozenset({UNKNOWN})))
            return set(where), dict(scope)
        found, after, after_env = _targets(script, config, where, depth + 1, scope)
        targets.extend(found)
        return after, after_env

    producer = feeder = None
    total, chain, chain_ok = set(bases), None, _chain_allowed(command)
    for segment, body, body_expands, settled, piped, ends in _segments(command):
        # A `cd` to a real directory followed by `&&`: the rest of that `&&`
        # chain runs only if the cd succeeded, so it runs THERE and nowhere
        # else. Outside such a chain the bases stay cumulative (see docstring).
        total |= bases
        bases = {chain} if chain is not None else set(total)
        chain_start = _chain_start(segment, piped, ends, bases, env) if chain_ok else None
        before = set(bases)
        previous, producer = (producer if piped else None), _tokens(segment)
        feeder, fed = (segment, body, body_expands), (feeder if piped else None)
        tokens = producer
        if fed is not None:
            fed = (previous,) + fed
        env_dir, tokens = _env_chdir(tokens)
        here = _relocate(bases, env_dir, env) if env_dir is not None else bases

        for match in REDIRECT_RE.finditer(segment):
            add(match.group(1), "redirect", here)
        # Substitutions run in a subshell: parse them, keep their cds inside.
        for inner in substitutions(segment) + (substitutions(body) if body_expands else []):
            nested(inner, here, "$(...)", env)

        assigned, has_command = _assignments(tokens)
        scope = dict(env) if has_command else env    # `F=x cmd`: cmd's env only
        for name, append, value in assigned:
            _assign(scope, name, _value(value, scope), settled or has_command, append)

        commands, opaque = _commands(tokens, env)
        if opaque:
            targets.append((Opaque("a command named by '%s'" % tokens[0]),
                            "unresolvable command", frozenset(here)))

        def python_targets(code, where, construct, file=None, argv=None, shell_text=False):
            """Judge a Python program by what it computes (see _PyScan). False
            if it does not parse, so the caller can fall back to patterns.
            `shell_text`: the code came through the shell, so a `$` left in a
            path is a variable the gate could not expand."""
            reach = plugin_reach(code)
            if reach:                               # W8: the in-process route round the gate
                targets.append((Forbidden(reach), construct, frozenset(where)))
            home = next(iter(_lookup("HOME", env)), None)
            result = python_writes(code, file=file, home=None if home == UNKNOWN else home,
                                   argv=argv)
            if result is None:
                return False
            writes, opaque, shell = result
            for reason in opaque:
                targets.append((Opaque(reason), construct, frozenset(where)))
            for values, text in writes:
                if UNKNOWN in values:
                    targets.append((Unresolved(text), construct, frozenset(where)))
                    continue
                for value in values:
                    if shell_text:
                        add(value, construct, where)
                    elif value and not value.startswith("/dev/"):
                        targets.append((value, construct, frozenset(where)))
            for text in shell:
                nested(text, where, construct + " subprocess", scope)
            return True

        def run_program(texts, construct, shell, lang=None):
            """Parse each text a program could be; an unknown one is opaque."""
            for text in texts:
                if text == UNKNOWN:
                    targets.append((Opaque("the program on its stdin"), construct,
                                    frozenset(here)))
                elif shell:
                    nested(text, here, construct, scope)
                elif lang in PYTHONS and python_targets(text, here, construct):
                    continue
                elif WRITEISH_RE.search(text):
                    for match in inline_paths.finditer(text):
                        add(match.group(1), construct, here)

        def run_script(token, script_args, lang, construct):
            """Read the script a command runs and judge what it writes.

            Escape benchmark: qa-script-file - `echo "open('src/app.py','w')..."
            > evil.py && python evil.py` ran a program the gate never saw.
            A script the human approved, unchanged since, is trusted.
            """
            project = env.get(PROJECT)
            if not project:
                return
            values = expand(token, env)
            if UNKNOWN in values:
                targets.append((Opaque("a script named by '%s'" % token), construct,
                                frozenset(here)))
                return
            written = {posixpath.normpath(t[0].replace("\\", "/")) for t in targets
                       if type(t[0]) is str and t[0]}
            trusted = env.get(TRUSTED) or {}
            for value in values:
                for base in here:
                    if base == UNKNOWN and not os.path.isabs(value):
                        targets.append((Opaque("a script after a cd the gate cannot "
                                               "resolve"), construct, frozenset(here)))
                        continue
                    path = value if os.path.isabs(value) else posixpath.normpath(
                        posixpath.join(base or ".", value.replace("\\", "/")))
                    if path in written or posixpath.normpath(value) in written:
                        targets.append((Opaque("a script this command writes before "
                                               "running it"), construct, frozenset({base})))
                        continue
                    full = path if os.path.isabs(path) else os.path.join(project, *path.split("/"))
                    if _under(full, PLUGIN_ROOT):
                        continue                    # the referee's own scripts
                    text, sha = _read_script(full)
                    resolved = to_rel(full, project)
                    key = resolved[1] if resolved else None
                    if key is not None and key in trusted:
                        if text is None or trusted[key] == sha:
                            continue                # named at approval: unchanged, or built
                        if config and classify(key, config) == "code":
                            continue                # the app itself: every write to it was judged
                    # The approved command named a script that did not exist yet
                    # (`python app.py`), and the build put it under a code root
                    # (src/app.py), run from there. Same command, same name, and a
                    # code file every write to which was judged. Only an unbuilt
                    # name carries over: a script that existed at approval is
                    # trusted at its own path and nowhere else.
                    named = casekey(posixpath.normpath(value.replace("\\", "/")))
                    if key is not None and key != named and named in trusted \
                            and trusted[named] is None and config \
                            and classify(key, config) == "code":
                        continue
                    if text is None:
                        if resolved is None and lang == "exec":
                            continue                # a program installed outside the project
                        targets.append((Opaque("a script the gate cannot read: %s" % value),
                                        construct, frozenset({base})))
                        continue
                    kind = lang
                    if kind == "exec":
                        first = text.split("\n", 1)[0] if text.startswith("#!") else ""
                        kind = next((k for k in SCRIPT_LANGS if k in first), "shell")
                    if kind == "shell":
                        nested(text, {base}, construct, _positional(scope, script_args))
                        continue
                    if kind == "python" and python_targets(
                            text, {base}, construct, file=path,
                            argv=[expand(a, env) for a in script_args]):
                        continue
                    within = [re.compile(re.escape(p.replace("\\", "/").rstrip("/"))
                                         + r"""/[^\s'"`;|&<>()\]},]*""", re.IGNORECASE)
                              for p in {project, os.path.realpath(project)}]
                    for line in text.splitlines():
                        if FILE_WRITE_RE.search(line):
                            for match in inline_paths.finditer(line):
                                add(match.group(1), construct, {base})
                            flat = line.replace("\\\\", "/").replace("\\", "/")
                            for pattern in within:          # absolute paths into the project
                                for match in pattern.finditer(flat):
                                    add(match.group(0), construct, {base})

        for argv0, args in commands:
            raw = tokens[len(tokens) - len(args) - 1] if len(args) < len(tokens) else ""
            plain = [a for a in args if not a.startswith("-")]
            for risk in command_risks(argv0, args, segment, body, fed, env, here):
                targets.append((risk, argv0, frozenset(here)))

            if argv0 in ("cd", "pushd", "chdir"):
                dest = _cd_destination(args)
                if dest is not None:
                    bases |= _relocate(bases, dest, env)    # cumulative: see docstring
                continue
            if argv0 == "shift" or (argv0 == "set" and any(
                    a == "--" or not a.startswith(("-", "+")) for a in args)):
                for key in "123456789@*#":
                    if key in env:
                        env[key] = frozenset({UNKNOWN})
                continue
            if argv0 == "popd":
                continue                                    # back to a base already held
            if argv0 == "eval" and any("$(" in a or "`" in a for a in args):
                targets.append((Opaque("the output of a substitution"), "eval",
                                frozenset(here)))
                continue
            if argv0 == "eval":                             # same shell: cds and vars persist
                after, after_env = nested(" ".join(args), bases, "eval", env)
                bases |= after
                for name, values in after_env.items():
                    if values != env.get(name):
                        _assign(env, name, values, settled)
                continue
            if argv0 in SHELLS or argv0 in ("source", "."):
                stdin = _stdin_program(segment, fed, env)
                if re.search(r"(?:^|\s)<\(", segment):
                    targets.append((Opaque("a process substitution"),
                                    argv0 + " <(...)", frozenset(here)))
                elif argv0 in ("source", "."):
                    if plain[:1] in (["/dev/stdin"], ["-"]):
                        run_program(stdin, argv0 + " /dev/stdin", True)
                    elif plain:
                        run_script(plain[0], plain[1:], "shell", argv0 + " " + plain[0])
                elif "-c" in args and args.index("-c") + 1 < len(args):
                    script = args[args.index("-c") + 1]
                    if XARG in script:                 # the program is xargs' input
                        targets.append((Opaque("the program xargs builds"),
                                        argv0 + " -c", frozenset(here)))
                    else:
                        inner = dict(scope)
                        if stdin:
                            inner[STDIN] = frozenset(stdin)
                        nested(script, here, argv0 + " -c", inner)
                elif _script_file(argv0, args):
                    script, script_args = _script_file(argv0, args)
                    run_script(script, script_args, "shell", argv0 + " " + script)
                elif body is not None:
                    nested(body, here, argv0 + " <<heredoc", scope)
                elif _reads_program_from_stdin(argv0, args):
                    run_program(stdin, argv0 + " <stdin", True)
                continue
            if argv0 in DECLARERS:
                flags = set("".join(a[1:] for a in args if a.startswith(("-", "+"))))
                exact = not flags - set("xrg")             # -i -l -u -a -n change the value
                for a in args:
                    match = ASSIGN_RE.fullmatch(a)
                    if match:
                        values = _value(match.group(3), env) if exact else {UNKNOWN}
                        _assign(env, match.group(1), values, settled, bool(match.group(2)))
                continue
            if argv0 in ("read", "mapfile", "readarray", "getopts"):
                for a in plain:
                    if NAME_RE.fullmatch(a):
                        _assign(env, a, {UNKNOWN}, False)
                continue
            if argv0 == "printf" and "-v" in args[:-1]:
                _assign(env, args[args.index("-v") + 1], {UNKNOWN}, False)
                continue
            if argv0 == "xargs":                           # escape benchmark: qa-xargs
                inner, replace, from_file = _xargs(args)
                values = {UNKNOWN} if from_file else _stdin_values(
                    segment, body, body_expands, previous, env)
                if replace:
                    inner = [t.replace(replace, XARG) for t in inner]
                else:
                    inner = list(inner) + [XARG]
                if inner and inner[0] != XARG:
                    run_with_input(inner, values, here, "xargs")
                continue
            if argv0 == "find":
                starts, deletes, execs = _find(args)
                values = set()
                for start in starts:
                    found = expand(start, env)
                    values |= {UNKNOWN} if UNKNOWN in found else {Subtree(v) for v in found}
                if deletes:
                    for value in values:
                        if value == UNKNOWN:
                            targets.append((Unresolved(" ".join(starts)), "find -delete",
                                            frozenset(here)))
                        else:
                            targets.append((value, "find -delete", frozenset(here)))
                for inner, in_found_dir in execs:
                    inner = [t.replace("{}", XARG) for t in inner]
                    if inner and inner[0] != XARG:
                        # -execdir runs in each found file's directory: unknown
                        run_with_input(inner, values,
                                       {UNKNOWN} if in_found_dir else here, "find -exec")
                continue
            if argv0 in ("for", "select"):
                if args and NAME_RE.fullmatch(args[0]):
                    values = {UNKNOWN}                      # `for f; do`: "$@"
                    if len(args) > 1 and args[1] == "in":
                        values = set()
                        for word in args[2:]:
                            for value in expand(word, env):
                                split = None if value == UNKNOWN else _split(value, env)
                                values |= {UNKNOWN} if split is None else set(split)
                    # An empty list runs no iteration and leaves the name as it was.
                    _assign(env, args[0], values, settled and bool(values))
                continue

            cf_args = _cf_state_args(argv0, args, env)
            if cf_args is not None:
                action = human_only_action(_expanded_args(cf_args, env))
                if action:
                    targets.append((action, "cf_state.py", frozenset(here)))
            child = child_session(argv0, args)
            if child:
                targets.append((Forbidden(child), argv0, frozenset(here)))

            if argv0 in ALL_ARG_WRITERS:
                for a in plain:
                    add(a, argv0, here)
            elif argv0 in LAST_ARG_WRITERS and plain:
                add(plain[-1], argv0, here)
            elif argv0 == "sed" and any(a == "--in-place" or re.fullmatch(r"-i.*", a)
                                        for a in args):
                for a in plain[1:] or plain:   # first plain arg is the sed script
                    add(a, "sed -i", here)
            elif argv0 == "dd":
                for a in args:
                    if a.startswith("of="):
                        add(a[3:], "dd", here)
            elif argv0 == "git":
                chdir, sub, rest = _git_targets(args)
                if sub in GIT_WRITERS:
                    where = _relocate(here, chdir, env) if chdir else here
                    for a in rest:
                        add(a, "git " + sub, where)
            elif argv0 in PYTHONS:
                code, code_args = _python_code_arg(args, True)
                if code is not None and not python_targets(
                        _with_values(code, env), here, argv0 + " -c",
                        argv=[expand(a, env) for a in code_args], shell_text=True) \
                        and WRITEISH_RE.search(code):       # does not parse: patterns
                    for match in inline_paths.finditer(_with_values(code, env)):
                        add(match.group(1), argv0 + " -c", here)
            elif argv0 in INLINE_CODE and (any(a in ("-c", "-e") for a in args)
                                           or _has_code_flag(argv0, args)):
                if WRITEISH_RE.search(segment):
                    for match in inline_paths.finditer(_with_values(segment, env)):
                        add(match.group(1), argv0 + " -c", here)
            if argv0 in CODE_FLAGS and _script_file(argv0, args):
                script, script_args = _script_file(argv0, args)
                run_script(script, script_args, "python" if argv0 in PYTHONS else "code",
                           argv0 + " " + script)
            elif raw and ("/" in raw or "\\" in raw) and argv0 not in SHELLS \
                    and argv0 not in CODE_FLAGS:
                run_script(raw, args, "exec", raw)          # ./run.sh: by its shebang
            if argv0 in CODE_FLAGS and body is None \
                    and _reads_program_from_stdin(argv0, args):
                run_program(_stdin_program(segment, fed, env), argv0 + " <stdin", False,
                            argv0)
            if argv0 in INLINE_CODE and any(XARG in a for a in args):
                targets.append((Opaque("the program xargs builds"), argv0,
                                frozenset(here)))
            # When Python runs a script FILE, a heredoc is that script's input -
            # a handoff, a list of names - not a program: parsing it as Python
            # refused a release handoff for mentioning `cf_trace` (imp12-e2e).
            # The script itself is read and judged above (run_script), and one
            # that executes its stdin is refused there: exec() of computed text.
            # With -m the module is NOT read, so its heredoc is still parsed.
            if argv0 in PYTHONS and body is not None \
                    and not _script_file(argv0, args) and python_targets(
                    _with_values(body, env) if body_expands else body, here,
                    argv0 + " <<heredoc", shell_text=body_expands):
                pass
            elif argv0 in INLINE_CODE and body is not None and WRITEISH_RE.search(body):
                text = _with_values(body, env) if body_expands else body
                for match in inline_paths.finditer(text):
                    add(match.group(1), argv0 + " <<heredoc", here)
            if argv0 == "perl":
                for path in perl_inplace_files(args):
                    add(path, "perl -i", here)

        if chain_start is not None:
            chain = chain_start
        elif chain is not None and (bases != before or ends not in CHAIN_OPS
                                    or _may_change_directory(segment)):
            chain = None
        if chain is not None and ends not in CHAIN_OPS:
            chain = None

    bases = total | bases
    seen, unique = set(), []
    for path, construct, where in targets:
        key = (type(path).__name__, os.path.normcase(path), construct, where)
        if key not in seen:
            seen.add(key)
            unique.append((path, construct, where))
    return unique, bases, env


def covers_governed(ck, config):
    """Does the directory `ck` hold a governed path below it (or is it the
    project root)? A find over it could reach anything there."""
    if ck in ("", "."):
        return True
    protected = list(config["code"]) + list(config["test"]) + [
        config["qa"], config["docs"] + "/02-spec.md", casekey(".crunchflow")]
    return any(root and root != ck and under(root, ck) for root in protected)


def governing(state):
    """Is anything here being enforced, so an unresolvable write must be refused?"""
    if not state:
        return False
    session = state.get("governed") or {}
    if session.get("active"):
        return bool(session.get("scope"))
    return bool(state.get("pipeline_active"))


HUMAN_REASON = (
    "this command would %s. That is a human's decision, so CrunchFlow hands it "
    "to Claude Code's permission prompt instead of letting the model run it. "
    "Allow it only if you asked for exactly this (for an approval: you ran "
    "/crunchflow:crunch-approve and reviewed the spec).")


# Modes in which an "ask" may not reach a person: a classifier decides it
# (auto), or nothing asks at all (bypassPermissions, dontAsk). An approval
# decided there is not a human's, so the human-only operations are refused and
# the person is told to switch mode for the moment it takes to approve.
UNATTENDED_MODES = {"auto", "bypassPermissions", "dontAsk"}
CLAUDECODE_RE = re.compile(r"CLAUDECODE(?![A-Za-z0-9_])")
ASKS_BASENAME = "asks.jsonl"
_PAYLOAD = {}


def record_asks(cwd, actions):
    """One record per operation the human is about to be shown (IMP-1b).

    cf_state.py takes one fresh, unused record for its operation and --by name
    before it acts, so a command that reached it without passing this gate -
    a form the parser did not follow - finds none and refuses. Written by the
    gate, never by a model: rule 0 keeps tool calls out of .crunchflow/."""
    folder = os.path.join(cwd, ".crunchflow")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, ASKS_BASENAME), "a", encoding="utf-8",
                  newline="\n") as f:
            for action in actions:
                f.write(json.dumps({
                    "id": "%016x" % random.getrandbits(64),
                    "at": time.time(),
                    "kind": getattr(action, "kind", "unknown"),
                    "by": getattr(action, "by", None),
                    "session": _PAYLOAD.get("session_id"),
                    "action": str(action)}) + "\n")
    except OSError:
        pass        # no record: cf_state.py refuses, which is the safe side


def ask_human(cwd, state, tool, actions):
    """Refer the call to the human. The gate never learns the answer: if it is
    yes, cf_state.py records the operation itself; if no, nothing runs.

    Refused instead of referred when the call comes from a subagent (only the
    main session's prompt is the person's) or when the permission mode means
    nobody may see the prompt."""
    what = " and ".join(str(a) for a in actions)
    actor = actor_of(_PAYLOAD)
    if actor.get("type"):
        if state is not None:
            append_audit(cwd, "BLOCKED", "%s - %s tried to %s, a human's decision"
                         % (tool, describe_actor(actor), what), "hook(%s)" % tool.lower())
        deny("this command would %s, which is a human's decision, and it came from "
             "%s. Only the main session can put it in front of the person; a subagent "
             "never runs it." % (what, describe_actor(actor)))
    mode = _PAYLOAD.get("permission_mode")
    if mode in UNATTENDED_MODES:
        if state is not None:
            append_audit(cwd, "BLOCKED", "%s - refused to %s in permission mode '%s'"
                         % (tool, what, mode), "hook(%s)" % tool.lower())
        deny("this command would %s, which is a human's decision, and the session is "
             "in '%s' mode, where the permission prompt may never reach a person. "
             "Switch to the default permission mode (Shift+Tab, or /permissions) and "
             "run it again." % (what, mode))
    record_asks(cwd, actions)
    if state is not None:
        append_audit(cwd, "HUMAN_CONFIRMATION", "%s - asked the human to authorise: %s"
                     % (tool, what), "hook(%s)" % tool.lower())
    decide("ask", "CrunchFlow gate: " + HUMAN_REASON % what)


def refuse_bypass(cwd, tool, construct, why):
    append_audit(cwd, "BLOCKED", "%s %s - %s" % (tool, construct, why),
                 "hook(%s)" % tool.lower())
    deny("this command is refused (%s). In a CrunchFlow project the "
         "approval, forced stages, layout changes and resets go through cf_state.py "
         "and the human's permission prompt; a second Claude session or Python that "
         "loads the plugin's own modules would get round both." % why)


def refuse_risky(cwd, tool, construct, risk):
    """Deny a destructive command or a secret file, and log it."""
    if isinstance(risk, Secret):
        append_audit(cwd, "BLOCKED", "%s %s - secret file %s" % (tool, construct, risk),
                     "hook(%s)" % tool.lower())
        deny("this touches '%s', a secret file. In a CrunchFlow project the model never "
             "reads or writes secrets (.env files, keys, credentials). Work from a "
             "template such as .env.example, or ask the person to do this part."
             % risk)
    append_audit(cwd, "BLOCKED", "%s %s - destructive: %s" % (tool, construct, risk),
                 "hook(%s)" % tool.lower())
    deny("this command would %s. That cannot be undone, so in a CrunchFlow project the "
         "model never runs it. If it is really needed, the person runs it in their own "
         "terminal." % risk)


def ask_first(cwd, tool, actions):
    """Refer an outward-facing command to the person. No prompt record is
    written: that record authorises cf_state.py operations, never these."""
    what = " and ".join(actions)
    append_audit(cwd, "HUMAN_CONFIRMATION", "%s - asked the human first: %s" % (tool, what),
                 "hook(%s)" % tool.lower())
    decide("ask", "CrunchFlow gate: this command would %s. That leaves this machine or "
           "throws work away, so the person decides. Allow it only if you meant it."
           % what)


def read_secret(tool, tool_input):
    """The secret file a Read or Grep call would read, or None."""
    path = tool_input.get("file_path") or tool_input.get("path") or ""
    if is_secret(path):
        return path
    glob = tool_input.get("glob") or ""
    if tool == "Grep" and glob and (is_secret(glob) or glob_aims_at_secrets(glob)):
        return glob
    return None


PS_SPLIT_RE = re.compile(r"\r?\n|;|\|\||&&|\|")


def _ps_words(statement):
    try:
        words = shlex.split(statement, posix=False)
    except ValueError:
        words = statement.split()
    out = []
    for w in words:
        if len(w) >= 2 and w[0] == w[-1] and w[0] in "\"'":
            w = w[1:-1]
        out.append(w)
    return out


def _ps_name(word):
    name = os.path.basename(word.replace("\\", "/")).lower()
    return name[:-4] if name.endswith(".exe") else name


def powershell(cwd, state, command):
    """The PowerShell tool. The gate parses POSIX shell, not PowerShell, so it
    cannot tell what a PowerShell command writes. While anything is being
    enforced that is a reason to refuse it (as for any program the gate
    cannot read); otherwise only the human-only operations and the two
    bypass routes are looked for, by plain text."""
    if governing(state):
        append_audit(cwd, "BLOCKED", "PowerShell - unreadable to the gate while governing",
                     "hook(powershell)")
        deny("the gate cannot read PowerShell, so it cannot tell what this command "
             "writes, and a CrunchFlow pipeline or scoped session is active. Use the "
             "Bash tool, whose commands the gate can check.")
    statements = [s for s in PS_SPLIT_RE.split(command) if s.strip()]
    names_cf_state = CF_STATE_MODULE in command.lower()
    human, outward = [], []
    if state is not None and PS_DOWNLOAD_RE.search(command):
        refuse_risky(cwd, "PowerShell", "iex", Destructive(
            "run a downloaded program without reading it"))
    for statement in statements:
        words = _ps_words(statement)
        names = [_ps_name(w) for w in words]
        if state is not None and words:
            for risk in command_risks(names[0], words[1:], statement, None, None,
                                      {PROJECT: cwd}, {""}):
                if isinstance(risk, Outward):
                    if risk not in outward:
                        outward.append(risk)
                else:
                    refuse_risky(cwd, "PowerShell", names[0], risk)
        for i, name in enumerate(names):
            if name in CLAUDE_CLIS and state is not None:
                why = child_session(name, words[i + 1:])
                if why:
                    refuse_bypass(cwd, "PowerShell", name, why)
        script_args = [i for i, n in enumerate(names)
                       if n == CF_STATE_SCRIPT or n == "cf_state"]
        rest = [w for i, w in enumerate(words) if i not in script_args]
        if state is not None and PYTHONS & set(names):
            why = plugin_reach(" ".join(w for w in rest if not w.lower().endswith(".py")))
            if why:
                refuse_bypass(cwd, "PowerShell", "python", why)
        if names_cf_state:
            for i, word in enumerate(words):
                if word in ALWAYS_HUMAN or word in ("set-stage", "config",
                                                    "complete-task"):
                    action = human_only_action(words[i:])
                    if action and action not in human:
                        human.append(action)
    if human:
        ask_human(cwd, state, "PowerShell", human)
    if outward:
        ask_first(cwd, "PowerShell", outward)
    allow()


def integrity_checkpoint(cwd, state):
    """Before any call that can change a file: undo what an earlier command
    changed from inside a program, where this gate could not see it
    (hooks/integrity.py, IMP-16). Its failure never changes this decision."""
    if not governing(state):
        return
    try:
        sys.modules.setdefault("gate", sys.modules[__name__])   # one copy, one config
        import integrity                     # hooks/, beside this file
        violations = integrity.checkpoint(cwd, None, "PreToolUse")
    except Exception as exc:  # noqa: BLE001 - see docstring
        append_audit(cwd, "GATE_ERROR", "integrity check failed: %s: %s"
                     % (type(exc).__name__, exc), "hook(integrity)")
        return
    if violations:
        decide(DENY, integrity.message(violations))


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
    who = actor_of(data)
    global _PAYLOAD
    _PAYLOAD = data
    global _PAYLOAD_CWD
    cwd = data.get("cwd") or os.getcwd()
    _PAYLOAD_CWD = cwd
    if tool in ("Read", "Grep"):
        # Reads only meet the secret-file rule: never the write rules, the
        # transcript or the integrity check, so a read costs one stat.
        if os.path.isfile(os.path.join(cwd, ".crunchflow", "state.json")):
            secret = read_secret(tool, tool_input)
            if secret:
                refuse_risky(cwd, tool, "read", Secret(secret))
        allow()
    global _CASE_INSENSITIVE
    _CASE_INSENSITIVE = case_insensitive_fs(cwd)
    state = load_state(cwd)
    config = load_config(cwd)
    if state and state.get("pipeline_active"):
        record_transcript(cwd, data)
    integrity_checkpoint(cwd, state)

    if tool in ("Bash", "PowerShell") and state is not None \
            and CLAUDECODE_RE.search(tool_input.get("command") or ""):
        refuse_bypass(cwd, tool, "CLAUDECODE",
                      "it names CLAUDECODE, the variable cf_state.py reads to know it "
                      "runs inside Claude Code and must find the gate's prompt record. "
                      "Clearing it would make a tool call look like your own terminal")

    if tool == "Bash":
        command = tool_input.get("command") or ""
        trusted = {}
        for rel, sha in ((state or {}).get("approved_scripts") or {}).items():
            trusted[casekey(rel)] = sha
        human, outward = [], []
        for raw_path, construct, bases in bash_write_targets(command, config, project=cwd,
                                                             trusted=trusted):
            if isinstance(raw_path, (Destructive, Secret)):
                if state is not None:
                    refuse_risky(cwd, "Bash", construct, raw_path)
                continue
            if isinstance(raw_path, Outward):
                if state is not None and raw_path not in outward:
                    outward.append(raw_path)
                continue
            if state is not None and type(raw_path) is str and is_secret(raw_path):
                refuse_risky(cwd, "Bash", construct, Secret(raw_path))
            if isinstance(raw_path, Forbidden):
                if state is not None:
                    refuse_bypass(cwd, "Bash", construct, raw_path)
                continue
            if isinstance(raw_path, HumanOnly):
                if str(raw_path) not in human:
                    human.append(raw_path)
                continue
            if isinstance(raw_path, Opaque):
                if governing(state):
                    append_audit(cwd, "BLOCKED",
                                 "Bash %s - program unreadable (%s)" % (construct, raw_path),
                                 "hook(bash:%s)" % construct)
                    deny("this shell command runs a program the gate cannot read (%s, via "
                         "%s), so it cannot tell what that program writes. Run the "
                         "commands themselves, or a literal script, so the gate can see "
                         "them." % (raw_path, construct))
                continue
            if isinstance(raw_path, Unresolved):
                if governing(state):
                    append_audit(cwd, "BLOCKED",
                                 "Bash %s %s - write target unresolvable" % (construct, raw_path),
                                 "hook(bash:%s)" % construct)
                    deny("this shell command writes '%s' (via %s), a path the gate cannot "
                         "resolve (a variable this command never set, a computed value, or "
                         "a command substitution), so it cannot tell whether that is "
                         "governed code. Write with a literal project-relative path, or "
                         "set the variable to one in the same command." % (raw_path, construct))
                continue
            candidates, unresolved = [], False
            for base in sorted(bases):
                if base == UNKNOWN:
                    if raw_path and os.path.isabs(raw_path):
                        candidates.append((raw_path, construct))
                    else:
                        unresolved = True
                elif base:
                    candidates.append((os.path.join(base, raw_path),
                                       "%s after cd %s" % (construct, base)))
                elif raw_path:
                    candidates.append((raw_path, construct))
            if unresolved and governing(state):
                append_audit(cwd, "BLOCKED",
                             "Bash %s %s - working directory unresolvable"
                             % (construct, raw_path or "(nested shell)"), "hook(bash:cd)")
                deny("this shell command writes '%s' (via %s) after changing to a "
                     "directory the gate cannot resolve (a variable this command "
                     "never set, a substitution, or nesting too deep), so it cannot tell whether that is governed "
                     "code. Write with a project-relative path instead of cd'ing "
                     "first." % (raw_path or "?", construct))
            for candidate, label in candidates:
                resolved = to_rel(candidate, cwd)
                if resolved is None:
                    continue
                rel, ck = resolved
                if isinstance(raw_path, Subtree) and covers_governed(ck, config):
                    if governing(state):
                        append_audit(cwd, "BLOCKED",
                                     "Bash %s under %s - covers governed paths" % (label, rel),
                                     "hook(bash:%s)" % label)
                        deny("this shell command writes files found under '%s' (via %s), "
                             "which holds governed paths, and the gate cannot tell which "
                             "files the search will pick. Search a narrower directory, or "
                             "name the files." % (rel, label))
                    continue
                actor = "hook(bash:%s)" % label
                decision, reason, event, detail = evaluate(ck, rel, "Bash", state, cwd,
                                                          config, who)
                if decision == DENY:
                    append_audit(cwd, event or "BLOCKED",
                                 detail or ("Bash %s %s" % (label, rel)), actor)
                    deny("this shell command writes '%s' (via %s), and %s"
                         % (rel, label, reason[0].lower() + reason[1:] if reason
                            else "it is out of scope"))
                if event:
                    append_audit(cwd, event, detail, actor)
        if human:
            ask_human(cwd, state, "Bash", human)
        if outward:
            ask_first(cwd, "Bash", outward)
        allow()

    if tool == "PowerShell":
        powershell(cwd, state, tool_input.get("command") or "")

    file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if state is not None and is_secret(file_path):
        refuse_risky(cwd, tool, "write", Secret(file_path))
    resolved = to_rel(file_path, cwd)
    if resolved is None:
        allow()
    rel, ck = resolved

    decision, reason, event, detail = evaluate(ck, rel, tool, state, cwd, config, who)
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
