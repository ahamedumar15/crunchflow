#!/usr/bin/env python3
"""mutate.py — QA's mutation spot-check (honest naming: ONE random line).

Sabotages one line of one random source file, so QA can prove the test
suite actually notices bugs. Runs entirely outside Claude's Write/Edit
tools, with its own backup + restore, so gate.py's "QA never writes src/"
rule stays absolute.

  python mutate.py sabotage [--dir src] [--seed N]   # backup, flip 1 line
      (--dir defaults to the project's configured code roots, so it finds the
       code in a Java or Node layout as readily as in src/)
  python mutate.py check [--timeout N]              # run the approved tests with the
                                                     # mutation live: CAUGHT or SURVIVED
  python mutate.py restore                           # put the original back
  python mutate.py status                            # is a mutation live?

The active mutation is recorded in .crunchflow/mutation.json; the pristine
file is kept in .crunchflow/backups/, named after the file's full relative
path so that two files called app.py cannot clobber each other's backup.

Order matters: the backup is copied and the record written BEFORE the source
file is touched. A crash or Ctrl-C mid-sabotage then leaves a restorable
record, never sabotaged code that nothing knows about.
"""
import argparse
import json
import os
import random
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cf_common as common  # noqa: E402  (sys.path must be set before this import)

EXTS = (".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cs", ".java", ".go", ".rb")
BACKUP_DIR = os.path.join(".crunchflow", "backups")
RECORD = os.path.join(".crunchflow", "mutation.json")

# (pattern, replacement, description) — first match on the chosen line wins.
MUTATIONS = [
    (r"<=", ">", "<= flipped to >"),
    (r">=", "<", ">= flipped to <"),
    (r"==", "!=", "== flipped to !="),
    (r"!=", "==", "!= flipped to =="),
    (r"(?<![<>=!])<(?!=)", ">=", "< flipped to >="),
    (r"(?<![<>=!])>(?!=)", "<=", "> flipped to <="),
    (r"\bTrue\b", "False", "True flipped to False"),
    (r"\bFalse\b", "True", "False flipped to True"),
    (r"\btrue\b", "false", "true flipped to false"),
    (r"\bfalse\b", "true", "false flipped to true"),
    (r"\band\b", "or", "and flipped to or"),
    (r"\bor\b", "and", "or flipped to and"),
    (r"&&", "||", "&& flipped to ||"),
    (r"\|\|", "&&", "|| flipped to &&"),
    (r"(?<![+\-*/=])\+(?![+=])", "-", "+ flipped to -"),
    (r"(?<![+\-*/=])-(?![-=>])", "+", "- flipped to +"),
]


def backup_name(target):
    """A backup filename unique per relative path, not merely per basename."""
    rel = os.path.relpath(target).replace(os.sep, "/").lstrip("./")
    return rel.replace("/", "__") + ".bak"


def write_record(record):
    os.makedirs(os.path.dirname(RECORD), exist_ok=True)
    with open(RECORD, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2)


# Token types that are text, not behaviour: a mutant inside one changes what a
# program SAYS, not what it does, and a suite that fails to notice is not a
# suite that misses bugs. FSTRING_MIDDLE/TSTRING_MIDDLE are the literal parts
# of an f/t-string; its {expressions} stay code.
PY_TEXT_TOKENS = {"STRING", "COMMENT", "FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END",
                  "TSTRING_START", "TSTRING_MIDDLE", "TSTRING_END"}
HASH_COMMENT_EXTS = (".py", ".rb")


def _blank(lines, spans):
    """`lines` with every (row, col_start, col_end) span replaced by spaces.
    Lengths are kept, so a match in the blanked text is a column in the real one."""
    out = [list(line) for line in lines]
    for row, start, end in spans:
        for col in range(start, min(end, len(out[row]))):
            if out[row][col] != "\n":
                out[row][col] = " "
    return ["".join(chars) for chars in out]


def _python_text_spans(lines):
    import io
    import tokenize
    spans = []
    tokens = tokenize.generate_tokens(io.StringIO("".join(lines)).readline)
    for tok in tokens:
        if tokenize.tok_name.get(tok.type) not in PY_TEXT_TOKENS:
            continue
        (srow, scol), (erow, ecol) = tok.start, tok.end
        for row in range(srow - 1, erow):
            start = scol if row == srow - 1 else 0
            end = ecol if row == erow - 1 else len(lines[row])
            spans.append((row, start, end))
    return spans


