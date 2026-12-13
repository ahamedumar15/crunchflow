"""IMP-3: measured verification and stored evidence.

QA's verdict is QA's report. cf_verify.py runs the approved test command
itself, keeps the log and its sha256, and `set-stage release` requires a
passing measured run on the code as it is now; `mutate.py check` records
CAUGHT or SURVIVED, and a survivor blocks the release. The receipt says
"measured" only when that evidence holds, and an edited log fails it.
Every test drives the real scripts in a real project.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_verify  # noqa: E402

VERIFY = os.path.join(h.ROOT, "scripts", "cf_verify.py")
APP = "def same(a, b):\n    return a == b\n"
TEST = ("import unittest\nimport sys, os\n"
        "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))\n"
        "from app import same\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_equal(self):\n        self.assertTrue(same(1, 1))\n"
        "    def test_unequal(self):\n        self.assertFalse(same(1, 2))\n")
WEAK_TEST = ("import unittest\n\nclass T(unittest.TestCase):\n"
             "    def test_nothing(self):\n        self.assertTrue(True)\n")


def verify(cwd, *args):
    return subprocess.run([sys.executable, VERIFY] + list(args), cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


class Measured(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "imp3", "--quick")
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        self.put("src/app.py", APP)
        self.put("tests/test_app.py", TEST)
        h.write_doc(self.cwd, "docs/03-tasks.md", "# Tasks\n")
        h.cf(self.cwd, "set-stage", "qa", "--force")
        h.write_doc(self.cwd, "docs/04-qa-report.md", "# QA\nVERDICT: PASS\n")

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, rel, text):
        path = os.path.join(self.cwd, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def release(self):
        return h.cf(self.cwd, "set-stage", "release", check=False)

    def evidence(self):
        return h.read_state(self.cwd).get("evidence") or {}

    def events(self, name):
        return [e for e in h.audit_entries(self.cwd) if e["event"] == name]

    # AC-3.1: the plugin runs the approved command itself and keeps the evidence
    def test_a_run_stores_the_log_exit_code_counts_and_hash(self):
        r = verify(self.cwd, "run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MEASURED: PASS", r.stdout)
        run = self.evidence()["test_runs"][-1]
        self.assertEqual(run["exit_code"], 0)
        self.assertEqual(run["counts"], {"tests": 2, "failed": 0})
        self.assertEqual(run["approved_command"], "python -m unittest discover -s tests")
        self.assertTrue(os.path.isfile(os.path.join(self.cwd, *run["log"].split("/"))))
        entry = self.events("TEST_RUN")[-1]
        self.assertIn(run["log_sha256"], entry["detail"])

    def test_a_failing_suite_is_recorded_as_a_failure(self):
        self.put("src/app.py", "def same(a, b):\n    return True\n")
        r = verify(self.cwd, "run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("MEASURED: FAIL", r.stdout)
        self.assertEqual(self.evidence()["test_runs"][-1]["counts"]["failed"], 1)

    def test_no_measurement_of_mutated_code(self):
        h.mutate(self.cwd, "sabotage", "--seed", "1")
        r = verify(self.cwd, "run")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("mutation is live", r.stderr)
        h.mutate(self.cwd, "restore")

    # AC-3.3: release needs a passing measured run newer than the code
    def test_release_is_refused_without_a_measured_run(self):
        r = self.release()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no measured test run", r.stderr)

    def test_release_is_refused_after_a_failing_run(self):
        self.put("src/app.py", "def same(a, b):\n    return True\n")
        verify(self.cwd, "run")
        self.assertIn("failed", self.release().stderr)

    def test_release_follows_a_passing_run(self):
        verify(self.cwd, "run")
        r = self.release()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_code_change_after_the_run_invalidates_it(self):
        verify(self.cwd, "run")
        self.put("src/app.py", APP + "\n# changed\n")
        self.assertIn("changed after the latest measured run", self.release().stderr)

    def test_a_test_change_after_the_run_invalidates_it(self):
        verify(self.cwd, "run")
        self.put("tests/qa/test_more.py", WEAK_TEST)
        self.assertIn("changed after the latest measured run", self.release().stderr)

    # AC-3.2 / AC-3.5: the mutation check is measured; a survivor cannot pass
    def test_a_caught_mutation_is_recorded_and_allows_release(self):
        h.mutate(self.cwd, "sabotage", "--seed", "1")
        r = h.mutate(self.cwd, "check", check=False)
        h.mutate(self.cwd, "restore")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MUTATION CAUGHT", r.stdout)
        self.assertEqual(self.evidence()["mutation_checks"][-1]["outcome"], "CAUGHT")
        verify(self.cwd, "run")
        self.assertEqual(self.release().returncode, 0)

    def test_a_surviving_mutation_blocks_the_release(self):
        self.put("tests/test_app.py", WEAK_TEST)
        h.mutate(self.cwd, "sabotage", "--seed", "1")
        r = h.mutate(self.cwd, "check", check=False)
        h.mutate(self.cwd, "restore")
        self.assertIn("MUTATION SURVIVED", r.stdout)
        verify(self.cwd, "run")                    # the weak suite passes...
        refused = self.release()
        self.assertNotEqual(refused.returncode, 0)  # ...and still may not release
        self.assertIn("SURVIVED", refused.stderr)

    def test_a_check_needs_a_live_mutation(self):
        r = h.mutate(self.cwd, "check", check=False)
        self.assertNotEqual(r.returncode, 0)

    # AC-3.4 / AC-3.6: the receipt says "measured", and an edited log fails it
    def finish(self):
        verify(self.cwd, "run")
        h.cf(self.cwd, "set-stage", "release")
        h.cf(self.cwd, "end", "--status", "done")

    def test_the_receipt_marks_the_verdict_measured(self):
        self.finish()
        with open(os.path.join(self.cwd, ".crunchflow", "receipt.json"), encoding="utf-8") as f:
            receipt = json.load(f)
        self.assertTrue(receipt["qa"]["measured"])
        self.assertEqual(receipt["evidence"]["latest_test_run"]["exit_code"], 0)
        r = h.cf(self.cwd, "verify-receipt")
        self.assertIn("MEASURED", r.stdout)

    def test_an_edited_log_fails_the_receipt(self):
        self.finish()
        log = h.read_state(self.cwd)["evidence"]["test_runs"][-1]["log"]
        with open(os.path.join(self.cwd, *log.split("/")), "a", encoding="utf-8") as f:
            f.write("OK\n")
        r = h.cf(self.cwd, "verify-receipt", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no longer matches its recorded sha256", r.stderr + r.stdout)

    def test_an_edited_log_also_blocks_the_release(self):
        verify(self.cwd, "run")
        log = h.read_state(self.cwd)["evidence"]["test_runs"][-1]["log"]
        with open(os.path.join(self.cwd, *log.split("/")), "a", encoding="utf-8") as f:
            f.write("OK\n")
        self.assertIn("no longer matches", self.release().stderr)


class Parsing(unittest.TestCase):
    def test_unittest_and_pytest_summaries(self):
        self.assertEqual(cf_verify.counts("...\nRan 74 tests in 1.2s\n\nOK\n"),
                         {"tests": 74, "failed": 0})
        self.assertEqual(cf_verify.counts("Ran 5 tests in 0.1s\n\nFAILED (failures=1, errors=2)\n"),
                         {"tests": 5, "failed": 3})
        self.assertEqual(cf_verify.counts("==== 7 passed, 2 failed in 0.31s ===="),
                         {"tests": 9, "failed": 2})
        self.assertEqual(cf_verify.counts("no summary here"), {})

    def test_the_launcher_becomes_this_interpreter(self):
        for approved in ("python -m unittest", "python3 -m unittest", "py -3 -m unittest"):
            out = cf_verify.executable_command(approved)
            self.assertTrue(out.endswith(" -m unittest"), out)
            self.assertNotIn("python3 -m", out)
        self.assertEqual(cf_verify.executable_command("npm test"), "npm test")


if __name__ == "__main__":
    unittest.main()
