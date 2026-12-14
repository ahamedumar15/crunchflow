"""Proven TDD: "failing test first" measured by the plugin, not asked of the model.

cf_verify.py red runs the approved suite after the developer wrote the tests
and stubs: it must fail, and for the right reason - not a missing module, a
syntax error or a refused connection. Red freezes the task's test files by
sha256 (the gate refuses edits to them) and snapshots the stubs. prove checks
the frozen tests are unchanged, the suite is green, and that with the task's
code put back to the stubs it fails again. complete-task refuses a task
without that proof on the code as it is now; skipping it is a human's call.
Every test drives the real scripts in a real project.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_verify  # noqa: E402

VERIFY = os.path.join(h.ROOT, "scripts", "cf_verify.py")
HEAD = ("import unittest\nimport sys, os\n"
        "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))\n")
TEST = HEAD + ("from app import same\n\n"
               "class T(unittest.TestCase):\n"
               "    def test_ac_1_1_equal(self):\n        self.assertTrue(same(1, 1))\n"
               "    def test_ac_1_2_unequal(self):\n        self.assertFalse(same(1, 2))\n")
STUB = "def same(a, b):\n    return None\n"
IMPL = "def same(a, b):\n    return a == b\n"


def verify(cwd, *args):
    return subprocess.run([sys.executable, VERIFY] + list(args), cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


class Fixture(unittest.TestCase):
    """An approved run in the developer stage with task T1 started. No tests."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "proven tdd", "--quick")
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", "# Tasks\n")
        h.cf(self.cwd, "set-stage", "developer")
        self.start()

    def tearDown(self):
        self._tmp.cleanup()

    def start(self, files="src/app.py,tests/test_app.py"):
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "same", "--files", files)

    def put(self, rel, text):
        h.write_doc(self.cwd, rel, text)

    def read(self, rel):
        with open(os.path.join(self.cwd, *rel.split("/")), encoding="utf-8") as f:
            return f.read()

    def task(self):
        return h.read_state(self.cwd)["current_task"]

    def events(self, name):
        return [e for e in h.audit_entries(self.cwd) if e["event"] == name]

    def red(self):
        self.put("src/app.py", STUB)
        self.put("tests/test_app.py", TEST)
        r = verify(self.cwd, "red")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def proven(self):
        self.red()
        self.put("src/app.py", IMPL)
        r = verify(self.cwd, "prove")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r


