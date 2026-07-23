#!/usr/bin/env python3
"""mutate.py — QA's mutation spot-check (honest naming: ONE random line).

Sabotages one line of one random source file, so QA can prove the test
suite actually notices bugs. Runs entirely outside Claude's Write/Edit
tools, with its own backup + restore, so gate.py's "QA never writes src/"
rule stays absolute.

  python mutate.py sabotage [--dir src] [--seed N]   # backup, flip 1 line
  python mutate.py restore                           # put the original back
  python mutate.py status                            # is a mutation live?

The active mutation is recorded in .crunchflow/mutation.json; the pristine
file is kept in .crunchflow/backups/.
"""
import argparse
import json
import os
import random
import re
import shutil
import sys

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


def candidate_lines(lines):
    """Indexes of lines a mutation can apply to (skip comments/blanks/imports)."""
    out = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//", "/*", "*", "import ", "from ")):
            continue
        for pat, _rep, _desc in MUTATIONS:
            if re.search(pat, line):
                out.append(i)
                break
    return out


def cmd_sabotage(args):
    if os.path.exists(RECORD):
        sys.exit("mutate: a mutation is already live - run 'restore' first.")
    files = []
    for root, _dirs, names in os.walk(args.dir):
        for n in names:
            if n.endswith(EXTS):
                files.append(os.path.join(root, n))
    if not files:
        sys.exit("mutate: no source files found under '%s'." % args.dir)

    rng = random.Random(args.seed)
    rng.shuffle(files)

    for target in files:
        with open(target, "r", encoding="utf-8") as f:
            lines = f.readlines()
        cands = candidate_lines(lines)
        if not cands:
            continue
        line_no = rng.choice(cands)
        original = lines[line_no]
        muts = [(p, r, d) for p, r, d in MUTATIONS if re.search(p, original)]
        pat, rep, desc = rng.choice(muts)
        mutated = re.sub(pat, rep, original, count=1)
        if mutated == original:
            continue

        os.makedirs(BACKUP_DIR, exist_ok=True)
        backup = os.path.join(BACKUP_DIR, os.path.basename(target) + ".bak")
        shutil.copy2(target, backup)

        lines[line_no] = mutated
        with open(target, "w", encoding="utf-8") as f:
            f.writelines(lines)

        record = {
            "file": target.replace("\\", "/"),
            "backup": backup.replace("\\", "/"),
            "line": line_no + 1,
            "original": original.rstrip("\n"),
            "mutated": mutated.rstrip("\n"),
            "mutation": desc,
        }
        os.makedirs(os.path.dirname(RECORD), exist_ok=True)
        with open(RECORD, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)

        print("MUTATION APPLIED - now run the test suite; it MUST fail.")
        print(json.dumps(record, indent=2))
        return

    sys.exit("mutate: no mutable line found in any source file.")


def cmd_restore(_args):
    if not os.path.exists(RECORD):
        sys.exit("mutate: no live mutation to restore.")
    with open(RECORD, "r", encoding="utf-8") as f:
        record = json.load(f)
    shutil.copy2(record["backup"], record["file"])
    os.remove(RECORD)
    print("restored %s (line %d back to original)." % (record["file"], record["line"]))


def cmd_status(_args):
    if os.path.exists(RECORD):
        with open(RECORD, "r", encoding="utf-8") as f:
            print(f.read())
    else:
        print("clean — no live mutation.")


def main():
    p = argparse.ArgumentParser(prog="mutate.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sabotage")
    s.add_argument("--dir", default="src")
    s.add_argument("--seed", type=int, default=None)
    s.set_defaults(fn=cmd_sabotage)

    s = sub.add_parser("restore")
    s.set_defaults(fn=cmd_restore)

    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
