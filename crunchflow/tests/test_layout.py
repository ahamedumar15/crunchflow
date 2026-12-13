"""W9: a plan may not move the build outside the governed roots.

The Phase 1 end-to-end run approved a spec whose app lived at the project root
(`python todo.py list`, `python -m unittest -v test_todo`) under the default
src/ + tests/ layout. The gate classifies by path, so every line of that build
was ungoverned: no approval rule, no task scope, and QA's mutation check found
no code at all. Nothing in the pipeline compared the plan with the layout.

Where it is caught (Option A, chosen at review): a bare, not-yet-built name
such as `python todo.py` is ambiguous at approval - commit 88c717c lets an
approved bare name run from inside a code root once the build puts it there -
so approval notes it and the task list decides. The Planner scoping todo.py at
the root is refused by `set-stage developer` and `start-task`, before a line
of code exists. Approval refuses only what is already unambiguous.

These tests drive the real linter and the real state machine.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_common as common  # noqa: E402

UNAMBIGUOUS_SPEC = h.SPEC_BODY.replace(
    "- Boot: `python src/app.py`", "- Boot: `python app/main.py`")
ROOT_TEST_DIR_SPEC = h.SPEC_BODY.replace(
    "python -m unittest discover -s tests", "python -m unittest discover -s .")
ROOT_APP_SPEC = h.SPEC_BODY.replace(
    "- Boot: `python src/app.py`", "- Boot: `python todo.py list`").replace(
    "- Tests: `python -m unittest discover -s tests`",
    "- Tests: `python -m unittest -v test_todo`")

TASKS = """# Tasks

