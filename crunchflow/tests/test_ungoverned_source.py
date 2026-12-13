"""W9b: during a run, no source code is written outside the governed roots.

The gate governs by path. A source file outside every code and test root was
not code to it, so writing one was allowed with no approval, task scope or QA
rule applying - the hole the benchmark recorded as `ungoverned-root-source`.
W9 keeps the plan inside the roots; rule 2c keeps the writes there. Every test
runs the real gate as a hook subprocess.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
sys.path.insert(0, os.path.join(h.ROOT, "hooks"))
import cf_common  # noqa: E402
import gate  # noqa: E402


class Run(unittest.TestCase):
    """A fresh project with a pipeline, driven through the real gate."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "w9b", "--quick")

    def tearDown(self):
        self._tmp.cleanup()

    def to_developer(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
             "--files", "src/app.py,tests/test_app.py")

    def write(self, rel):
        return h.decision(h.gate(self.cwd, os.path.join(self.cwd, *rel.split("/"))))

    def shell(self, command):
        return h.decision(h.bash_gate(self.cwd, command))


class UngovernedSource(Run):
    # AC-9b.1
    def test_source_outside_the_roots_is_denied_during_the_build(self):
        self.to_developer()
        for rel in ("todo.py", "lib/helper.js", "scripts/build.sh", "docs/example.py",
                    "TODO.PY"):
            with self.subTest(rel):
                self.assertEqual(self.write(rel), "deny")

    def test_through_the_shell_too(self):
        self.to_developer()
        for command in ("echo 'print(1)' > todo.py",
                        "cp src/app.py todo.py",
                        "python -c \"open('todo.py','w').write('x')\"",
                        "tee helper.js < /dev/null"):
            with self.subTest(command):
                self.assertEqual(self.shell(command), "deny")

    def test_the_refusal_is_recorded(self):
        self.to_developer()
        self.write("todo.py")
        blocked = [e for e in h.audit_entries(self.cwd) if e["event"] == "BLOCKED"]
        self.assertTrue(any("todo.py" in e["detail"] and "governed roots" in e["detail"]
                            for e in blocked))

    # AC-9b.2
    def test_every_stage_of_a_run_is_covered(self):
        h.cf(self.cwd, "set-stage", "analyst")
        self.assertEqual(self.write("todo.py"), "deny")
        self.to_developer_from_analyst()
        for stage in ("qa", "release"):
            with self.subTest(stage):
                h.cf(self.cwd, "set-stage", stage, "--force")
                self.assertEqual(self.write("smoke.py"), "deny")

    def to_developer_from_analyst(self):
        h.write_doc(self.cwd, "docs/01-brief.md", "# Brief\nFR-1: a thing\n")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_spec(self.cwd)
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")

    def test_qa_keeps_its_helpers_in_its_own_root(self):
        self.to_developer()
        h.cf(self.cwd, "set-stage", "qa", "--force")
        self.assertEqual(self.write("smoke.py"), "deny")
        self.assertEqual(self.write("tests/qa/smoke.py"), "allow")

    # AC-9b.3
    def test_what_is_not_source_stays_writable(self):
        self.to_developer()
        for rel in ("README.md", "package.json", "requirements.txt", "dashboard.html",
                    "docs/notes.md", "tasks.json", ".gitignore"):
            with self.subTest(rel):
                self.assertEqual(self.write(rel), "allow")

    def test_the_task_scope_is_unchanged_inside_the_roots(self):
        self.to_developer()
        self.assertEqual(self.write("src/app.py"), "allow")
        self.assertEqual(self.write("src/other.py"), "deny")

    def test_a_layout_that_governs_the_file_lets_it_through(self):
        h.cf(self.cwd, "config", "--code-roots", "src,todo.py", "--force")
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
             "--files", "todo.py,tests/test_todo.py")
        self.assertEqual(self.write("todo.py"), "allow")

    # AC-9b.4
    def test_outside_a_run_nothing_changes(self):
        h.cf(self.cwd, "end", "--status", "failed")
        self.assertEqual(self.write("todo.py"), "allow")
        self.assertEqual(self.shell("echo x > helper.js"), "allow")

    def test_a_governed_session_is_unaffected(self):
        with tempfile.TemporaryDirectory() as cwd:
            h.cf(cwd, "govern", "--intent", "tidy", "--scope", "src")
            self.assertEqual(h.decision(h.gate(cwd, os.path.join(cwd, "todo.py"))), "allow")


class CdIntoARoot(Run):
    """AC-9b.5: `cd src && echo x >> app.py` writes src/app.py and nothing else -
    a failed cd stops the `&&` chain - so the gate no longer also reads it as a
    root app.py, which rule 2c would refuse. Every way a cd can fail to leave
    the shell where the text says keeps the old reading, and the refusal."""

    def test_a_cd_and_chain_writes_inside_the_root(self):
        self.to_developer()
        for command in ("cd src && echo x >> app.py",
                        "cd -- src && echo x >> app.py",
                        "cd src && (echo x >> app.py)",
                        "cd src && echo x | tee app.py",
                        "cd src && echo x >> app.py && echo y >> app.py"):
            with self.subTest(command):
                self.assertEqual(self.shell(command), "allow")

    def test_the_other_rules_still_judge_the_narrowed_reading(self):
        self.to_developer()
        self.assertEqual(self.shell("cd src && echo x > other.py"), "deny")

    def test_a_cd_that_may_not_have_happened_keeps_the_root_reading(self):
        self.to_developer()
        for command in ("(cd src); echo x > app.py",
                        "(cd src) && echo x > app.py",
                        "cd src; echo x > app.py",
                        "cd src || true; echo x > app.py",
                        "cd src || echo x > app.py",
                        "cd src & echo x > app.py",
                        "true | cd src && echo x > app.py",
                        "cd src && echo x >> app.py; echo x > app.py",
                        "cd src/missing/.. && echo x > app.py",
                        "cd src && cd .. && echo x > app.py",
                        "cd src && popd && echo x > app.py",
                        "cd src && builtin cd .. && echo x > app.py",
                        "cd src && time cd .. && echo x > app.py",
                        "cd src && eval 'cd ..' && echo x > app.py",
                        "D=..; cd src && $D && echo x > app.py",
                        "up() { cd ..; }; cd src && up && echo x > app.py",
                        "function up { cd ..; }; cd src && up && echo x > app.py",
                        "CDPATH=..; cd src && echo x > app.py",
                        "shopt -s cdable_vars; cd src && echo x > app.py"):
            with self.subTest(command):
                self.assertEqual(self.shell(command), "deny")

    def test_a_symlinked_directory_keeps_the_root_reading(self):
        self.to_developer()
        os.makedirs(os.path.join(self.cwd, "tests"), exist_ok=True)
        try:
            os.symlink(self.cwd, os.path.join(self.cwd, "tests", "up"),
                       target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.assertEqual(self.shell("cd tests/up && echo x > test_app.py"), "deny")

    def test_quoted_text_is_not_a_function_definition(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "qa", "--force")
        self.assertEqual(self.shell("cd tests/qa && echo 'def test_x(): pass' > test_new.py"),
                         "allow")


class OneListOfSourceExtensions(unittest.TestCase):
    def test_the_gate_and_the_planner_checks_agree_on_what_is_source(self):
        """The gate keeps its own copy (it imports nothing from scripts/); the
        copies must not drift, or W9 and W9b disagree about the same file."""
        self.assertEqual(sorted(gate.SOURCE_EXTS), sorted(cf_common.SOURCE_EXTS))


if __name__ == "__main__":
    unittest.main()
