"""Offline early warning for the lint failures CI keeps catching after the fact.

`ruff` in CI is the authority. But this project has zero dependencies on
purpose, so neither a contributor nor a hook can assume ruff is installed --
and twice now an unused import (F401) and an unused local (F841) have reached
CI because the local suite had nothing to say about them.

This is deliberately conservative: it flags only the unambiguous cases, so it
can under-report relative to ruff but never contradict it. It uses the stdlib
ast module and nothing else.

Cross-checked against ruff 0.16.6 by planting both historical failures in a
real file: ruff reported F401 and F841, and this module named the same two
symbols. On the clean tree both agree there is nothing to report.
"""
import ast
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES = []
for folder in ("scripts", "hooks", "tests"):
    directory = os.path.join(ROOT, folder)
    for name in sorted(os.listdir(directory)):
        if name.endswith(".py"):
            SOURCES.append(os.path.join(folder, name))


def loaded_names(node):
    """Every name read anywhere under this node, nested functions included."""
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
            names.add(child.id)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            names.update(child.names)
        elif isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name):
            names.add(child.value.id)
    return names


def unused_imports(tree, source):
    """F401, roughly: imported and never read in the file."""
    used = loaded_names(tree)
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        line = source.splitlines()[node.lineno - 1]
        if "noqa" in line:
            continue
        for alias in node.names:
            bound = alias.asname or alias.name.split(".")[0]
            if bound != "*" and bound not in used:
                problems.append("line %d: unused import '%s'" % (node.lineno, bound))
    return problems


def own_scope(node):
    """Nodes in this function's OWN scope — not a nested class's or function's.

    `ast.walk` descends into nested definitions, but those are separate scopes.
    A class attribute (`protocol_version = "HTTP/1.1"` on a handler defined
    inside a function) is not a local of the enclosing function, and ruff does
    not flag it — so treating it as one was this helper contradicting the
    linter it exists to anticipate, which is the one thing it promises not to do.

    Reads are still collected across nested scopes, because a closure genuinely
    does use its enclosing function's locals.
    """
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    stack = list(node.body)
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, nested):
            continue                      # a separate scope: do not descend into it
        stack.extend(ast.iter_child_nodes(current))


def unused_locals(tree):
    """F841, conservatively: a plain `name = ...` never read in its function.

    Only single-target plain assignments count. Tuple unpacking, augmented
    assignment, loop variables, with/except bindings and the walrus operator
    are all skipped, because ruff treats several of them as intentional and a
    false positive here would be worse than a miss.
    """
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        used = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                used.add(child.id)
            elif isinstance(child, (ast.Global, ast.Nonlocal)):
                used.update(child.names)
            elif isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name):
                used.add(child.value.id)
        for child in own_scope(node):
            if not isinstance(child, ast.Assign) or len(child.targets) != 1:
                continue
            target = child.targets[0]
            if not isinstance(target, ast.Name):
                continue
            if target.id.startswith("_") or target.id in used:
                continue
            problems.append("line %d: local '%s' assigned in %s() but never used"
                            % (child.lineno, target.id, node.name))
    return problems


class LintTest(unittest.TestCase):
    def test_the_detector_actually_detects(self):
        """A silent no-op checker is worse than no checker."""
        sample = ("import os\nimport json\n\n\n"
                  "def f(path):\n"
                  "    spare = json.dumps({})\n"
                  "    return os.path.basename(path)\n")
        tree = ast.parse(sample)
        self.assertEqual(unused_imports(tree, sample), [],
                         "both imports are used - must not be flagged")
        self.assertEqual(len(unused_locals(tree)), 1)
        self.assertIn("'spare'", unused_locals(tree)[0])

        dead = "import sys" + chr(10) * 3 + "def g():" + chr(10) + "    return 1" + chr(10)
        self.assertEqual(len(unused_imports(ast.parse(dead), dead)), 1)

    def test_a_nested_class_attribute_is_not_a_function_local(self):
        """The regression that caught this: a handler class defined inside a
        function sets `protocol_version`, which the base class reads. ruff does
        not flag it, so neither may this — under-reporting is allowed,
        contradicting ruff is not."""
        sample = ("def serve():\n"
                  "    class Handler:\n"
                  "        protocol_version = 'HTTP/1.1'\n"
                  "    return Handler\n")
        self.assertEqual(unused_locals(ast.parse(sample)), [])

    def test_a_closure_reading_an_outer_local_counts_as_a_use(self):
        """Assignments in nested scopes are skipped, but reads from them are
        still uses — otherwise every captured variable would be flagged."""
        sample = ("def outer():\n"
                  "    captured = 1\n"
                  "    def inner():\n"
                  "        return captured\n"
                  "    return inner\n")
        self.assertEqual(unused_locals(ast.parse(sample)), [])

    def test_a_genuine_unused_local_beside_a_nested_class_is_still_caught(self):
        sample = ("def serve():\n"
                  "    spare = 2\n"
                  "    class Handler:\n"
                  "        protocol_version = 'HTTP/1.1'\n"
                  "    return Handler\n")
        problems = unused_locals(ast.parse(sample))
        self.assertEqual(len(problems), 1)
        self.assertIn("'spare'", problems[0])

    def test_it_would_have_caught_both_failures_that_reached_ci(self):
        """The two real misses, reconstructed: an unused import in a test
        file, and a dead local left behind by extracting a helper."""
        had_unused_import = ("import json" + chr(10) + "import os"
                             + chr(10) * 3 + "def t():"
                             + chr(10) + "    return os.sep" + chr(10))
        problems = unused_imports(ast.parse(had_unused_import), had_unused_import)
        self.assertEqual(len(problems), 1)
        self.assertIn("'json'", problems[0])

        had_dead_local = ("def render(state):" + chr(10)
                          + '    spec_hash = state.get("spec_sha256")' + chr(10)
                          + "    return cards(state)" + chr(10))
        problems = unused_locals(ast.parse(had_dead_local))
        self.assertEqual(len(problems), 1)
        self.assertIn("'spec_hash'", problems[0])

    def test_no_unused_imports_or_locals(self):
        problems = []
        for rel in SOURCES:
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                source = f.read()
            tree = ast.parse(source)
            for problem in unused_imports(tree, source) + unused_locals(tree):
                problems.append("%s %s" % (rel, problem))
        self.assertEqual(problems, [], "ruff will fail CI on:\n  " + "\n  ".join(problems))


if __name__ == "__main__":
    unittest.main()
