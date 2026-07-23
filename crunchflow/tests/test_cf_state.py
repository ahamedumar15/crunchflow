"""cf_state.py — state machine, request-file budget, reset, and the write lock."""
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import cf, read_state, events


class CfStateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_init_creates_active_pipeline(self):
        cf(self.cwd, "init", "--idea", "expense tracker")
        state = read_state(self.cwd)
        self.assertTrue(state["pipeline_active"])
        self.assertEqual(state["stage"], "idle")
        self.assertFalse(state["spec_approved"])
        self.assertIn("PIPELINE_STARTED", events(self.cwd))

    def test_init_refuses_to_clobber_active_run(self):
        cf(self.cwd, "init", "--idea", "first")
        r = cf(self.cwd, "init", "--idea", "second", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(read_state(self.cwd)["idea"], "first")

    def test_set_stage_rejects_unknown_stage(self):
        cf(self.cwd, "init", "--idea", "x")
        r = cf(self.cwd, "set-stage", "vibing", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(read_state(self.cwd)["stage"], "idle")

    def test_approve_only_from_awaiting_approval(self):
        cf(self.cwd, "init", "--idea", "x")
        r = cf(self.cwd, "approve", check=False)
        self.assertNotEqual(r.returncode, 0)
        cf(self.cwd, "set-stage", "awaiting_approval")
        cf(self.cwd, "approve")
        state = read_state(self.cwd)
        self.assertTrue(state["spec_approved"])
        self.assertEqual(state["stage"], "planner")

    def test_task_lifecycle(self):
        cf(self.cwd, "init", "--idea", "x")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "core",
           "--files", "src/app.py,tests/test_app.py")
        state = read_state(self.cwd)
        self.assertEqual(state["current_task"]["allowed_files"],
                         ["src/app.py", "tests/test_app.py"])
        cf(self.cwd, "complete-task")
        state = read_state(self.cwd)
        self.assertIsNone(state["current_task"])
        self.assertEqual(state["tasks"][0]["status"], "done")

    def test_request_file_budget_caps_at_three(self):
        cf(self.cwd, "init", "--idea", "x")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t", "--files", "src/a.py")
        for name in ("src/b.py", "src/c.py", "src/d.py"):
            cf(self.cwd, "request-file", name, "--reason", "needed")
        r = cf(self.cwd, "request-file", "src/e.py", "--reason", "one more", check=False)
        self.assertNotEqual(r.returncode, 0)
        state = read_state(self.cwd)
        self.assertNotIn("src/e.py", state["current_task"]["allowed_files"])
        self.assertEqual(state["current_task"]["file_requests"], 3)
        self.assertIn("REQUEST_FILE_DENIED", events(self.cwd))

    def test_request_file_duplicate_costs_nothing(self):
        cf(self.cwd, "init", "--idea", "x")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t", "--files", "src/a.py")
        cf(self.cwd, "request-file", "src/a.py", "--reason", "already there")
        self.assertEqual(read_state(self.cwd)["current_task"]["file_requests"], 0)

    def test_qa_loop_fails_pipeline_after_three(self):
        cf(self.cwd, "init", "--idea", "x")
        for _ in range(3):
            cf(self.cwd, "qa-loop")
        r = cf(self.cwd, "qa-loop", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(read_state(self.cwd)["stage"], "failed")

    def test_reset_refuses_active_then_archives(self):
        cf(self.cwd, "init", "--idea", "x")
        r = cf(self.cwd, "reset", check=False)
        self.assertNotEqual(r.returncode, 0)
        cf(self.cwd, "end", "--status", "failed")
        cf(self.cwd, "reset")
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow", "state.json")))
        archive = os.path.join(self.cwd, ".crunchflow", "archive")
        self.assertEqual(len(os.listdir(archive)), 1)

    def test_reset_force_abandons_active_run(self):
        cf(self.cwd, "init", "--idea", "x")
        cf(self.cwd, "reset", "--force")
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow", "state.json")))

    def test_concurrent_writers_lose_nothing(self):
        """The lost-update regression: N parallel writers, N audit entries."""
        cf(self.cwd, "init", "--idea", "x")
        n = 6
        with ThreadPoolExecutor(max_workers=n) as pool:
            results = list(pool.map(
                lambda i: cf(self.cwd, "log", "architect", "CONC", "--detail", str(i)),
                range(n)))
        self.assertEqual(len(results), n)
        self.assertEqual(events(self.cwd).count("CONC"), n)
        lock = os.path.join(self.cwd, ".crunchflow", "state.lock")
        self.assertFalse(os.path.exists(lock), "lock file must not leak")


if __name__ == "__main__":
    unittest.main()