def _scanned_text_spans(lines, ext):
    """Strings and comments for the C-like languages (and a Python file that
    does not tokenize): quotes with backslash escapes, `//`, `/* */`, `#`."""
    hash_comments = ext in HASH_COMMENT_EXTS
    spans = []
    quote, block = None, False
    for row, line in enumerate(lines):
        col, start = 0, 0 if (quote or block) else None
        while col < len(line):
            ch = line[col]
            if block:
                if line.startswith("*/", col):
                    spans.append((row, start, col + 2))
                    block, start = False, None
                    col += 2
                    continue
            elif quote:
                if ch == "\\":
                    col += 2
                    continue
                if ch == quote:
                    spans.append((row, start, col + 1))
                    quote, start = None, None
            elif line.startswith("//", col) and not hash_comments or \
                    ch == "#" and hash_comments:
                spans.append((row, col, len(line)))
                break
            elif line.startswith("/*", col) and not hash_comments:
                block, start = True, col
                col += 2
                continue
            elif ch in "'\"`":
                quote, start = ch, col
            col += 1
        if (quote or block) and start is not None:
            spans.append((row, start, len(line)))
    return spans


def code_view(lines, ext):
    """`lines` with every string, docstring and comment blanked out."""
    if ext == ".py":
        try:
            return _blank(lines, _python_text_spans(lines))
        except (SyntaxError, ValueError, IndentationError):
            pass                                # not valid Python: scan it instead
    return _blank(lines, _scanned_text_spans(lines, ext))


def code_mutations(code_line):
    """The mutations that match CODE on a line (its text already blanked)."""
    return [(p, r, d) for p, r, d in MUTATIONS if re.search(p, code_line)]


# `if __name__ == "__main__":` flipped to `!=` runs the entry point on import:
# a server starts and the suite hangs rather than failing. A spot-check that
# hangs proves nothing about the suite, so the guard is never a candidate.
MAIN_GUARD_RE = re.compile(r"""^\s*if\s+__name__\s*[!=]=\s*['"]__main__['"]\s*:""")


def candidate_lines(lines, ext=".py"):
    """Indexes of lines a mutation can apply to: an operator in code, never in a
    string, docstring or comment, never on an import or the __main__ guard."""
    out = []
    for i, (line, code) in enumerate(zip(lines, code_view(lines, ext))):
        stripped = line.strip()
        if not code.strip() or stripped.startswith(("import ", "from ")) \
                or MAIN_GUARD_RE.match(line):
            continue
        if code_mutations(code):
            out.append(i)
    return out


def apply_in_code(original, code, pattern, replacement):
    """`original` with the first CODE match of `pattern` replaced."""
    m = re.search(pattern, code)
    if m is None:
        return original
    return original[:m.start()] + replacement + original[m.end():]


def code_roots(explicit):
    """Where the project's code actually lives (config, unless told otherwise)."""
    if explicit:
        return [explicit]
    roots = common.load_config().get("code_roots") or ["src"]
    return [os.path.join(*root.split("/")) for root in roots]


def preferred_files(raw, available):
    """The --files subset that actually exists, in the order given."""
    if not raw:
        return []
    wanted = []
    for piece in raw.split(","):
        rel = piece.strip().replace("\\", "/").lstrip("./")
        if not rel:
            continue
        for path in available:
            if path.replace(os.sep, "/").lstrip("./") == rel:
                wanted.append(path)
                break
    return wanted


def not_code_files(raw, preferred):
    """The --files entries that are not among the code files found."""
    if not raw:
        return []
    found = {p.replace(os.sep, "/").lstrip("./") for p in preferred}
    named = [piece.strip().replace("\\", "/").lstrip("./") for piece in raw.split(",")]
    return [n for n in named if n and n not in found]