## T1: thing
- **Covers:** FR-1
- **Test criteria:** AC-1.1
- **Allowed files:** %s
"""


class CommandTargets(unittest.TestCase):
    """AC-9.1 - what a boot or test command actually runs."""

    def test_the_files_and_directories_a_command_runs(self):
        cases = {
            "python todo.py list": [("todo.py", "file")],
            "python src/app.py": [("src/app.py", "file")],
            "node src/index.js": [("src/index.js", "file")],
            "python -m unittest -v test_todo": [("test_todo.py", "file")],
            "python -m unittest tests.test_app": [("tests/test_app.py", "file")],
            "python -m unittest discover -s tests": [("tests", "dir")],
            "python -m unittest discover -s .": [(".", "dir")],
            "py -3 -m unittest discover -s tests -p 'test_*.py'": [("tests", "dir")],
            "python -m pytest tests/test_x.py::test_a": [("tests/test_x.py", "file")],
            "python -m pytest -k smoke tests": [("tests", "dir")],
        }
        for command, expected in cases.items():
            with self.subTest(command):
                self.assertEqual(common.command_targets(command), expected)

    def test_a_command_that_names_no_file_yields_nothing(self):
        for command in ("npm test", "go test ./...", "mvn test", "python -m pytest",
                        "python -m http.server 8000"):
            with self.subTest(command):
                self.assertEqual(common.command_targets(command), [])

    def test_paths_outside_the_project_are_not_judged(self):
        for command in ("python /usr/lib/x.py", "python C:/tools/x.py",
                        "python ../elsewhere/x.py", "curl https://x.test/a.py"):
            with self.subTest(command):
                self.assertEqual(common.command_targets(command), [])

    def test_a_bare_unbuilt_name_is_a_note_not_a_finding(self):
        with tempfile.TemporaryDirectory() as cwd:
            findings, notes = common.layout_report(
                {"boot": "python todo.py list", "test": "python -m unittest -v test_todo"},
                cwd=cwd)
        self.assertEqual(findings, [])
        self.assertEqual(len(notes), 2)
        self.assertIn("'todo.py'", notes[0] + notes[1])

    def test_an_existing_file_or_a_built_artefact_is_not_judged(self):
        with tempfile.TemporaryDirectory() as cwd:
            open(os.path.join(cwd, "run.sh"), "w").close()
            findings, notes = common.layout_report(
                {"boot": "./build/app", "test": "bash run.sh test"}, cwd=cwd)
        self.assertEqual((findings, notes), ([], []))

    def test_only_source_files_outside_the_roots_count_for_a_task(self):
        found = common.layout_findings(
            tasks=[("T1", ["todo.py", "requirements.txt", "package.json", "src/a.py",
                           "tests/test_a.py", "docs/notes.md"])])
        self.assertEqual(len(found), 1)
        self.assertIn("'todo.py'", found[0])


class LayoutInThePipeline(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "layout", "--quick")

    def tearDown(self):
        self._tmp.cleanup()

    def to_gate(self, spec):
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", "# Brief\nFR-1: a thing\n")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_spec(self.cwd, spec)
        h.cf(self.cwd, "set-stage", "awaiting_approval")

    # AC-9.2 --------------------------------------------------------------

    def test_the_linter_passes_a_governed_layout(self):
        self.to_gate(h.SPEC_BODY)
        report = h.lint_json(self.cwd)
        self.assertEqual(report["layout"]["status"], "pass")

    def test_the_linter_fails_a_spec_that_runs_code_outside_the_roots(self):
        self.to_gate(UNAMBIGUOUS_SPEC)
        result = h.lint(self.cwd)
        self.assertEqual(result.returncode, 1)
        self.assertIn("LAYOUT: FAIL", result.stdout)
        report = h.lint_json(self.cwd)
        self.assertEqual(len(report["layout"]["findings"]), 1)
        self.assertIn("'app/main.py'", report["layout"]["detail"])

    def test_the_linter_fails_a_test_directory_outside_the_roots(self):
        self.to_gate(ROOT_TEST_DIR_SPEC)
        self.assertEqual(h.lint_json(self.cwd)["layout"]["status"], "fail")

    def test_the_linter_notes_a_bare_unbuilt_name(self):
        self.to_gate(ROOT_APP_SPEC)
        report = h.lint_json(self.cwd)
        self.assertEqual(report["layout"]["status"], "pass")
        self.assertEqual(len(report["layout"]["notes"]), 2)
        self.assertIn("note:", h.lint(self.cwd).stdout)

    def test_layout_is_not_a_spec_score_point(self):
        """The ten-point arithmetic the Judge and the gate report rely on is
        unchanged: layout gates, it does not score."""
        self.to_gate(ROOT_APP_SPEC)
        governed = h.lint_json(self.cwd)
        self.assertEqual(governed["measured_max"], 6)
        self.assertEqual(len(governed["checks"]), 6)

    def test_the_linter_reads_the_task_list_too(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS % "`todo.py`, `tests/test_todo.py`")
        report = h.lint_json(self.cwd)
        self.assertEqual(report["layout"]["status"], "fail")
        self.assertIn("task T1 allows 'todo.py'", report["layout"]["detail"])

    # AC-9.3 --------------------------------------------------------------

    def test_approve_refuses_a_spec_that_runs_code_outside_the_roots(self):
        self.to_gate(UNAMBIGUOUS_SPEC)
        result = h.cf(self.cwd, "approve", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the governed roots", result.stderr)
        self.assertIn("'app/main.py'", result.stderr)
        state = h.read_state(self.cwd)
        self.assertFalse(state.get("spec_approved"))
        self.assertEqual(state["stage"], "awaiting_approval")
        self.assertNotIn("SPEC_APPROVED", h.events(self.cwd))

    def test_approve_refuses_a_test_directory_outside_the_roots(self):
        self.to_gate(ROOT_TEST_DIR_SPEC)
        self.assertNotEqual(h.cf(self.cwd, "approve", check=False).returncode, 0)

    def test_a_human_layout_change_is_the_way_through(self):
        """The remedy the refusal names really works: govern the files."""
        self.to_gate(UNAMBIGUOUS_SPEC)
        h.cf(self.cwd, "config", "--code-roots", "src,app", "--force")
        result = h.cf(self.cwd, "approve", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(h.read_state(self.cwd)["spec_approved"])

    def test_a_governed_spec_approves_exactly_as_before(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        self.assertTrue(h.read_state(self.cwd)["spec_approved"])

    # AC-9.4 --------------------------------------------------------------

    def test_the_build_cannot_start_on_tasks_outside_the_roots(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS % "`todo.py`, `tests/test_todo.py`")
        result = h.cf(self.cwd, "set-stage", "developer", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the governed roots", result.stderr)
        self.assertEqual(h.read_state(self.cwd)["stage"], "planner")

    def test_tasks_inside_the_roots_start_as_before(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md",
                    TASKS % "`src/app.py`, `tests/test_app.py`, `requirements.txt`")
        h.cf(self.cwd, "set-stage", "developer")
        self.assertEqual(h.read_state(self.cwd)["stage"], "developer")

    # AC-9.5 / AC-9.6 -----------------------------------------------------

    def test_start_task_refuses_source_outside_the_roots(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        result = h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
                      "--files", "todo.py,tests/test_todo.py", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("'todo.py'", result.stderr)
        self.assertIsNone(h.read_state(self.cwd).get("current_task"))

    def test_start_task_still_takes_a_root_manifest(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
             "--files", "src/app.py,tests/test_app.py,requirements.txt")
        self.assertIn("requirements.txt",
                      h.read_state(self.cwd)["current_task"]["allowed_files"])

    def test_a_scope_grant_cannot_reach_outside_the_roots(self):
        self.to_gate(h.SPEC_BODY)
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x", "--files", "src/app.py")
        refused = h.cf(self.cwd, "request-file", "helper.py", "--reason", "x", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("'helper.py'", refused.stderr)
        granted = h.cf(self.cwd, "request-file", "setup.cfg", "--reason", "x", check=False)
        self.assertEqual(granted.returncode, 0, granted.stderr)

    # AC-9.7 --------------------------------------------------------------

    def test_other_presets_are_judged_by_their_own_roots(self):
        h.cf(self.cwd, "reset", "--force")
        h.cf(self.cwd, "config", "--preset", "node")
        h.cf(self.cwd, "init", "--idea", "node layout", "--quick")
        spec = h.SPEC_BODY.replace("python src/app.py", "node lib/server.js").replace(
            "python -m unittest discover -s tests", "npm test")
        self.to_gate(spec)
        self.assertEqual(h.lint_json(self.cwd)["layout"]["status"], "pass")
        h.cf(self.cwd, "approve")

    # AC-9.8: the regression that found it --------------------------------

    def test_the_phase1_e2e_plan_is_stopped_before_any_code_exists(self):
        """The real run's spec (bare root names) and task list (todo.py and
        test_todo.py at the root): approval notes it, the build cannot start."""
        self.to_gate(ROOT_APP_SPEC)
        self.assertEqual(h.lint_json(self.cwd)["layout"]["status"], "pass")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS % "`todo.py`, `test_todo.py`")
        self.assertEqual(h.lint_json(self.cwd)["layout"]["status"], "fail")
        refused = h.cf(self.cwd, "set-stage", "developer", check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("'todo.py'", refused.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.cwd, "todo.py")))

    def test_the_same_names_built_under_a_code_root_go_through(self):
        """And the 88c717c pattern still works end to end: the bare name,
        built under src/, runs from there."""
        self.to_gate(ROOT_APP_SPEC)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md",
                    TASKS % "`src/todo.py`, `tests/test_todo.py`")
        h.cf(self.cwd, "set-stage", "developer")
        self.assertEqual(h.read_state(self.cwd)["stage"], "developer")


if __name__ == "__main__":
    unittest.main()
