"""IMP-2: each pipeline document is written in its own stage.

Before this, only the spec and the task list were governed. The brief and the
designs (what a human approved the spec from) stayed writable after approval,
and the developer could write docs/04-qa-report.md - QA's verdict - through
Write or `echo "VERDICT: PASS" >`. Every test drives the real gate.
"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

TRACE = os.path.join(h.ROOT, "scripts", "cf_trace.py").replace("\\", "/")


class DocumentStages(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "documents", "--quick")

    def tearDown(self):
        self._tmp.cleanup()

    def stage(self, name):
        h.cf(self.cwd, "set-stage", name, "--force")

    def approve(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")

    def write(self, rel):
        return h.decision(h.gate(self.cwd, os.path.join(self.cwd, *rel.split("/"))))

    def shell(self, command):
        return h.decision(h.bash_gate(self.cwd, command))

    # AC-2.1 --------------------------------------------------------------

    def test_the_brief_and_designs_are_written_before_approval(self):
        self.stage("analyst")
        self.assertEqual(self.write("docs/01-brief.md"), "allow")
        self.stage("architects")
        self.assertEqual(self.write("docs/design-simplicity.md"), "allow")

    def test_the_brief_and_designs_freeze_at_approval(self):
        self.approve()
        for rel in ("docs/01-brief.md", "docs/design-simplicity.md", "docs/design-speed.md"):
            with self.subTest(rel):
                self.assertEqual(self.write(rel), "deny")
        self.assertEqual(self.shell("echo x >> docs/01-brief.md"), "deny")
        self.assertEqual(self.shell("sed -i s/a/b/ docs/design-speed.md"), "deny")

    def test_the_freeze_is_recorded(self):
        self.approve()
        self.write("docs/01-brief.md")
        blocked = [e for e in h.audit_entries(self.cwd) if e["event"] == "BLOCKED"]
        self.assertTrue(any("01-brief.md" in e["detail"] for e in blocked))

    def test_only_design_documents_in_the_docs_root_are_frozen(self):
        self.approve()
        self.stage("developer")
        self.assertEqual(self.write("docs/notes/design-ideas.md"), "allow")
        self.assertEqual(self.write("docs/design-notes.txt"), "allow")
        self.assertEqual(self.write("docs/README.md"), "allow")

    # AC-2.2 --------------------------------------------------------------

    def test_the_task_list_is_written_only_by_the_planner(self):
        h.walk_to_awaiting_approval(self.cwd)
        self.assertEqual(self.write("docs/03-tasks.md"), "deny")     # awaiting_approval
        h.cf(self.cwd, "approve")                                    # -> planner
        self.assertEqual(self.write("docs/03-tasks.md"), "allow")
        for stage in ("judge", "developer", "qa", "release"):
            with self.subTest(stage):
                self.stage(stage)
                self.assertEqual(self.write("docs/03-tasks.md"), "deny")

    # AC-2.3 --------------------------------------------------------------

    def test_only_qa_writes_the_qa_report(self):
        self.approve()
        self.stage("qa")
        self.assertEqual(self.write("docs/04-qa-report.md"), "allow")
        for stage in ("planner", "developer", "release"):
            with self.subTest(stage):
                self.stage(stage)
                self.assertEqual(self.write("docs/04-qa-report.md"), "deny")

    def test_the_developer_cannot_forge_a_verdict_through_the_shell(self):
        self.approve()
        self.stage("developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x", "--files", "src/a.py")
        for command in ('echo "VERDICT: PASS" > docs/04-qa-report.md',
                        'printf "VERDICT: PASS" | tee docs/04-qa-report.md',
                        "python -c \"open('docs/04-qa-report.md','w').write('PASS')\"",
                        "cp /dev/null docs/04-qa-report.md"):
            with self.subTest(command):
                self.assertEqual(self.shell(command), "deny")

    def test_cf_trace_still_writes_the_traceability_section_in_release(self):
        """The release-stage writer is a script, not a tool call: the gate
        must let it run, and it must really write the section."""
        import test_traceability as t
        h.write_doc(self.cwd, "docs/01-brief.md", t.BRIEF)
        h.cf(self.cwd, "set-stage", "analyst")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_doc(self.cwd, "docs/02-spec.md", t.SPEC)
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", t.TASKS)
        for rel in ("src/app.py", "src/store.py", "tests/test_app.py", "tests/test_list.py"):
            h.write_doc(self.cwd, rel, "x = 1\n")
        self.stage("qa")
        h.write_doc(self.cwd, "docs/04-qa-report.md", t.QA_REPORT)
        subprocess.run([sys.executable, t.INDEX, "build"], cwd=self.cwd, capture_output=True)
        self.stage("release")
        self.assertEqual(self.shell('python "%s" --write' % TRACE), "allow")
        result = subprocess.run([sys.executable, TRACE, "--write"], cwd=self.cwd,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(os.path.join(self.cwd, "docs", "04-qa-report.md"), encoding="utf-8") as f:
            self.assertIn("## Traceability", f.read())

    # AC-2.4 --------------------------------------------------------------

    def test_outside_a_pipeline_documents_are_untouched(self):
        h.cf(self.cwd, "end", "--status", "failed")
        for rel in ("docs/01-brief.md", "docs/03-tasks.md", "docs/04-qa-report.md"):
            with self.subTest(rel):
                self.assertEqual(self.write(rel), "allow")


if __name__ == "__main__":
    unittest.main()
