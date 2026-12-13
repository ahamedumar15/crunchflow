#!/usr/bin/env python3
"""cf_index.py - the derived context index.

Every artifact CrunchFlow produces is a Markdown document, and until now the
only way to get a slice of one was to load all of it and let a model find the
part it needed. The spec is read whole by the Planner, by the Developer on
every task and every heal loop, by QA and by Release - five-plus full reads of
a document each consumer needs about 15% of.

This script builds a machine-addressable view of those documents under
`.crunchflow/context/`, so a consumer can be handed exactly its slice:

  requirements.json  FR -> text, AC -> text, and the relationships between them
  tasks.json         task -> ACs, allowed files, and its state-machine status
  qa-findings.json   finding -> file, AC, and the task that owns it
  symbols.json       file -> sha, line count, signatures, metadata

Four properties make this safe to build against rather than merely convenient:

  * **Derived, never authoritative.** The documents stay on disk, verbatim and
    human-readable. Every index is disposable and rebuildable; delete the
    directory and nothing is lost but time.
  * **Deterministic.** Same inputs, byte-identical output - sorted keys, sorted
    collections, LF newlines, and no timestamps anywhere in the content. A
    timestamp would make "did this change?" unanswerable by comparison.
  * **Sha-bound.** Every index records the sha256 of each document it was built
    from. `verify` recomputes them, and `load_verified()` refuses to hand back
    an index whose sources have moved on.
  * **Approval-inheriting.** requirements.json records the spec sha it was
    built from AND the sha a human approved. If they differ, the index is
    `untrusted` - the same condition under which the gate is already denying
    code writes. Building against an unapproved spec is exactly what the human
    gate exists to prevent, so the index must not quietly enable it.

The index is a derived cache sitting between the bytes a human approved and
what an agent builds against. That makes it a trust boundary, which is why
verification happens on READ (`load_verified`) and not only at build time: an
index verified when written and trusted forever afterwards would turn
CrunchFlow's central guarantee into a claim about a cache.

Stdlib only, like everything else here.

Usage:
  python cf_index.py build [--only requirements|tasks|qa_findings|symbols]
  python cf_index.py verify [--json]
Exit: 0 everything current, 1 something stale/missing/untrusted.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

SCHEMA = 1
CONTEXT_DIRNAME = "context"

# Build order matters: qa-findings resolves a finding to the task that owns the
# file it names, so tasks.json has to exist first.
INDEX_FILES = (
    ("requirements", "requirements.json"),
    ("tasks", "tasks.json"),
    ("qa_findings", "qa-findings.json"),
    ("symbols", "symbols.json"),
)
KINDS = [kind for kind, _ in INDEX_FILES]
FILENAMES = dict(INDEX_FILES)

# Which document each index is derived from, for staleness reporting.
PRIMARY_SOURCE = {
    "requirements": "spec",
    "tasks": "tasks",
    "qa_findings": "qa_report",
    "symbols": None,        # many sources; verified file by file
}

VERDICT_RE = re.compile(r"^\s*\**verdict\**\s*:\s*\**\s*(PASS|FAIL)\b", re.IGNORECASE)
FAILURE_HEADING_RE = re.compile(r"^#{1,6}\s*failures?\b", re.IGNORECASE)
HEADING_RE = re.compile(r"^#{1,6}\s")
BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
# A path-shaped token: at least one directory separator and an extension.
PATH_RE = re.compile(r"(?<![\w./-])((?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z0-9]+)")

SOURCE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".java", ".go", ".rb",
    ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".kt", ".swift",
    ".scala", ".sh", ".sql",
}
SKIP_DIRS = {
    "__pycache__", ".git", ".crunchflow", "node_modules", ".venv", "venv",
    ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox", ".idea", ".vscode",
    "dist", "build", "target", "out", "bin", "obj",
}
# Above this a file is recorded (sha + lines) but not parsed: a symbol map is
# meant to be cheaper than the file, and for a generated 40k-line module it
# would not be.
MAX_PARSE_BYTES = 1000000


# --- paths and io ----------------------------------------------------------

def context_dir(cwd=None):
    return os.path.join(common.state_dir(cwd), CONTEXT_DIRNAME)


def index_path(kind, cwd=None):
    return os.path.join(context_dir(cwd), FILENAMES[kind])


def sha256_file(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def source_record(base, rel):
    """{path, sha256, lines} for a document, or None if it is not there."""
    path = os.path.join(base, *rel.split("/"))
    digest = sha256_file(path)
    if digest is None:
        return None
    return {"path": rel, "sha256": digest, "lines": common.count_lines(path)}


def write_index(kind, data, cwd=None):
    """Write one index deterministically: sorted keys, LF, trailing newline."""
    path = index_path(kind, cwd)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return path
        except PermissionError:   # Windows: a reader briefly holds the file
            pass
    os.replace(tmp, path)
    return path


def load(kind, cwd=None):
    """The index as written, with no verification. Prefer load_verified."""
    try:
        with open(index_path(kind, cwd), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_verified(kind, cwd=None):
    """(data, status) - data is None unless status is 'ok'.

    The verification happens HERE, on read, and not only when the index was
    written. An index checked once and trusted forever is a cache pretending to
    be a guarantee: the spec it was built from can change, and the whole point
    of the approval gate is that it cannot change unnoticed.
    """
    status = verify_one(kind, cwd)["status"]
    if status != "ok":
        return None, status
    return load(kind, cwd), status


def load_state(cwd=None):
    try:
        with open(common.state_path(cwd), "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


# --- builders --------------------------------------------------------------

def build_requirements(base, config, state):
    """FR -> text, AC -> text, the relationships, and the approval binding."""
    docs = common.doc_paths(config)
    spec = source_record(base, docs["spec"])
    if spec is None:
        return None
    brief = source_record(base, docs["brief"])

    spec_text = common.read_text(os.path.join(base, *docs["spec"].split("/"))) or ""
    brief_text = ""
    if brief:
        brief_text = common.read_text(
            os.path.join(base, *docs["brief"].split("/"))) or ""

    criteria_text = common.ac_entries(spec_text)

    # Same fallback ladder the linter uses, and it reports which rung it landed
    # on rather than presenting an inferred spine as a declared one.
    frs, source = common.fr_entries(brief_text), "brief"
    if not frs:
        frs, source = common.fr_entries(spec_text), "spec (no brief found)"
    if not frs:
        frs = dict((fr, "") for fr, _ in criteria_text)
        source = "inferred from AC numbering (no FR declared anywhere)"

    def ac_id(key):
        return "AC-%d.%d" % key

    requirements, fr_to_ac = [], {}
    for number in sorted(frs):
        owned = sorted((k for k in criteria_text if k[0] == number),
                       key=lambda k: k[1])
        ids = [ac_id(k) for k in owned]
        fr_to_ac["FR-%d" % number] = ids
        requirements.append({
            "id": "FR-%d" % number,
            "number": number,
            "text": frs[number],
            "acceptance_criteria": ids,
            "edge_case_criteria": [ac_id(k) for k in owned
                                   if common.is_edge(criteria_text[k])],
            "covered": bool(ids),
        })

    criteria, ac_to_fr = [], {}
    for key in sorted(criteria_text):
        ac_to_fr[ac_id(key)] = "FR-%d" % key[0]
        criteria.append({
            "id": ac_id(key),
            "requirement": "FR-%d" % key[0],
            "text": criteria_text[key],
            "edge_case": common.is_edge(criteria_text[key]),
            "declared": key[0] in frs,
        })

    approved = bool(state.get("spec_approved"))
    approved_sha = state.get("spec_sha256")
    sources = {"spec": spec}
    if brief:
        sources["brief"] = brief

    return {
        "schema": SCHEMA,
        "kind": "requirements",
        "source_sha256": spec["sha256"],
        "sources": sources,
        "requirements_source": source,
        "approval": {
            "spec_approved": approved,
            "approved_sha256": approved_sha,
            "matches_approved": (spec["sha256"] == approved_sha)
                                if (approved and approved_sha) else None,
        },
        "requirements": requirements,
        "acceptance_criteria": criteria,
        "relationships": {
            "fr_to_ac": fr_to_ac,
            "ac_to_fr": ac_to_fr,
            "uncovered_requirements": sorted(
                (r["id"] for r in requirements if not r["covered"]),
                key=lambda i: int(i.split("-")[1])),
            "orphan_criteria": [c["id"] for c in criteria if not c["declared"]],
            "requirements_without_edge_case": sorted(
                (r["id"] for r in requirements if not r["edge_case_criteria"]),
                key=lambda i: int(i.split("-")[1])),
        },
        "counts": {"requirements": len(requirements),
                   "acceptance_criteria": len(criteria)},
    }


def build_tasks(base, config, state):
    """Task -> ACs, allowed files, and what the state machine says about it."""
    docs = common.doc_paths(config)
    source = source_record(base, docs["tasks"])
    if source is None:
        return None
    text = common.read_text(os.path.join(base, *docs["tasks"].split("/"))) or ""
    parsed = common.parse_tasks(text)

    by_id = {}
    for entry in (state.get("tasks") or []):
        if isinstance(entry, dict) and entry.get("id"):
            by_id[entry["id"]] = entry
    current = (state.get("current_task") or {}).get("id")

    tasks, fr_to_task, ac_to_task, file_to_tasks = [], {}, {}, {}
    for task in parsed:
        recorded = by_id.get(task["id"]) or {}
        planned = list(task["allowed_files"])
        covers = ["FR-%d" % n for n in sorted(task["covers"])]
        acs = ["AC-%d.%d" % k for k in sorted(task["criteria"])]
        # Files the developer was granted mid-task via request-file. They are
        # part of the task's real scope and the audit trail already records why.
        granted = sorted(set(recorded.get("allowed_files") or []) - set(planned))
        for fr in covers:
            fr_to_task.setdefault(fr, []).append(task["id"])
        for ac in acs:
            ac_to_task.setdefault(ac, []).append(task["id"])
        for path in planned + granted:
            file_to_tasks.setdefault(path, []).append(task["id"])
        tasks.append({
            "id": task["id"],
            "title": task["title"],
            "description": task["description"],
            "covers": covers,
            "acceptance_criteria": acs,
            "allowed_files": planned,
            "state": {
                "status": recorded.get("status", "planned"),
                "current": task["id"] == current,
                "file_requests": recorded.get("file_requests", 0),
                "granted_files": granted,
            },
        })

    return {
        "schema": SCHEMA,
        "kind": "tasks",
        "source_sha256": source["sha256"],
        "sources": {"tasks": source},
        "tasks": tasks,
        "relationships": {
            "fr_to_task": dict((k, sorted(v)) for k, v in fr_to_task.items()),
            "ac_to_task": dict((k, sorted(v)) for k, v in ac_to_task.items()),
            # The O(n^2) re-read problem in one field: any path listed against
            # more than one task is a file every one of those tasks re-reads.
            "file_to_tasks": dict((k, sorted(v)) for k, v in file_to_tasks.items()),
            "shared_files": sorted(k for k, v in file_to_tasks.items()
                                   if len(set(v)) > 1),
        },
        "affinity": affinity(tasks),
        "counts": {"tasks": len(tasks)},
    }


def affinity(tasks):
    """How much the plan's tasks overlap on files - the cost of the shape.

    Two tasks sharing a mutable file are two fresh developer contexts that each
    read it cold, and the second one reads whatever the first left behind. The
    Planner cannot see that cost while writing the plan, so it is measured here
    and reported back: `identical_scopes` in particular names tasks whose
    allowed-file lists are the same set, which is usually one task written
    twice.

    This is a measurement, not a rule. Merging tasks to improve the number
    would coarsen the scope guard and stretch the TDD cycle, so nothing
    enforces it - it is evidence for a human and a hint for the Planner.
    """
    scopes = {}
    for task in tasks:
        paths = set(task["allowed_files"]) | set(task["state"].get("granted_files") or [])
        scopes[task["id"]] = paths

    identical, seen = [], set()
    for task_id in sorted(scopes):
        if task_id in seen or not scopes[task_id]:
            continue
        group = sorted(other for other in scopes
                       if scopes[other] == scopes[task_id])
        if len(group) > 1:
            identical.append(group)
            seen.update(group)

    overlapping = []
    ids = sorted(scopes)
    for i, left in enumerate(ids):
        for right in ids[i + 1:]:
            shared = scopes[left] & scopes[right]
            if shared:
                overlapping.append({"tasks": [left, right],
                                    "files": sorted(shared)})

    pairs = len(ids) * (len(ids) - 1) // 2
    return {
        "identical_scopes": identical,
        "overlapping_pairs": overlapping,
        "task_pairs": pairs,
        # 0.0 = every task owns its own files; 1.0 = every task touches every
        # other task's files.
        "overlap_ratio": round(len(overlapping) / pairs, 3) if pairs else 0.0,
    }


def parse_findings(text):
    """The QA report's failure section, one entry per bullet.

    QA writes prose for a developer to read, so this is deliberately tolerant:
    it takes the section the template names and treats each bullet as a
    finding, pulling out whatever file paths and AC IDs it mentions.
    """
    lines = (text or "").splitlines()
    block, collecting = [], False
    for line in lines:
        if FAILURE_HEADING_RE.match(line.strip()):
            collecting = True
            continue
        if collecting and HEADING_RE.match(line.strip()):
            break
        if collecting:
            block.append(line)

    findings, current = [], None
    for line in block:
        if not line.strip():
            continue
        if BULLET_RE.match(line):
            current = BULLET_RE.sub("", line.strip())
            findings.append(current)
        elif findings:
            findings[-1] = (findings[-1] + " " + line.strip()).strip()
        else:
            findings.append(line.strip())
    return [f for f in findings if f]


def build_qa_findings(base, config, state, tasks_index):
    """Finding -> the files it names, the ACs it violates, the task that owns it."""
    docs = common.doc_paths(config)
    source = source_record(base, docs["qa_report"])
    if source is None:
        return None
    text = common.read_text(os.path.join(base, *docs["qa_report"].split("/"))) or ""

    verdict = None
    for line in text.splitlines():
        match = VERDICT_RE.match(line)
        if match:
            verdict = match.group(1).upper()
            break

    owners = (tasks_index or {}).get("tasks") or []
    findings = []
    for number, body in enumerate(parse_findings(text), start=1):
        paths = set(PATH_RE.findall(body))
        paths.update(span.strip() for span in common.CODE_SPAN_RE.findall(body)
                     if "/" in span and "." in span)
        files = sorted(paths)
        acs = sorted(set("AC-%d.%d" % (int(a), int(b))
                         for a, b in common.AC_RE.findall(body)))
        # The AC is the precise signal and the file is a weak one: a shared
        # file like src/app.py sits in every task's allowed list, so routing by
        # file alone would send a heal loop back to the whole build. Fall back
        # to files only when the finding names no AC, and say which was used -
        # a finding attributed by file is a guess, and should read as one.
        by_ac = sorted(set(task["id"] for task in owners
                           if set(task["acceptance_criteria"]) & set(acs)))
        by_file = sorted(set(task["id"] for task in owners
                             if set(task["allowed_files"]) & set(files)))
        tasks = by_ac or by_file
        findings.append({
            "id": "F%d" % number,
            "text": body,
            "files": files,
            "acceptance_criteria": acs,
            "tasks": tasks,
            "attributed_by": ("acceptance_criteria" if by_ac
                              else "files" if by_file else "none"),
        })

    return {
        "schema": SCHEMA,
        "kind": "qa_findings",
        "source_sha256": source["sha256"],
        "sources": {"qa_report": source},
        "verdict": verdict,
        "qa_loops": state.get("qa_loops", 0),
        "findings": findings,
        "relationships": {
            "task_to_findings": _invert(findings, "tasks"),
            "ac_to_findings": _invert(findings, "acceptance_criteria"),
            "file_to_findings": _invert(findings, "files"),
        },
        "counts": {"findings": len(findings),
                   "unattributed": len([f for f in findings if not f["tasks"]])},
    }


def _invert(findings, key):
    out = {}
    for finding in findings:
        for value in finding.get(key) or []:
            out.setdefault(value, []).append(finding["id"])
    return dict((k, sorted(v)) for k, v in sorted(out.items()))


# --- symbols ---------------------------------------------------------------

def render_arguments(node):
    """A function's parameter list as source-like text, without evaluating it.

    Defaults are shown as `=...` rather than rendered: the point is to tell a
    reader which parameters are optional, and evaluating a default expression
    to text would make the output depend on the AST version.
    """
    args = node.args
    parts = []
    positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
    defaults = list(args.defaults)
    first_default = len(positional) - len(defaults)
    for index, arg in enumerate(positional):
        text = arg.arg + ("=..." if index >= first_default else "")
        parts.append(text)
        if getattr(args, "posonlyargs", None) and index == len(args.posonlyargs) - 1:
            parts.append("/")
    if args.vararg:
        parts.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        parts.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        parts.append(arg.arg + ("=..." if default is not None else ""))
    if args.kwarg:
        parts.append("**" + args.kwarg.arg)
    return ", ".join(parts)


def python_symbols(text):
    """(signatures, imports) via ast, or (None, []) if it will not parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None, []

    signatures = []

    def describe(node, prefix):
        # `name` is qualified (Store.add) so a consumer can address the symbol;
        # `signature` is unqualified so it reads the way the source does.
        name = prefix + node.name
        if isinstance(node, ast.ClassDef):
            return {"name": name, "kind": "class", "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", None),
                    "signature": "class %s" % node.name,
                    "doc": first_line(ast.get_docstring(node))}
        keyword = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        return {"name": name,
                "kind": "method" if prefix else "function",
                "line": node.lineno,
                "end_line": getattr(node, "end_lineno", None),
                "signature": "%s %s(%s)" % (keyword, node.name,
                                            render_arguments(node)),
                "doc": first_line(ast.get_docstring(node))}

    def walk(body, prefix=""):
        for node in body:
            if isinstance(node, ast.ClassDef):
                signatures.append(describe(node, prefix))
                walk(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                signatures.append(describe(node, prefix))

    walk(tree.body)

    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    return signatures, sorted(imports)


# --- polyglot signatures ---------------------------------------------------
# Python is parsed with `ast`, which is exact. Everything else is matched by
# regex, which is not - so a regex-derived map is LABELLED as one
# (`metadata.parser == "regex"`) and carries line numbers, so a reader that
# needs certainty can go and read the range rather than trust the summary.
#
# The alternative shipped previously was to say "no parser" and hand over
# nothing, which meant the developer read the whole file instead. A labelled
# approximation with line numbers beats a full cold read; an UNlabelled one
# would be worse than both, because nothing downstream could tell the
# difference.

DECLARATION_RES = {
    "javascript": [
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)"), "function"),
        (re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_$][\w$]*)"), "class"),
        (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>"), "function"),
    ],
    "typescript": [
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)"), "function"),
        (re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"), "class"),
        (re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)"), "interface"),
        (re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*="), "type"),
        (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?\(([^)]*)\)\s*=>"), "function"),
    ],
    "java": [
        (re.compile(r"^\s*(?:public|protected|private)?\s*(?:static\s+|final\s+|abstract\s+)*(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)"), "class"),
        (re.compile(r"^\s*(?:public|protected|private)\s+(?:static\s+|final\s+|synchronized\s+|abstract\s+)*[\w<>\[\],.\s?]+\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)"), "method"),
    ],
    "go": [
        (re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_][\w]*)\s*\(([^)]*)\)"), "function"),
        (re.compile(r"^type\s+([A-Za-z_][\w]*)\s+(?:struct|interface)\b"), "type"),
    ],
    "ruby": [
        (re.compile(r"^\s*def\s+([A-Za-z_][\w?!]*)\s*(?:\(([^)]*)\))?"), "method"),
        (re.compile(r"^\s*class\s+([A-Za-z_][\w:]*)"), "class"),
    ],
}
LANGUAGE_BY_EXTENSION = {
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "typescript",
    ".java": "java", ".go": "go", ".rb": "ruby",
}


