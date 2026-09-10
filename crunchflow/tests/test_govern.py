"""Governed sessions — the gate applied to ordinary work in an existing repo.

Until now the governance layer only switched on during a full greenfield
pipeline, which is not what anybody's real work looks like. A governed session
has no analyst, no spec and no stages: just a declared scope, and a complete
record of every write.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import (audit_entries, bash_gate, cf, dashboard, decision, events,
                     gate, read_state)


class GovernTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, rel):
        return os.path.join(self.cwd, rel.replace("/", os.sep))

    def start(self, scope="src/api,tests/api", intent="add rate limiting"):
        args = ["govern", "--intent", intent]
        if scope:
            args += ["--scope", scope]
        return cf(self.cwd, *args)

    def session(self):
        return read_state(self.cwd)["governed"]

    # -- starting and stopping -----------------------------------------------

    def test_session_records_intent_scope_and_layout(self):
        out = self.start().stdout
        self.assertIn("scope locked to", out)
        session = self.session()
        self.assertTrue(session["active"])
        self.assertEqual(session["intent"], "add rate limiting")
        self.assertEqual(session["scope"], ["src/api", "tests/api"])
        self.assertEqual(read_state(self.cwd)["config"]["code_roots"], ["src"])
        self.assertIn("SESSION_STARTED", events(self.cwd))

    def test_session_and_pipeline_are_mutually_exclusive(self):
        self.start()
        r = cf(self.cwd, "init", "--idea", "something else", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("governed session is running", r.stderr)
        cf(self.cwd, "govern-end")
        cf(self.cwd, "init", "--idea", "something else")
        r = cf(self.cwd, "govern", "--intent", "sneak one in", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("pipeline is active", r.stderr)

    def test_a_second_session_is_refused(self):
        self.start()
        r = cf(self.cwd, "govern", "--intent", "another", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already running", r.stderr)

    def test_pipeline_machinery_is_refused_during_a_session(self):
        """A session has no stages, so driving the state machine is a category
        error - and would apply pipeline rules to a run with no approved spec."""
        self.start()
        for args in (["set-stage", "developer"], ["approve"], ["spec-score", "9"],
                     ["start-task", "--id", "T1", "--title", "t", "--files", "src/a.py"],
                     ["qa-loop"]):
            r = cf(self.cwd, *args, check=False)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn("governed session is running", r.stderr)

    def test_govern_end_reports_what_happened(self):
        self.start()
        gate(self.cwd, self.path("src/api/upload.py"))
        gate(self.cwd, self.path("src/billing/charge.py"))
        out = cf(self.cwd, "govern-end").stdout
        self.assertIn("files written   1", out)
        self.assertIn("writes denied   1", out)
        session = self.session()
        self.assertFalse(session["active"])
        self.assertEqual(session["files_touched"], ["src/api/upload.py"])
        self.assertIn("SESSION_ENDED", events(self.cwd))

    def test_govern_end_without_a_session_errors(self):
        cf(self.cwd, "init", "--idea", "x")
        r = cf(self.cwd, "govern-end", check=False)
        self.assertNotEqual(r.returncode, 0)


    # -- what the gate actually enforces during a session --------------------

    def test_in_scope_writes_are_allowed_and_recorded(self):
        self.start()
        for rel in ("src/api/upload.py", "tests/api/test_upload.py"):
            self.assertEqual(decision(gate(self.cwd, self.path(rel))), "allow", rel)
        details = [e["detail"] for e in audit_entries(self.cwd)
                   if e["event"] == "ALLOWED"]
        self.assertTrue(all(d.startswith("session ") for d in details), details)
        self.assertEqual(len(details), 2)

    def test_out_of_scope_code_is_denied(self):
        self.start()
        r = gate(self.cwd, self.path("src/billing/charge.py"))
        self.assertEqual(decision(r), "deny")
        self.assertIn("outside this governed session's scope", r.stdout)
        self.assertIn("BLOCKED", events(self.cwd))

    def test_bash_writes_obey_the_session_scope(self):
        self.start()
        self.assertEqual(
            decision(bash_gate(self.cwd, "echo x > src/billing/charge.py")), "deny")
        self.assertEqual(
            decision(bash_gate(self.cwd, "echo x >> src/api/upload.py")), "allow")
        self.assertEqual(
            decision(bash_gate(self.cwd, "python -m pytest tests/")), "allow")

    def test_files_outside_the_code_roots_stay_writable_but_logged(self):
        """A scope fences code and tests. Notes, configs and READMEs are not
        what the scope guard is for, but the session still records them."""
        self.start()
        self.assertEqual(decision(gate(self.cwd, self.path("README.md"))), "allow")
        self.assertTrue(any("README.md" in (e.get("detail") or "")
                            for e in audit_entries(self.cwd)))

    def test_an_unrestricted_session_denies_nothing_but_records_everything(self):
        out = self.start(scope=None).stdout
        self.assertIn("audit only", out)
        for rel in ("src/anywhere.py", "tests/whatever.py", "notes.txt"):
            self.assertEqual(decision(gate(self.cwd, self.path(rel))), "allow", rel)
        self.assertEqual(
            sum(1 for e in audit_entries(self.cwd) if e["event"] == "ALLOWED"), 3)

    def test_request_file_widens_the_scope_within_a_budget(self):
        self.start()
        self.assertEqual(decision(gate(self.cwd, self.path("src/billing/charge.py"))),
                         "deny")
        out = cf(self.cwd, "request-file", "src/billing/charge.py",
                 "--reason", "the limiter lives here").stdout
        self.assertIn("granted (1/5)", out)
        self.assertEqual(decision(gate(self.cwd, self.path("src/billing/charge.py"))),
                         "allow")
        self.assertIn("REQUEST_FILE", events(self.cwd))

    def test_the_scope_grant_budget_runs_out(self):
        self.start()
        for i in range(5):
            cf(self.cwd, "request-file", "src/extra%d.py" % i, "--reason", "needed")
        r = cf(self.cwd, "request-file", "src/one_more.py", "--reason", "please",
               check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("scope was drawn wrong", r.stderr)
        self.assertEqual(decision(gate(self.cwd, self.path("src/one_more.py"))), "deny")

    def test_request_file_is_a_no_op_without_a_scope(self):
        self.start(scope=None)
        out = cf(self.cwd, "request-file", "src/anything.py", "--reason", "x").stdout
        self.assertIn("no scope restriction", out)
        self.assertEqual(self.session()["file_requests"], 0)

    def test_a_session_has_no_spec_rules(self):
        """No approval gate means no spec to freeze and no code lock: the
        session's own scope is the only boundary."""
        self.start()
        self.assertEqual(decision(gate(self.cwd, self.path("docs/02-spec.md"))), "allow")
        self.assertFalse(read_state(self.cwd)["spec_approved"])

    def test_the_dashboard_renders_a_session_not_a_pipeline(self):
        self.start()
        gate(self.cwd, self.path("src/api/upload.py"))
        dashboard(self.cwd)
        with open(os.path.join(self.cwd, "dashboard.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("Governed session", html)
        self.assertIn("Session scope", html)
        self.assertIn("add rate limiting", html)
        self.assertNotIn("<h2>Pipeline</h2>", html)
        self.assertNotIn("QA heal loops", html)

    def test_traversal_in_a_scope_is_refused(self):
        r = cf(self.cwd, "govern", "--intent", "x", "--scope", "../elsewhere",
               check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not a path inside this project", r.stderr)


if __name__ == "__main__":
    unittest.main()
