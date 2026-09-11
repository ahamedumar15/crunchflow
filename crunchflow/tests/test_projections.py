"""State projections — bounded answers to narrow questions.

`show` had exactly one shape: the whole of state.json, audit window and all.
state["audit"] keeps up to MAX_AUDIT entries, so a status check late in a run
injected the entire trail into a prompt in order to display the last ten lines
of it — and it landed in the orchestrator's context, which is re-sent on every
turn that follows.

These tests pin down three things: that a projection answers its question, that
it does NOT carry the trail unless the trail was the question, and that the
unbounded dump still works exactly as it did, because scripts and older prompts
depend on it. Nothing here changes what is recorded — only what gets handed to
a model that asked something narrow.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

STATE = os.path.join(".crunchflow", "state.json")


class ProjectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "an expense tracker")

    def show(self, *args):
        return json.loads(h.cf(self.cwd, "show", *args).stdout)

    def fill_audit(self, count):
        """Load a long run's trail without the wait, the way cf_state does it:
        appended to audit.jsonl (the record) and cached in state (the window).

        Writing these files directly is fine here and only here — this is a
        fixture for a RENDERING test, and driving 500 real transitions through
        the state machine to prove a display property would trade minutes of CI
        for nothing. Every other test in the suite goes through cf_state.py.
        """
        entries = [
            {"ts": "2026-01-01T00:00:%02d" % (i % 60), "actor": "hook",
             "event": "ALLOWED", "detail": "Write src/module_%d.py (task T1)" % i}
            for i in range(count)
        ]
        trail = os.path.join(self.cwd, ".crunchflow", "audit.jsonl")
        with open(trail, "a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")
        path = os.path.join(self.cwd, STATE)
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        state["audit"] = (state.get("audit") or []) + entries
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)

    # --- the point of the exercise -----------------------------------------

    def test_the_orchestrator_projection_carries_no_trail_at_all(self):
        self.fill_audit(500)
        view = self.show("--projection", "orchestrator")
        self.assertNotIn("audit", view)
        self.assertNotIn("audit_tail", view)
        self.assertNotIn("module_400", json.dumps(view))

    def test_a_full_audit_window_does_not_reach_a_narrow_question(self):
        """The regression this whole change exists for: ~500 entries loaded to
        render ten of them, into the longest-lived context in the run."""
        self.fill_audit(500)
        full = len(h.cf(self.cwd, "show").stdout)
        orchestrator = len(h.cf(self.cwd, "show", "--projection", "orchestrator").stdout)
        status = len(h.cf(self.cwd, "show", "--projection", "status").stdout)
        self.assertLess(orchestrator, full * 0.2)
        self.assertLess(status, full * 0.3)

    def test_the_status_projection_is_bounded_and_says_so(self):
        self.fill_audit(500)
        view = self.show("--projection", "status")
        self.assertEqual(len(view["audit_tail"]), 10)
        self.assertEqual(view["audit_shown"], 10)
        self.assertGreaterEqual(view["audit_total"], 500)
        self.assertEqual(view["audit_counts"]["ALLOWED"], 500)
        self.assertIn("audit.jsonl", view["audit_trail"])

    def test_the_status_tail_reads_the_real_trail_not_the_state_window(self):
        """The gate appends straight to audit.jsonl and never opens state.json,
        so a tail taken from state would omit every gate decision there is."""
        h.cf(self.cwd, "set-stage", "analyst")
        h.gate(self.cwd, "src/app.py")            # denied: no approved spec
        state_window = h.read_state(self.cwd).get("audit") or []
        self.assertNotIn("BLOCKED", [e["event"] for e in state_window])
        view = self.show("--projection", "status")
        self.assertIn("BLOCKED", [e["event"] for e in view["audit_tail"]])

    def test_the_governance_story_survives_a_bounded_tail(self):
        """'8 writes were blocked' must not be lost just because the entries are.
        It is counted here, not handed over as 500 rows for a model to count."""
        h.cf(self.cwd, "set-stage", "analyst")
        h.gate(self.cwd, "src/app.py")          # denied: no approved spec
        h.gate(self.cwd, "src/other.py")        # denied again
        view = self.show("--projection", "status", "--audit-tail", "1")
        self.assertEqual(view["audit_counts"]["BLOCKED"], 2)
        self.assertEqual(len(view["audit_tail"]), 1)

    def test_the_status_tail_is_the_END_of_the_trail(self):
        self.fill_audit(40)
        tail = self.show("--projection", "status")["audit_tail"]
        self.assertIn("module_39", tail[-1]["detail"])
        self.assertIn("module_30", tail[0]["detail"])

    def test_the_tail_size_is_the_caller_s_to_choose(self):
        self.fill_audit(40)
        self.assertEqual(len(self.show("--projection", "status",
                                       "--audit-tail", "3")["audit_tail"]), 3)
        self.assertEqual(self.show("--projection", "status",
                                   "--audit-tail", "0")["audit_tail"], [])

    def test_asking_for_more_tail_than_exists_is_not_an_error(self):
        self.fill_audit(4)
        view = self.show("--projection", "status", "--audit-tail", "99")
        self.assertEqual(len(view["audit_tail"]), view["audit_total"])

    # --- each projection answers its own question ---------------------------

    def test_the_orchestrator_projection_carries_what_it_dispatches_on(self):
        view = self.show("--projection", "orchestrator")
        for key in ("stage", "pipeline_active", "tasks", "current_task",
                    "spec_approved", "qa_loops", "mode", "idea"):
            self.assertIn(key, view)

    def test_the_agent_projection_is_config_and_authorisation_only(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        view = self.show("--projection", "agent")
        self.assertEqual(view["approved_commands"]["boot"], "python src/app.py")
        self.assertEqual(view["config"]["qa_test_root"], "tests/qa")
        self.assertEqual(view["docs"]["spec"], "docs/02-spec.md")
        for absent in ("idea", "audit", "audit_tail", "usage", "tasks", "spec_score"):
            self.assertNotIn(absent, view,
                             "the agent view carries '%s', which no briefing needs"
                             % absent)

    def test_the_agent_projection_carries_the_current_scope_lock(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", "## T1: x\n- **Covers:** FR-1\n")
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
             "--files", "src/app.py,tests/test_app.py")
        task = self.show("--projection", "agent")["current_task"]
        self.assertEqual(task["id"], "T1")
        self.assertIn("src/app.py", task["allowed_files"])

    def test_task_summaries_drop_per_task_bookkeeping(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", "## T1: x\n- **Covers:** FR-1\n")
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
             "--files", "src/app.py")
        h.cf(self.cwd, "complete-task")
        task = self.show("--projection", "orchestrator")["tasks"][0]
        self.assertEqual(sorted(task), ["allowed_files", "id", "status", "title"])

    def test_a_governed_session_is_summarised_not_dumped(self):
        h.cf(self.cwd, "reset", "--force")
        h.cf(self.cwd, "govern", "--intent", "tidy the api", "--scope", "src/api")
        session = self.show("--projection", "orchestrator")["governed"]
        self.assertTrue(session["active"])
        self.assertEqual(session["intent"], "tidy the api")
        self.assertEqual(session["scope"], ["src/api"])

    def test_projections_survive_a_project_with_no_state_file(self):
        os.remove(os.path.join(self.cwd, STATE))
        for name in ("orchestrator", "status", "agent"):
            view = self.show("--projection", name)
            self.assertFalse(view["pipeline_active"])
            self.assertEqual(view["stage"], "idle")

    # --- backward compatibility ---------------------------------------------

    def test_the_unbounded_dump_is_unchanged(self):
        self.fill_audit(20)
        with open(os.path.join(self.cwd, STATE), encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertEqual(self.show(), on_disk)
        self.assertEqual(len(self.show()["audit"]), len(on_disk["audit"]))
        self.assertGreaterEqual(len(self.show()["audit"]), 20)

    def test_key_lookup_is_unchanged(self):
        self.assertEqual(self.show("--key", "mode"), "full")
        self.assertEqual(self.show("--key", "idea"), "an expense tracker")

    def test_key_and_projection_are_mutually_exclusive(self):
        """Two different answers to 'what shape is this?' is a bug, not a feature."""
        result = h.cf(self.cwd, "show", "--key", "stage",
                      "--projection", "status", check=False)
        self.assertNotEqual(result.returncode, 0)

    def test_an_unknown_projection_is_refused(self):
        self.assertNotEqual(
            h.cf(self.cwd, "show", "--projection", "everything", check=False).returncode,
            0)

    def test_show_never_mutates_state(self):
        before = h.read_state(self.cwd)
        for args in ((), ("--key", "stage"), ("--projection", "orchestrator"),
                     ("--projection", "status"), ("--projection", "agent")):
            h.cf(self.cwd, "show", *args)
        self.assertEqual(before, h.read_state(self.cwd))


if __name__ == "__main__":
    unittest.main()