def regex_symbols(text, language):
    """[signature] matched line by line. An approximation, labelled as one."""
    patterns = DECLARATION_RES.get(language) or []
    out = []
    for number, line in enumerate((text or "").splitlines(), start=1):
        if len(line) > 400:
            continue                      # minified or generated; not a source line
        for pattern, kind in patterns:
            match = pattern.match(line)
            if not match:
                continue
            name = match.group(1)
            args = ""
            if match.lastindex and match.lastindex >= 2:
                args = re.sub(r"\s+", " ", (match.group(2) or "").strip())
            out.append({
                "name": name,
                "kind": kind,
                "line": number,
                "end_line": None,         # regex cannot know where a body ends
                "signature": ("%s %s(%s)" % (kind, name, args) if args or
                              kind in ("function", "method")
                              else "%s %s" % (kind, name)),
                "doc": "",
            })
            break
    return out


def first_line(doc):
    if not doc:
        return ""
    line = doc.strip().splitlines()[0].strip()
    return line[:120]


def walk_roots(base, roots):
    """Every source file under the given project-relative roots, sorted."""
    found = []
    for root in roots:
        start = os.path.join(base, *root.split("/"))
        if not os.path.isdir(start):
            continue
        for directory, subdirs, names in os.walk(start):
            subdirs[:] = sorted(d for d in subdirs
                                if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(names):
                if os.path.splitext(name)[1].lower() not in SOURCE_EXTENSIONS:
                    continue
                full = os.path.join(directory, name)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                found.append((rel, full))
    return sorted(set(found))


def build_symbols(base, config):
    """File -> sha, line count, signatures, metadata. Never a guess."""
    roots = common.governed_roots(config)
    files = []
    for rel, full in walk_roots(base, roots):
        digest = sha256_file(full)
        if digest is None:
            continue
        extension = os.path.splitext(rel)[1].lower()
        line_count = common.count_lines(full)
        entry = {
            "path": rel,
            "sha256": digest,
            "lines": line_count,
            # The R3 rule, decided here rather than by each consumer: a small
            # file is cheaper handed over whole than described and then read
            # anyway. The briefing obeys this mark; it does not re-derive it.
            "inline_eligible": bool(line_count is not None
                                    and line_count <= common.INLINE_MAX_LINES),
            "kind": common.classify_path(rel, config) or "other",
            "signatures": [],
            "metadata": {"language": extension.lstrip(".") or "unknown",
                         "parsed": False},
        }
        try:
            size = os.path.getsize(full)
        except OSError:
            size = 0
        language = LANGUAGE_BY_EXTENSION.get(extension)
        if size > MAX_PARSE_BYTES:
            entry["metadata"]["reason"] = "larger than %d bytes" % MAX_PARSE_BYTES
        elif extension == ".py":
            text = common.read_text(full)
            signatures, imports = python_symbols(text or "")
            if signatures is None:
                entry["metadata"]["reason"] = "file does not parse"
            else:
                entry["signatures"] = signatures
                entry["metadata"] = {"language": "python", "parsed": True,
                                     "parser": "ast", "imports": imports,
                                     "symbol_count": len(signatures)}
        elif language:
            # Matched, not parsed. The map is labelled `parser: regex` and every
            # entry carries a line number, so a reader needing certainty reads
            # the source. An unlabelled approximation would be worse than none.
            signatures = regex_symbols(common.read_text(full) or "", language)
            if signatures:
                entry["signatures"] = signatures
                entry["metadata"] = {"language": language, "parsed": True,
                                     "parser": "regex",
                                     "symbol_count": len(signatures),
                                     "caveat": "matched by regex, not parsed - "
                                               "line numbers are exact, the rest "
                                               "is an approximation"}
            else:
                entry["metadata"]["reason"] = "no declarations matched"
        else:
            entry["metadata"]["reason"] = "no parser for this language"
        if entry["kind"] in ("test", "qa_test"):
            # IMP-4: which acceptance criteria each test names, so traceability
            # can say which tests are FOR a criterion, not just near its code.
            entry["ac_tags"] = ({} if size > MAX_PARSE_BYTES else
                                common.ac_tags(common.read_text(full) or "",
                                               entry["signatures"]))
        files.append(entry)

    return {
        "schema": SCHEMA,
        "kind": "symbols",
        "source_sha256": None,      # many sources; verified file by file
        "roots": {"code": list(config.get("code_roots") or []),
                  "test": list(config.get("test_roots") or []),
                  "qa_test": config.get("qa_test_root")},
        "files": files,
        "counts": {"files": len(files),
                   "parsed": len([f for f in files if f["metadata"]["parsed"]]),
                   "symbols": sum(len(f["signatures"]) for f in files)},
    }


# --- build -----------------------------------------------------------------

def build(cwd=None, only=None):
    """Build the indices whose sources exist. Returns {kind: status}."""
    base = cwd or os.getcwd()
    config = common.load_config(base)
    state = load_state(base)
    wanted = [only] if only else list(KINDS)
    results = {}

    tasks_index = None
    for kind in KINDS:                     # fixed order; qa needs tasks
        if kind not in wanted:
            if kind == "tasks":
                tasks_index = load("tasks", base)
            continue
        if kind == "requirements":
            data = build_requirements(base, config, state)
        elif kind == "tasks":
            data = build_tasks(base, config, state)
            tasks_index = data
        elif kind == "qa_findings":
            data = build_qa_findings(base, config, state,
                                     tasks_index or load("tasks", base))
        else:
            data = build_symbols(base, config)
        if data is None:
            results[kind] = "skipped (source not written yet)"
            continue
        write_index(kind, data, base)
        results[kind] = "built"
    return results


# --- validators ------------------------------------------------------------

def verify_one(kind, cwd=None):
    """{status, detail} for one index.

    status is one of:
      ok         the index matches the documents it was built from
      n/a        the source does not exist yet, and neither does the index
      missing    the source exists but the index has not been built
      stale      a source has changed since the index was built
      untrusted  requirements.json was built from a spec that is not the one a
                 human approved - the same condition the gate denies code on
      invalid    the index is unreadable or not of the shape it claims
    """
    base = cwd or os.getcwd()
    config = common.load_config(base)
    data = load(kind, base)

    if kind == "symbols":
        return _verify_symbols(base, config, data)

    docs = common.doc_paths(config)
    source_key = PRIMARY_SOURCE[kind]
    current = source_record(base, docs[source_key])

    if data is None:
        if current is None:
            return {"status": "n/a",
                    "detail": "%s does not exist yet" % docs[source_key]}
        return {"status": "missing",
                "detail": "%s exists but %s has not been built"
                          % (docs[source_key], FILENAMES[kind])}
    if data.get("kind") != kind or data.get("schema") != SCHEMA:
        return {"status": "invalid",
                "detail": "%s is not a schema-%d %s index"
                          % (FILENAMES[kind], SCHEMA, kind)}
    if current is None:
        return {"status": "stale",
                "detail": "%s no longer exists" % docs[source_key]}

    for name, recorded in sorted((data.get("sources") or {}).items()):
        rel = recorded.get("path")
        live = source_record(base, rel) if rel else None
        if live is None:
            return {"status": "stale", "detail": "%s no longer exists" % rel}
        if live["sha256"] != recorded.get("sha256"):
            return {"status": "stale",
                    "detail": "%s changed since the index was built" % rel}
        del name

    if kind == "requirements":
        approval = data.get("approval") or {}
        if approval.get("spec_approved") and approval.get("matches_approved") is False:
            return {"status": "untrusted",
                    "detail": "built from a spec that is not the approved one "
                              "(approved %s...); the gate is blocking code writes "
                              "on the same mismatch"
                              % str(approval.get("approved_sha256"))[:12]}
        # The index can be current with a spec that was approved AFTER it was
        # built. That is not staleness - the bytes are identical - but the
        # binding has to be re-recorded before anything builds against it.
        state = load_state(base)
        if state.get("spec_approved") and not approval.get("spec_approved"):
            return {"status": "stale",
                    "detail": "the spec has been approved since this index was "
                              "built; rebuild so the approval is recorded"}

    return {"status": "ok",
            "detail": "matches %s" % ", ".join(
                sorted(r.get("path", "?") for r in (data.get("sources") or {}).values()))}


def _verify_symbols(base, config, data):
    if data is None:
        return {"status": "n/a" if not walk_roots(base, common.governed_roots(config))
                else "missing",
                "detail": "symbols.json has not been built"}
    if data.get("kind") != "symbols" or data.get("schema") != SCHEMA:
        return {"status": "invalid", "detail": "not a schema-%d symbols index" % SCHEMA}

    recorded = dict((entry.get("path"), entry.get("sha256"))
                    for entry in (data.get("files") or []))
    live = dict((rel, sha256_file(full))
                for rel, full in walk_roots(base, common.governed_roots(config)))

    changed = sorted(p for p, digest in live.items()
                     if p in recorded and digest != recorded[p])
    added = sorted(set(live) - set(recorded))
    removed = sorted(set(recorded) - set(live))
    if changed or added or removed:
        parts = []
        if changed:
            parts.append("changed: %s" % ", ".join(changed[:5]))
        if added:
            parts.append("new: %s" % ", ".join(added[:5]))
        if removed:
            parts.append("gone: %s" % ", ".join(removed[:5]))
        return {"status": "stale", "detail": "; ".join(parts)}
    return {"status": "ok", "detail": "%d files match" % len(recorded)}


def verify(cwd=None):
    base = cwd or os.getcwd()
    indices = dict((kind, verify_one(kind, base)) for kind in KINDS)
    return {
        "indices": indices,
        "ok": all(entry["status"] in ("ok", "n/a") for entry in indices.values()),
        "context_dir": context_dir(base),
    }


# --- cli -------------------------------------------------------------------

def cmd_build(args):
    results = build(only=args.only)
    for kind in KINDS:
        if kind in results:
            print("  %-14s %s" % (kind, results[kind]))
    report = verify()
    print("")
    print("context index: %s" % ("current" if report["ok"] else "NOT current"))
    return 0 if report["ok"] else 1


def cmd_verify(args):
    report = verify()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["ok"] else 1
    print("context index - %s" % report["context_dir"])
    for kind in KINDS:
        entry = report["indices"][kind]
        print("  %-14s %-10s %s" % (kind, entry["status"].upper(), entry["detail"]))
    if not report["ok"]:
        print("")
        print("Rebuild with: cf_index.py build")
    return 0 if report["ok"] else 1


def main():
    parser = argparse.ArgumentParser(
        prog="cf_index.py",
        description="Build and verify the derived context index.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    builder = sub.add_parser("build", help="(re)build the indices")
    builder.add_argument("--only", choices=KINDS)
    builder.set_defaults(fn=cmd_build)

    validator = sub.add_parser("verify", help="are the indices current?")
    validator.add_argument("--json", action="store_true")
    validator.set_defaults(fn=cmd_verify)

    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
