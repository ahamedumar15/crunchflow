"""gate.py — every rule of the governance gate, exercised as a real hook subprocess."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import cf, gate, decision, events


class GateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    # -- plumbing ------------------------------------------------------------

    def approve(self):
        cf(self.cwd, "set-stage", "awaiting_approval")
        cf(self.cwd, "approve")

    def path(self, rel):
        return os.path.join(self.cwd, rel.replace("/", os.sep))

    # -- rule 0: state file is sacred ----------------------------------------

    def test_crunchflow_dir_always_denied(self):
        r = gate(self.cwd, self.path(".crunchflow/state.json"))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(decision(r), "deny")

    # -- rule 1: escape hatch ------------------------------------------------

    def test_no_pipeline_src_write_allowed(self):
        r = gate(self.cwd, self.path("src/app.py"))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(decision(r), "allow")

    def test_inactive_pipeline_src_write_logged_as_escape_hatch(self):
        cf(self.cwd, "init", "--idea", "x")
        cf(self.cwd, "end", "--status", "done")
        r = gate(self.cwd, self.path("src/app.py"))
        self.assertEqual(decision(r), "allow")
        self.assertIn("ESCAPE_HATCH", events(self.cwd))

    # -- rule 2: frozen docs -------------------------------------------------

    def test_spec_frozen_during_developer_stage(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "developer")
        r = gate(self.cwd, self.path("docs/02-spec.md"))
        self.assertEqual(decision(r), "deny")
        self.assertIn("frozen", r.stdout)

    def test_spec_editable_while_awaiting_approval(self):
        cf(self.cwd, "init", "--idea", "x")
        cf(self.cwd, "set-stage", "awaiting_approval")
        r = gate(self.cwd, self.path("docs/02-spec.md"))
        self.assertEqual(decision(r), "allow")

    # -- rule 3: the human gate ----------------------------------------------

    def test_src_denied_before_approval(self):
        cf(self.cwd, "init", "--idea", "x")
        r = gate(self.cwd, self.path("src/app.py"))
        self.assertEqual(decision(r), "deny")
        self.assertIn("No approved spec", r.stdout)
        self.assertIn("BLOCKED", events(self.cwd))

    # -- rule 6: QA is an examiner -------------------------------------------

    def test_qa_cannot_write_src(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "qa")
        r = gate(self.cwd, self.path("src/app.py"))
        self.assertEqual(decision(r), "deny")

    def test_qa_cannot_touch_developer_tests(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "qa")
        r = gate(self.cwd, self.path("tests/test_app.py"))
        self.assertEqual(decision(r), "deny")

    def test_qa_own_tests_allowed(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "qa")
        r = gate(self.cwd, self.path("tests/qa/test_adversarial.py"))
        self.assertEqual(decision(r), "allow")

    # -- rules 4+5: developer scope guard ------------------------------------

    def test_src_denied_outside_developer_stage(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()  # stage is now planner
        r = gate(self.cwd, self.path("src/app.py"))
        self.assertEqual(decision(r), "deny")

    def test_developer_allowed_file_passes(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "developer")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t",
           "--files", "src/app.py,tests/test_app.py")
        r = gate(self.cwd, self.path("src/app.py"))
        self.assertEqual(decision(r), "allow")
        self.assertIn("ALLOWED", events(self.cwd))

    def test_developer_out_of_scope_file_denied(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "developer")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t", "--files", "src/app.py")
        r = gate(self.cwd, self.path("src/sneaky.py"))
        self.assertEqual(decision(r), "deny")
        self.assertIn("request-file", r.stdout)

    def test_request_file_grant_unlocks_the_file(self):
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "developer")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t", "--files", "src/app.py")
        cf(self.cwd, "request-file", "src/util.py", "--reason", "shared helper")
        r = gate(self.cwd, self.path("src/util.py"))
        self.assertEqual(decision(r), "allow")

    # -- robustness ----------------------------------------------------------

    def test_path_outside_project_ignored(self):
        outside = os.path.join(self.cwd, "..", "outside.py")
        r = gate(self.cwd, outside)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(decision(r), "allow")

    @unittest.skipUnless(os.name == "nt", "cross-drive paths are a Windows concept")
    def test_cross_drive_path_does_not_crash(self):
        r = gate(self.cwd, "Q:\\somewhere\\else\\app.py")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(decision(r), "allow")

    @unittest.skipUnless(os.path.normcase("A") == "a",
                         "case-folding only applies on a case-insensitive filesystem")
    def test_case_varied_src_path_cannot_bypass_gate(self):
        """On Windows, SRC/app.py IS src/app.py — the gate must not be fooled by case."""
        cf(self.cwd, "init", "--idea", "x")  # active, unapproved: src/ is read-only
        for variant in ("SRC/app.py", "Src/App.py", "src/APP.PY"):
            r = gate(self.cwd, self.path(variant))
            self.assertEqual(decision(r), "deny",
                             "%s bypassed the no-approved-spec gate" % variant)

    @unittest.skipUnless(os.path.normcase("A") == "a",
                         "case-folding only applies on a case-insensitive filesystem")
    def test_case_varied_write_matches_allowed_scope(self):
        """A case variant of an allowed file is the same file and must be allowed."""
        cf(self.cwd, "init", "--idea", "x")
        self.approve()
        cf(self.cwd, "set-stage", "developer")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t", "--files", "src/app.py")
        r = gate(self.cwd, self.path("SRC/App.py"))
        self.assertEqual(decision(r), "allow")

    def test_bom_prefixed_stdin_still_enforced(self):
        """A UTF-8 BOM (e.g. from a PowerShell pipe) must not fail the gate open."""
        payload = chr(0xFEFF) + json.dumps(
            {"tool_name": "Write",
             "tool_input": {"file_path": self.path(".crunchflow/state.json")},
             "cwd": self.cwd})
        r = gate(self.cwd, "", raw_stdin=payload)
        self.assertEqual(decision(r), "deny")

    def test_malformed_stdin_fails_open(self):
        r = gate(self.cwd, "", raw_stdin="this is not json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(decision(r), "allow")

    def test_missing_file_path_ignored(self):
        r = gate(self.cwd, "", raw_stdin=json.dumps(
            {"tool_name": "Write", "tool_input": {}, "cwd": self.cwd}))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(decision(r), "allow")


if __name__ == "__main__":
    unittest.main()
