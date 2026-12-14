#!/usr/bin/env python3
"""cf_brief.py - pre-flight briefings, assembled from the derived index.

A CrunchFlow Developer used to spend its first three turns discovering things
that were already known: reading the whole spec for the four acceptance
criteria its task covers, globbing and reading the files its task may touch,
and resolving a Python launcher by trying `python`, then `python3`, then
`py -3`. None of those turns produce work. All of them re-send the agent's
entire context floor to learn something the orchestrator could have handed it.

This script assembles that briefing instead, so turn one is writing a failing
test. It injects:

    task id, title, description      from tasks.json
    acceptance criteria, verbatim    from requirements.json (NOT the spec)
    allowed files, with content or   from symbols.json, per the R3 rule
      signatures per the size rule
    the resolved launcher            this interpreter, which demonstrably runs
    the authorised boot/test commands from the approval record, not the spec text
    task-specific QA findings        from qa-findings.json, on a heal loop only

What it does NOT do is relax anything. The briefing is a faster route to the
same information, and every guarantee that made the slow route safe still
holds:

  * **The spec is still the source of truth.** The AC text here was extracted
    from the approved bytes by a deterministic parser, and the index carries
    the approved sha256. If they diverge this script refuses to brief at all -
    the same condition on which the gate refuses code writes.
  * **The scope fence is unchanged.** The briefing states the allowed files; it
    does not widen them. The hook still decides every write.
  * **TDD is unchanged.** Discovery turns are removed. The red-green-suite
    turns are not: nothing here writes a test, runs one, or reports a result.

Usage:
  python cf_brief.py developer --task T3
  python cf_brief.py qa
  python cf_brief.py <role> ... --json
Exit: 0 briefed, 1 cannot brief (say why), 2 bad arguments.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)
import cf_index  # noqa: E402

# Files a task may touch but which are not worth inlining even when small -
# there is nothing in them a developer needs quoted back.
NEVER_INLINE = ("__init__.py",)


class CannotBrief(Exception):
    """The briefing cannot be trusted, so it is not produced at all."""


# --- index access ----------------------------------------------------------

def ensure_index(base, kinds):
    """Verified indices, rebuilding stale ones. Raises CannotBrief otherwise.

    Staleness is trivially fixable - the index is derived, deterministic and
    cheap - so this rebuilds rather than complains. Untrusted is NOT fixable
    here: it means the spec on disk is not the spec a human approved, and
    quietly rebuilding the index against the new bytes is precisely the hole
    the approval gate exists to close.
    """
    out = {}
    for kind in kinds:
        data, status = cf_index.load_verified(kind, base)
        if status in ("stale", "missing"):
            cf_index.build(base, only=kind)
            data, status = cf_index.load_verified(kind, base)
        if status == "untrusted":
            raise CannotBrief(
                "%s is built from a spec that is not the one a human approved. "
                "The gate is already denying code writes on this mismatch; a "
                "briefing would be the way round it. Restore the approved bytes "
                "(cf_state.py verify-spec) or have a human re-approve."
                % cf_index.FILENAMES[kind])
        if kind == "symbols" and status == "n/a":
            # Greenfield: no governed source exists yet, so there is nothing to
            # index. Every allowed file is then a file to be created.
            out[kind] = {"kind": "symbols", "files": []}
            continue
        if status != "ok" or data is None:
            raise CannotBrief("%s is %s - cannot brief from it."
                              % (cf_index.FILENAMES[kind], status))
        out[kind] = data
    return out


def approved_commands(state):
    commands = state.get("approved_commands") or {}
    return {"boot": commands.get("boot"), "test": commands.get("test")}


def launcher():
    """A Python launcher that is known to work: the one running this script.

    Four agent prompts used to tell the agent to resolve this by trial, which
    costs a turn each time and can still land on a Windows Store shim. This
    interpreter started, so it runs.
    """
    executable = sys.executable or "python"
    return '"%s"' % executable if " " in executable else executable


# --- R3: how much of a file to hand over -----------------------------------

def file_view(entry, base):
    """How this file should reach the developer: content, symbols, or neither.

    The rule lives in the index (`inline_eligible`), computed from one shared
    threshold, so the briefing obeys it rather than re-deriving it.
    """
    path = entry["path"]
    full = os.path.join(base, *path.split("/"))
    parsed = (entry.get("metadata") or {}).get("parsed")

    if os.path.basename(path) in NEVER_INLINE:
        return {"path": path, "mode": "skipped", "lines": entry.get("lines"),
                "sha256": entry.get("sha256"),
                "note": "nothing here a developer needs quoted"}

    if entry.get("inline_eligible"):
        text = common.read_text(full)
        if text is not None:
            return {"path": path, "mode": "content", "lines": entry.get("lines"),
                    "sha256": entry.get("sha256"), "content": text}

    if parsed and entry.get("signatures"):
        metadata = entry.get("metadata") or {}
        note = "large file - signatures only; read the line ranges you need"
        if metadata.get("parser") == "regex":
            # Say so. A developer told "these are the functions" will not think
            # to check; one told the list was matched rather than parsed will.
            note += (". These were matched by regex, not parsed: the line "
                     "numbers are exact but the list may miss a declaration, "
                     "so read the source before assuming something is absent")
        return {"path": path, "mode": "symbols", "lines": entry.get("lines"),
                "sha256": entry.get("sha256"),
                "signatures": entry["signatures"],
                "parser": metadata.get("parser", "ast"),
                "note": note}

    # Large and unparseable: a regex guess at its shape would be wrong in ways
    # nothing downstream could detect, and inlining thousands of lines would
    # cost more than the discovery turn this briefing set out to remove. So say
    # what is known and let the developer read the part it actually needs.
    return {"path": path, "mode": "read_on_demand", "lines": entry.get("lines"),
            "sha256": entry.get("sha256"),
            "note": (entry.get("metadata") or {}).get("reason")
                    or "no signatures available - read the file directly"}


def new_file_view(path):
    """A file the task may create, which does not exist yet."""
    return {"path": path, "mode": "new", "lines": 0, "sha256": None,
            "note": "does not exist yet - this task creates it"}


def views_for(paths, symbols, base):
    by_path = dict((entry["path"], entry) for entry in symbols.get("files") or [])
    return [file_view(by_path[p], base) if p in by_path else new_file_view(p)
            for p in paths]


# --- R9: the architect briefing --------------------------------------------
# This one does NOT come from the derived index, and deliberately so: at the
# architect stage there is no spec, so there is no approval to inherit and
# nothing for an index to be stale against. The brief is the only input, it is
# on disk, and set-stage already refuses to reach this stage without it.

SECTION_RES = {
    "non_goals": re.compile(r"^#{1,6}\s*non[-\s]?goals?\b", re.IGNORECASE),
    "constraints": re.compile(r"^#{1,6}\s*constraints?\b", re.IGNORECASE),
}
HEADING_RE = re.compile(r"^#{1,6}\s")


def section(text, pattern):
    """The lines under the first heading matching `pattern`, or []."""
    out, collecting = [], False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if pattern.match(stripped):
            collecting = True
            continue
        if collecting and HEADING_RE.match(stripped):
            break
        if collecting and out and common.is_continuation(line):
            out[-1] = (out[-1] + " " + stripped).strip()     # a wrapped bullet's tail
        elif collecting and stripped:
            out.append(stripped.lstrip("-*+ ").strip())
    return out


def architect_briefing(base, lens, config):
    docs = common.doc_paths(config)
    brief_rel = docs["brief"]
    text = common.read_text(os.path.join(base, *brief_rel.split("/")))
    if text is None:
        raise CannotBrief("%s does not exist - the Analyst has not run." % brief_rel)

    requirements = common.fr_entries(text)
    if not requirements:
        raise CannotBrief(
            "%s declares no FR-n requirements. An architect briefed on nothing "
            "would design against its own guesses." % brief_rel)

    return {
        "role": "architect",
        "lens": lens,
        "brief": brief_rel,
        "requirements": [{"id": "FR-%d" % n, "number": n, "text": requirements[n]}
                         for n in sorted(requirements)],
        # IMP-7: an NFR the architects never see is one no design accounts for.
        "non_functional": [{"id": "NFR-%d" % n, "number": n, "text": t}
                           for n, t in sorted(common.nfr_entries(text).items())],
        "non_goals": section(text, SECTION_RES["non_goals"]),
        "constraints": section(text, SECTION_RES["constraints"]),
    }


LENS_GUIDANCE = {
    "speed": "fastest to build and demo; fewest moving parts to ship today",
    "simplicity": "fewest concepts; a junior could maintain it; boring technology",
    "scalability": "clean seams; grows to more users and features without rewrites",
}


def render_architect(brief):
    out = ["# ARCHITECT BRIEFING - lens: %s" % brief["lens"], ""]
    out.append("_%s_" % LENS_GUIDANCE.get(brief["lens"], "design to your lens"))
    out.append("")
    out.append("## Requirements to cover (%d)" % len(brief["requirements"]))
    out.append("These are the brief's exact words. **Do not restate them in your "
               "design** - the Judge reads the brief too, and three designs "
               "repeating the same requirements is the same text four times in "
               "one context. Reference them by ID and write only what your lens "
               "*decides*.")
    for requirement in brief["requirements"]:
        out.append("- **%s**: %s" % (requirement["id"], requirement["text"]))
    out.append("")
    if brief.get("non_functional"):
        out.append("## Non-functional requirements (%d)" % len(brief["non_functional"]))
        for requirement in brief["non_functional"]:
            out.append("- **%s**: %s" % (requirement["id"], requirement["text"]))
        out.append("")
    if brief["non_goals"]:
        out.append("## Out of scope")
        for item in brief["non_goals"]:
            out.append("- %s" % item)
        out.append("")
    if brief["constraints"]:
        out.append("## Constraints")
        for item in brief["constraints"]:
            out.append("- %s" % item)
        out.append("")
    out.append("Write your design to `docs/design-%s.md`. Full brief if you need "
               "it: `%s`." % (brief["lens"], brief["brief"]))
    return "\n".join(out).rstrip() + "\n"


# --- R2: the developer briefing --------------------------------------------

def developer_briefing(base, task_id, state, indices):
    tasks = indices["tasks"]
    task = next((t for t in tasks["tasks"] if t["id"] == task_id), None)
    if task is None:
        raise CannotBrief(
            "no task %s in %s (have: %s)"
            % (task_id, tasks["sources"]["tasks"]["path"],
               ", ".join(t["id"] for t in tasks["tasks"]) or "none"))

    criteria = dict((c["id"], c)
                    for c in indices["requirements"]["acceptance_criteria"])
    missing = [ac for ac in task["acceptance_criteria"] if ac not in criteria]
    if missing:
        # The task names a criterion the approved spec does not define. Briefing
        # from it would hand the developer a requirement nobody approved.
        raise CannotBrief(
            "task %s names acceptance criteria the spec does not define: %s. "
            "The task list and the spec have drifted - fix the plan, do not "
            "build against a criterion that was never approved."
            % (task_id, ", ".join(missing)))

    scope = list(task["allowed_files"]) + list(task["state"].get("granted_files") or [])
    findings = task_findings(base, task_id, indices)

    return {
        "role": "developer",
        "task": {
            "id": task["id"],
            "title": task["title"],
            "description": task["description"],
            "covers": task["covers"],
            "status": task["state"]["status"],
        },
        "acceptance_criteria": [criteria[ac] for ac in task["acceptance_criteria"]],
        "allowed_files": scope,
        "files": views_for(scope, indices["symbols"], base),
        "launcher": launcher(),
        "commands": approved_commands(state),
        "qa_findings": findings,
        "heal_loop": bool(findings),
        "spec": indices["requirements"]["sources"]["spec"]["path"],
    }


def task_findings(base, task_id, indices):
    """Only the findings this task owns - never the whole QA report."""
    data, status = cf_index.load_verified("qa_findings", base)
    if status in ("stale", "missing"):
        cf_index.build(base, only="qa_findings")
        data, status = cf_index.load_verified("qa_findings", base)
    if status != "ok" or data is None or data.get("verdict") != "FAIL":
        return []
    del indices
    return [f for f in data.get("findings") or [] if task_id in (f.get("tasks") or [])]


# --- R4: the QA briefing ---------------------------------------------------

def qa_briefing(base, state, indices):
    """Loop 1 authors everything. Loop 2+ authors only what is missing.

    The spec is byte-frozen at approval, so on a heal loop the criteria QA
    would derive tests from are provably identical to the ones it already
    derived tests from. Re-deriving them is duplicated reasoning, not a second
    opinion - and the parts that actually grade the developer (full suite,
    mutation spot-check, smoke test) run on every loop regardless.
    """
    requirements = indices["requirements"]
    loop = state.get("qa_loops", 0) + 1
    qa = state.get("qa") or {}
    authored = qa.get("authored") or {}
    spec_sha = requirements["sources"]["spec"]["sha256"]

    all_acs = [c["id"] for c in requirements["acceptance_criteria"]]
    covered = list(authored.get("acceptance_criteria") or [])

    # A spec that changed invalidates the authoring record completely. It
    # should be impossible after approval - the gate blocks writes on exactly
    # this - but "should be impossible" is not a reason to trust a stale record.
    # Distinguish it from having no record at all: QA may simply have died
    # before recording, and telling it the spec changed would send it looking
    # for a problem that is not there.
    stale_record = bool(authored) and authored.get("spec_sha256") != spec_sha
    if stale_record:
        covered = []

    missing = [ac for ac in all_acs if ac not in covered]
    if loop == 1:
        mode, reason = "full", "first QA pass - author tests for every AC"
    elif stale_record:
        mode, reason = "full", ("the spec changed since the last pass - the "
                                "previous tests were written from different "
                                "bytes, so re-author from scratch")
    elif not covered:
        mode, reason = "full", ("no authoring record from the last pass - "
                                "author in full rather than assume coverage")
    else:
        mode, reason = "differential", ("heal loop: the spec is byte-identical "
                                        "to the pass that produced these tests, "
                                        "so reuse them and add only what is "
                                        "missing")

    return {
        "role": "qa",
        "loop": loop,
        "mode": mode,
        "reason": reason,
        "acceptance_criteria": requirements["acceptance_criteria"],
        "already_covered": covered,
        "author_for": missing,
        "existing_test_files": list(authored.get("test_files") or []),
        "changed_files": changed_files(base, qa) if mode == "differential" else [],
        "qa_test_root": common.load_config(base).get("qa_test_root"),
        "launcher": launcher(),
        "commands": approved_commands(state),
        "spec": requirements["sources"]["spec"]["path"],
    }


def changed_files(base, qa):
    """Code files whose sha moved since the last QA pass - the mutation scope.

    Code only: the symbols index covers the test roots too, and a heal that
    only added tests would otherwise brief `sabotage --files tests/...`, which
    has nothing to mutate. Mutation grades the suite against the code.
    """
    before = qa.get("code_shas") or {}
    roots = [r.rstrip("/") for r in common.load_config(base).get("code_roots") or []]
    now = dict((entry["path"], entry["sha256"])
               for entry in (cf_index.load("symbols", base) or {}).get("files") or [])
    return sorted(path for path, digest in now.items()
                  if before.get(path) != digest
                  and any(path == r or path.startswith(r + "/") for r in roots))


# --- rendering -------------------------------------------------------------

def render_developer(brief):
    out = []
    task = brief["task"]
    out.append("# TASK BRIEFING - %s: %s" % (task["id"], task["title"]))
    out.append("")
    if brief["heal_loop"]:
        out.append("**HEAL LOOP.** QA sent this task back. Fix only what the "
                   "findings below describe - no refactors, no drive-by "
                   "improvements.")
        out.append("")
    out.append("## Task")
    out.append(task["description"] or "(no description given)")
    out.append("")
    out.append("Covers: %s" % (", ".join(task["covers"]) or "-"))
    out.append("")

    out.append("## Acceptance criteria you must make pass")
    out.append("These are the approved spec's exact words. You do not need to "
               "open %s." % brief["spec"])
    for criterion in brief["acceptance_criteria"]:
        out.append("- **%s**%s: %s" % (criterion["id"],
                                       " (edge case)" if criterion["edge_case"] else "",
                                       criterion["text"]))
    out.append("")

    out.append("## Allowed files - the hook blocks every other write")
    for view in brief["files"]:
        out.append("")
        out.append("### `%s` (%s)" % (view["path"], describe_mode(view)))
        if view["mode"] == "content":
            out.append("```")
            out.append(view["content"].rstrip("\n"))
            out.append("```")
        elif view["mode"] == "symbols":
            for signature in view["signatures"]:
                span = ("L%s-%s" % (signature["line"], signature["end_line"])
                        if signature.get("end_line") else "L%s" % signature["line"])
                doc = (" - %s" % signature["doc"]) if signature.get("doc") else ""
                out.append("- `%s`  %s%s" % (signature["signature"], span, doc))
            out.append("")
            out.append("_%s_" % view["note"])
        else:
            out.append("_%s_" % view.get("note", ""))
    out.append("")

    out.append("## Commands - already resolved, do not go looking")
    out.append("- Python launcher: `%s`" % brief["launcher"])
    out.append("- Tests (authorised at the human gate): `%s`"
               % (brief["commands"]["test"] or "(none authorised)"))
    out.append("- Boot: `%s`" % (brief["commands"]["boot"] or "(none authorised)"))
    out.append("- Red (tests and stubs written): `%s <cf_verify.py> red` - freezes your "
               "tests" % brief["launcher"])
    out.append("- Proof (green): `%s <cf_verify.py> prove` - complete-task needs it"
               % brief["launcher"])
    out.append("")

    if brief["qa_findings"]:
        out.append("## QA findings for THIS task")
        for finding in brief["qa_findings"]:
            out.append("- **%s** (%s): %s"
                       % (finding["id"],
                          ", ".join(finding["acceptance_criteria"]) or "no AC named",
                          finding["text"]))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def describe_mode(view):
    return {
        "content": "%s lines - full content below" % view.get("lines"),
        "symbols": "%s lines - signatures only" % view.get("lines"),
        "new": "new file - you create it",
        "skipped": "%s lines - not shown" % view.get("lines"),
        "read_on_demand": "%s lines - read it yourself" % view.get("lines"),
    }.get(view["mode"], view["mode"])


def render_qa(brief):
    out = []
    out.append("# QA BRIEFING - loop %d (%s)" % (brief["loop"], brief["mode"]))
    out.append("")
    out.append("_%s_" % brief["reason"])
    out.append("")

    if brief["mode"] == "full":
        out.append("## 1. Author your own tests - for every AC below")
        out.append("Write them in `%s/`. That is the only test directory you "
                   "may write; the hook enforces it." % brief["qa_test_root"])
        for criterion in brief["acceptance_criteria"]:
            out.append("- **%s**%s: %s"
                       % (criterion["id"],
                          " (edge case)" if criterion["edge_case"] else "",
                          criterion["text"]))
    else:
        out.append("## 1. Author only what is missing")
        out.append("Your tests from the previous pass are already on disk and "
                   "the spec is byte-identical to the one they were written "
                   "from, so they still say what you meant. Do not rewrite them.")
        out.append("")
        out.append("Already covered (%d): %s"
                   % (len(brief["already_covered"]),
                      ", ".join(brief["already_covered"]) or "-"))
        out.append("Existing files: %s"
                   % (", ".join(brief["existing_test_files"]) or "-"))
        out.append("")
        if brief["author_for"]:
            out.append("Write tests for these, and only these:")
            covered = set(brief["already_covered"])
            for criterion in brief["acceptance_criteria"]:
                if criterion["id"] in covered:
                    continue
                out.append("- **%s**%s: %s"
                           % (criterion["id"],
                              " (edge case)" if criterion["edge_case"] else "",
                              criterion["text"]))
        else:
            out.append("Every AC is already covered. Author nothing new; go "
                       "straight to step 2.")
    out.append("")

    out.append("## 2. Run everything")
    out.append("`%s` - the full suite, the developer's tests and yours."
               % (brief["commands"]["test"] or "(none authorised)"))
    out.append("")
    out.append("## 3. Mutation spot-check (only if step 2 is green)")
    if brief["mode"] == "differential" and brief["changed_files"]:
        out.append("Mutate what changed since the last pass:")
        out.append("`%s <mutate.py> sabotage --files %s`"
                   % (brief["launcher"], ",".join(brief["changed_files"])))
        out.append("")
        out.append("Changed: %s" % ", ".join(brief["changed_files"]))
    else:
        out.append("`%s <mutate.py> sabotage` - full scope." % brief["launcher"])
    out.append("Then run the suite (it MUST fail), then `restore`. Always "
               "restore, pass or fail.")
    out.append("")
    out.append("## 4. Smoke test (only if 2 and 3 passed)")
    out.append("Boot with `%s`, make one real request, record the response "
               "verbatim, shut it down."
               % (brief["commands"]["boot"] or "(none authorised)"))
    out.append("")
    out.append("## 5. Record what you authored, then write the report")
    out.append("`%s <cf_state.py> qa-record --acs \"<AC IDs your tests cover>\" "
               "--files \"<your test files>\"` - this is what lets the next loop "
               "skip re-authoring. Then write the report." % brief["launcher"])
    out.append("")
    out.append("Python launcher: `%s` (already resolved - do not go looking)"
               % brief["launcher"])
    return "\n".join(out).rstrip() + "\n"


# --- cli -------------------------------------------------------------------

def build_brief(role, base, task_id=None, lens=None):
    if role == "architect":
        return architect_briefing(base, lens, common.load_config(base))
    state = cf_index.load_state(base)
    if role == "developer":
        indices = ensure_index(base, ("requirements", "tasks", "symbols"))
        return developer_briefing(base, task_id, state, indices)
    indices = ensure_index(base, ("requirements",))
    return qa_briefing(base, state, indices)


def main():
    parser = argparse.ArgumentParser(
        prog="cf_brief.py",
        description="Assemble a pre-flight briefing from the derived index.")
    sub = parser.add_subparsers(dest="role", required=True)

    architect = sub.add_parser("architect", help="one lens's requirement slice")
    architect.add_argument("--lens", required=True,
                           choices=sorted(LENS_GUIDANCE), help="the design lens")
    architect.add_argument("--json", action="store_true")

    dev = sub.add_parser("developer", help="one task's briefing")
    dev.add_argument("--task", required=True, help="task id, e.g. T3")
    dev.add_argument("--json", action="store_true")

    qa = sub.add_parser("qa", help="the QA briefing for the current loop")
    qa.add_argument("--json", action="store_true")

    args = parser.parse_args()
    # A briefing carries the spec's exact words, so it must carry their exact
    # characters: a piped stdout on Windows defaults to the ANSI code page,
    # which turned an AC's em dash into U+FFFD for the agent reading it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    base = os.getcwd()
    try:
        brief = build_brief(args.role, base, getattr(args, "task", None),
                            getattr(args, "lens", None))
    except CannotBrief as exc:
        sys.stderr.write("cf_brief: %s\n" % exc)
        return 1

    if args.json:
        print(json.dumps(brief, indent=2, sort_keys=True))
    elif args.role == "architect":
        sys.stdout.write(render_architect(brief))
    elif args.role == "developer":
        sys.stdout.write(render_developer(brief))
    else:
        sys.stdout.write(render_qa(brief))
    return 0


if __name__ == "__main__":
    sys.exit(main())