class ProvenTDD(Fixture):
    # --- red -------------------------------------------------------------

    def test_red_against_stubs_is_recorded_and_freezes_the_tests(self):
        r = self.red()
        self.assertIn("RED: T1 fails for the right reason", r.stdout)
        red = self.task()["tdd"]["red"]
        self.assertEqual(list(red["frozen_tests"]), ["tests/test_app.py"])
        self.assertEqual(red["frozen_tests"]["tests/test_app.py"],
                         hashlib.sha256(TEST.encode("utf-8")).hexdigest())
        self.assertIn("src/app.py", red["snapshot"])
        self.assertTrue(any("test_ac_1_1" in name for name in red["failing"]))
        self.assertEqual(len(self.events("TDD_RED")), 1)

    def test_a_missing_module_is_the_wrong_reason(self):
        self.put("tests/test_app.py", TEST)                    # no stub written
        r = verify(self.cwd, "red")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("wrong reason", r.stderr)
        self.assertIn("stub", r.stderr)
        self.assertNotIn("tdd", self.task())
        self.assertEqual(len(self.events("TDD_RED_REFUSED")), 1)

    def test_a_syntax_error_is_the_wrong_reason(self):
        self.put("src/app.py", "def same(a, b)\n    return None\n")
        self.put("tests/test_app.py", TEST)
        r = verify(self.cwd, "red")
        self.assertIn("wrong reason", r.stderr)

    def test_a_suite_that_passes_before_the_code_is_not_red(self):
        self.put("src/app.py", IMPL)
        self.put("tests/test_app.py", TEST)
        r = verify(self.cwd, "red")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nothing is red", r.stderr)

    def test_red_from_someone_elses_test_is_not_this_tasks_red(self):
        self.put("src/app.py", IMPL)
        self.put("tests/test_app.py", TEST)
        self.put("tests/test_other.py", "import unittest\n\nclass O(unittest.TestCase):\n"
                 "    def test_o(self):\n        self.assertEqual(1, 2)\n")
        r = verify(self.cwd, "red")
        self.assertIn("not from this task's tests", r.stderr)

    def test_other_tests_failing_at_red_is_a_regression(self):
        self.put("tests/test_other.py", "import unittest\n\nclass O(unittest.TestCase):\n"
                 "    def test_o(self):\n        self.assertEqual(1, 2)\n")
        self.put("src/app.py", STUB)
        self.put("tests/test_app.py", TEST)
        r = verify(self.cwd, "red")
        self.assertIn("outside this task fail too", r.stderr)

    def test_red_is_recorded_once_per_cycle(self):
        self.red()
        r = verify(self.cwd, "red")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already recorded", r.stderr)

    def test_red_needs_the_developer_stage_and_a_task(self):
        h.cf(self.cwd, "complete-task", "--unproven", "fixture")
        r = verify(self.cwd, "red")
        self.assertIn("no current task", r.stderr)

    # --- the freeze ------------------------------------------------------

    def test_the_gate_refuses_edits_to_a_frozen_test(self):
        self.red()
        path = os.path.join(self.cwd, "tests", "test_app.py")
        self.assertEqual(h.decision(h.gate(self.cwd, path)), "deny")
        self.assertEqual(h.decision(h.gate(self.cwd, path, tool="Edit")), "deny")
        self.assertEqual(h.decision(h.bash_gate(
            self.cwd, "echo 'x' >> tests/test_app.py")), "deny")
        self.assertEqual(h.decision(h.gate(
            self.cwd, os.path.join(self.cwd, "src", "app.py"))), "allow")

    def test_before_red_the_tests_are_writable(self):
        path = os.path.join(self.cwd, "tests", "test_app.py")
        self.assertEqual(h.decision(h.gate(self.cwd, path)), "allow")

    def test_a_new_cycle_unfreezes(self):
        self.red()
        self.start()
        path = os.path.join(self.cwd, "tests", "test_app.py")
        self.assertEqual(h.decision(h.gate(self.cwd, path)), "allow")
        self.assertNotIn("tdd", self.task())

    # --- prove -----------------------------------------------------------

    def test_prove_records_green_and_red_again_on_revert(self):
        r = self.proven()
        self.assertIn("PROVEN: T1", r.stdout)
        proof = self.task()["tdd"]["proven"]
        self.assertEqual(proof["green"]["exit_code"], 0)
        self.assertNotEqual(proof["revert"]["exit_code"], 0)
        self.assertEqual(self.read("src/app.py"), IMPL)       # put back
        self.assertFalse(os.path.exists(os.path.join(self.cwd, cf_verify.REVERT_RECORD)))
        self.assertEqual(len(self.events("TDD_PROVEN")), 1)

    def test_prove_without_red_is_refused(self):
        self.put("src/app.py", IMPL)
        self.put("tests/test_app.py", TEST)
        r = verify(self.cwd, "prove")
        self.assertIn("no red is recorded", r.stderr)

    def test_prove_refuses_a_changed_frozen_test(self):
        self.red()
        self.put("tests/test_app.py", TEST.replace("assertFalse(same(1, 2))",
                                                   "assertTrue(True)"))
        self.put("src/app.py", IMPL)
        r = verify(self.cwd, "prove")
        self.assertIn("frozen at red have changed", r.stderr)
        self.assertEqual(len(self.events("TDD_PROOF_REFUSED")), 1)

    def test_prove_refuses_a_suite_that_is_not_green(self):
        self.red()
        r = verify(self.cwd, "prove")                         # still the stub
        self.assertIn("not green", r.stderr)

    def test_a_revert_that_survives_is_refused(self):
        """The tests went red and green on a file outside the task's code, so
        putting the task's code back to its stubs changes nothing."""
        self.put("src/helper.py", "def same(a, b):\n    return None\n")
        self.put("src/app.py", "VALUE = 0\n")
        self.put("tests/test_app.py", TEST.replace("from app import", "from helper import"))
        self.assertEqual(verify(self.cwd, "red").returncode, 0)
        self.put("src/helper.py", IMPL)                       # not the task's code
        self.put("src/app.py", "VALUE = 1\n")
        r = verify(self.cwd, "prove")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("REVERT SURVIVED", r.stderr)
        self.assertEqual(self.read("src/app.py"), "VALUE = 1\n")   # still put back

    def test_an_interrupted_revert_blocks_measuring_until_restored(self):
        self.red()
        self.put("src/app.py", STUB)                           # as if mid-revert
        backup = os.path.join(self.cwd, cf_verify.REVERT_BACKUP, "src")
        os.makedirs(backup)
        with open(os.path.join(backup, "app.py"), "w", encoding="utf-8") as f:
            f.write(IMPL)
        with open(os.path.join(self.cwd, cf_verify.REVERT_RECORD), "w") as f:
            json.dump({"task": "T1", "files": {"src/app.py": "sha"}}, f)
        r = verify(self.cwd, "prove")
        self.assertIn("interrupted", r.stderr)
        r = verify(self.cwd, "restore")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("src/app.py"), IMPL)
        self.assertEqual(verify(self.cwd, "prove").returncode, 0)

    # --- complete-task ---------------------------------------------------

    def test_complete_task_needs_a_proof(self):
        r = h.cf(self.cwd, "complete-task", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no red was recorded", r.stderr)
        self.red()
        r = h.cf(self.cwd, "complete-task", check=False)
        self.assertIn("never proven", r.stderr)

    def test_complete_task_follows_a_proof(self):
        self.proven()
        h.cf(self.cwd, "complete-task")
        state = h.read_state(self.cwd)
        self.assertEqual(state["tasks"][0]["status"], "done")
        self.assertIn("TDD proven", self.events("TASK_DONE")[-1]["detail"])

    def test_a_change_after_the_proof_needs_a_new_one(self):
        self.proven()
        self.put("src/app.py", IMPL + "\n# later\n")
        r = h.cf(self.cwd, "complete-task", check=False)
        self.assertIn("changed after the proof", r.stderr)

    def test_unproven_completion_is_audited_with_its_reason(self):
        h.cf(self.cwd, "complete-task", "--unproven", "config-only task")
        entry = self.events("TDD_UNPROVEN")[-1]
        self.assertIn("config-only task", entry["detail"])
        self.assertIn("unproven", self.events("TASK_DONE")[-1]["detail"])

    def test_unproven_needs_a_reason(self):
        r = h.cf(self.cwd, "complete-task", "--unproven", " ", check=False)
        self.assertIn("needs a reason", r.stderr)

    def test_unproven_is_referred_to_the_human(self):
        for args in ("complete-task --unproven x", "complete-task --unpro x"):
            with self.subTest(args):
                result = h.bash_gate(self.cwd, 'python "%s" %s' % (h.CF, args),
                                     agent=h.MAIN)
                self.assertEqual(h.decision(result), "ask")
        result = h.bash_gate(self.cwd, 'python "%s" complete-task' % h.CF, agent=h.MAIN)
        self.assertEqual(h.decision(result), "allow")
        # from the developer it is never even asked
        result = h.bash_gate(self.cwd, 'python "%s" complete-task --unproven x' % h.CF)
        self.assertEqual(h.decision(result), "deny")


class TheReceiptCarriesTheProof(Fixture):
    """The receipt records each task's TDD, its logs are re-hashed when it is
    checked, and the CI check fails a completed task with no record."""

    def finish(self):
        h.cf(self.cwd, "log", "qa", "VERDICT", "--detail", "PASS - fixture")
        h.cf(self.cwd, "end", "--status", "done")
        with open(os.path.join(self.cwd, ".crunchflow", "receipt.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def ci(self, *changed):
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_ci
        return cf_ci.check(list(changed) or ["src/app.py", ".crunchflow/receipt.json"],
                           cwd=self.cwd)

    def test_a_proven_task_carries_its_logs_and_frozen_tests(self):
        self.proven()
        h.cf(self.cwd, "complete-task")
        tdd = self.finish()["tasks"][0]["tdd"]
        self.assertEqual(tdd["status"], "proven")
        self.assertEqual(list(tdd["frozen_tests"]), ["tests/test_app.py"])
        for phase in ("red", "green", "revert"):
            self.assertTrue(tdd[phase]["log"].startswith(".crunchflow/evidence/tdd-T1-"))
            self.assertEqual(len(tdd[phase]["log_sha256"]), 64)
        self.assertEqual(tdd["green"]["exit_code"], 0)
        self.assertNotEqual(tdd["revert"]["exit_code"], 0)
        r = h.cf(self.cwd, "verify-receipt", check=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("TDD: 1 of 1 task(s) proven", r.stdout)
        self.assertEqual(self.ci()["problems"], [])

    def test_an_edited_tdd_log_fails_the_receipt_and_ci(self):
        self.proven()
        h.cf(self.cwd, "complete-task")
        log = self.finish()["tasks"][0]["tdd"]["revert"]["log"]
        with open(os.path.join(self.cwd, *log.split("/")), "a", encoding="utf-8") as f:
            f.write("OK\n")
        r = h.cf(self.cwd, "verify-receipt", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("TDD revert log for T1", r.stdout + r.stderr)
        self.assertTrue(any("TDD revert log" in p for p in self.ci()["problems"]))

    def test_an_unproven_task_is_a_note_with_its_reason(self):
        h.cf(self.cwd, "complete-task", "--unproven", "config-only task")
        tdd = self.finish()["tasks"][0]["tdd"]
        self.assertEqual(tdd, {"status": "unproven", "reason": "config-only task"})
        result = self.ci()
        self.assertEqual(result["problems"], [])
        self.assertTrue(any("T1 completed UNPROVEN" in n and "config-only task" in n
                            for n in result["notes"]))

    def test_ci_fails_a_done_task_with_no_tdd_record(self):
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_ci
        receipt = {"kind": "pipeline", "run": {"status": "done"}, "layout": {
            "code_roots": ["src"], "test_roots": ["tests"]},
            "tasks": [{"id": "T1", "status": "done", "allowed_files": ["src/app.py"],
                       "tdd": {"status": "none"}},
                      {"id": "T2", "status": "done", "allowed_files": ["src/b.py"]}]}
        h.write_doc(self.cwd, ".crunchflow/receipt.json", json.dumps(receipt))
        with unittest.mock.patch("cf_receipt.verify", return_value=([], [])):
            result = cf_ci.check(["src/app.py", ".crunchflow/receipt.json"], cwd=self.cwd)
        self.assertEqual(len(result["problems"]), 1)
        self.assertIn("T1 completed with no TDD record", result["problems"][0])
        self.assertNotIn("T2", result["problems"][0])     # a receipt from before TDD


class ReadingTheOutput(unittest.TestCase):
    def test_wrong_reasons(self):
        for text in ("ModuleNotFoundError: No module named 'app'",
                     "ImportError: cannot import name 'same' from 'app'",
                     "  File \"x.py\", line 1\nSyntaxError: invalid syntax",
                     "NameError: name 'same' is not defined",
                     "AttributeError: module 'app' has no attribute 'same'",
                     "requests.exceptions.ConnectionError: [Errno 111] Connection refused",
                     "ERROR collecting tests/test_app.py",
                     "error TS2304: Cannot find name 'x'"):
            with self.subTest(text):
                self.assertIsNotNone(cf_verify.wrong_reason(text))

    def test_right_reasons(self):
        for text in ("AssertionError: None is not true",
                     "NotImplementedError",
                     "AttributeError: 'NoneType' object has no attribute 'total'",
                     "assert 0 == 3"):
            with self.subTest(text):
                self.assertIsNone(cf_verify.wrong_reason(text))

    def test_failing_tests_from_unittest_and_pytest(self):
        unit = ("FAIL: test_ac_1_1_equal (test_app.T.test_ac_1_1_equal)\n"
                "ERROR: test_b (tests.test_app.T)\n")
        self.assertEqual(cf_verify.failing_tests(unit),
                         ["test_ac_1_1_equal (test_app.T.test_ac_1_1_equal)",
                          "test_b (tests.test_app.T)"])
        py = ("FAILED tests/test_app.py::test_equal - assert None\n"
              "ERROR tests/test_app.py::test_setup\n")
        self.assertEqual(cf_verify.failing_tests(py),
                         ["tests/test_app.py::test_equal", "tests/test_app.py::test_setup"])

    def test_a_test_belongs_by_its_file_stem(self):
        self.assertTrue(cf_verify.owned_by("x (test_app.T.x)", ["test_app"]))
        self.assertFalse(cf_verify.owned_by("x (test_app_extra.T.x)", ["test_app"]))


if __name__ == "__main__":
    unittest.main()