def cmd_sabotage(args):
    if os.path.exists(RECORD):
        sys.exit("mutate: a mutation is already live - run 'restore' first.")
    roots = code_roots(args.dir)
    files = []
    for base in roots:
        for root, _dirs, names in os.walk(base):
            for n in names:
                if n.endswith(EXTS):
                    files.append(os.path.join(root, n))
    if not files:
        sys.exit("mutate: no source files found under %s. If the code lives "
                 "elsewhere, set the roots: cf_state.py config --code-roots ..."
                 % ", ".join("'%s'" % r for r in roots))

    rng = random.Random(args.seed)
    rng.shuffle(files)

    # On a heal loop QA mutates what actually changed - that is where a
    # regression would be. The narrowing is a PREFERENCE, never a restriction:
    # if nothing in the named files carries a mutable line, the spot-check
    # widens to the whole code base rather than silently not happening. A loop
    # that skipped the mutation check would be a loop that stopped proving the
    # suite can fail, which is the entire point of the exercise.
    scope = "all"
    preferred = preferred_files(args.files, files)
    if preferred:
        files = preferred + [f for f in files if f not in preferred]
        scope = "preferred"
    # Named files that are not code (a test file, a template) cannot be
    # mutated - mutation tests the suite against the CODE. Say so, rather than
    # quietly mutating something else and letting the record imply otherwise.
    not_code = not_code_files(args.files, preferred)
    if not_code:
        print("note: --files named %s, which %s not code under %s; mutating code instead."
              % (", ".join(not_code), "is" if len(not_code) == 1 else "are",
                 ", ".join(r.replace(os.sep, "/") for r in roots)))

    for target in files:
        with open(target, "r", encoding="utf-8") as f:
            lines = f.readlines()
        ext = os.path.splitext(target)[1].lower()
        code = code_view(lines, ext)
        cands = candidate_lines(lines, ext)
        if not cands:
            continue
        line_no = rng.choice(cands)
        original = lines[line_no]
        pat, rep, desc = rng.choice(code_mutations(code[line_no]))
        mutated = apply_in_code(original, code[line_no], pat, rep)
        if mutated == original:
            continue

        os.makedirs(BACKUP_DIR, exist_ok=True)
        backup = os.path.join(BACKUP_DIR, backup_name(target))
        shutil.copy2(target, backup)

        record = {
            "file": target.replace("\\", "/"),
            "backup": backup.replace("\\", "/"),
            "line": line_no + 1,
            "original": original.rstrip("\n"),
            "mutated": mutated.rstrip("\n"),
            "mutation": desc,
            # Honest about which pool this came from: a heal loop that asked
            # for changed files and got a mutation somewhere else should say so
            # in the QA report rather than imply it spot-checked the change.
            "scope": ("changed files" if scope == "preferred"
                      and target in preferred
                      else "all code (no mutable line in the named files)"
                      if scope == "preferred" else "all code"),
        }
        if not_code:
            record["scope"] += " - named but not code under the code roots: %s" \
                % ", ".join(not_code)
        # Record first. A crash between here and the write leaves a
        # restorable record, which is recoverable; the reverse order leaves
        # sabotaged code with nothing pointing at it, which is not.
        record["applied"] = False
        write_record(record)

        lines[line_no] = mutated
        with open(target, "w", encoding="utf-8") as f:
            f.writelines(lines)

        record["applied"] = True
        write_record(record)

        print("MUTATION APPLIED - now run the test suite; it MUST fail.")
        print(json.dumps(record, indent=2))
        return

    sys.exit("mutate: no mutable line found in any source file.")


def cmd_check(args):
    """Run the approved test command with the mutation live, and record it.

    The suite failing is the good outcome: CAUGHT. Passing is SURVIVED, and
    `set-stage release` refuses code whose latest spot-check survived (IMP-3).
    The record is measured by the plugin, not reported by QA.
    """
    import cf_verify
    if not os.path.exists(RECORD):
        sys.exit("mutate: no live mutation - run 'mutate.py sabotage' first.")
    with open(RECORD, "r", encoding="utf-8") as f:
        record = json.load(f)
    try:
        evidence = cf_verify.measure("mutation", args.timeout, extra={
            "file": record.get("file"), "line": record.get("line"),
            "mutation": record.get("mutation")})
    except cf_verify.CannotVerify as exc:
        sys.exit("mutate: %s." % exc)
    if evidence["timed_out"]:
        outcome = "INCONCLUSIVE"
    else:
        outcome = "CAUGHT" if evidence["exit_code"] != 0 else "SURVIVED"
    evidence["outcome"] = outcome
    cf_verify.record(evidence, "MUTATION_CHECK", outcome)
    print("MUTATION %s - %s line %s (%s); suite exit %s. Log: %s"
          % (outcome, record.get("file"), record.get("line"), record.get("mutation"),
             "timeout" if evidence["timed_out"] else evidence["exit_code"],
             evidence["log"]))
    print("Now restore: python mutate.py restore")
    if outcome != "CAUGHT":
        sys.exit(1)


def cmd_restore(_args):
    if not os.path.exists(RECORD):
        sys.exit("mutate: no live mutation to restore.")
    with open(RECORD, "r", encoding="utf-8") as f:
        record = json.load(f)
    if not os.path.exists(record["backup"]):
        sys.exit("mutate: backup %s is gone - restore by hand from version control."
                 % record["backup"])
    shutil.copy2(record["backup"], record["file"])
    os.remove(RECORD)
    how = "applied" if record.get("applied", True) else "pending (never applied)"
    print("restored %s (line %d back to original; the mutation was %s)."
          % (record["file"], record["line"], how))


def cmd_status(_args):
    if os.path.exists(RECORD):
        with open(RECORD, "r", encoding="utf-8") as f:
            record = json.load(f)
        if not record.get("applied", True):
            print("PENDING mutation record (interrupted, or never applied) - "
                  "run 'restore' to clear it safely.")
        print(json.dumps(record, indent=2))
    else:
        print("clean — no live mutation.")


def main():
    p = argparse.ArgumentParser(prog="mutate.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sabotage")
    s.add_argument("--dir", default=None,
                   help="one root to sabotage (default: the configured code roots)")
    s.add_argument("--seed", type=int, default=None)
    s.add_argument("--files", default=None,
                   help="comma-separated paths to try first (a heal loop "
                        "mutates what changed); widens to all code if none of "
                        "them carry a mutable line, and the record says so")
    s.set_defaults(fn=cmd_sabotage)

    s = sub.add_parser("check")
    s.add_argument("--timeout", type=int, default=900)
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("restore")
    s.set_defaults(fn=cmd_restore)

    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
