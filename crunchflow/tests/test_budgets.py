"""Artifact budgets — enforced at the stage that consumes each document.

Every artifact byte is re-read by every downstream agent, once per agent turn,
so an oversized document inflates the whole run rather than the stage that
wrote it. These limits existed as prose in the agent prompts and nothing
enforced them, which held only while projects stayed small.

The enforcement point is deliberate: `set-stage` already refuses a stage whose
input artifact is missing, so "the artifact is unusable" and "the artifact is
too big to be affordable" are answered by the same gate, in the same place,
with the same audited `--force` override for a human who means it.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

BRIEF = "# Brief\nFR-1: a thing\n"
DESIGN = "# Design\nA stack.\n"
TASK_BLOCK = """## T%d: task %d
- **Covers:** FR-%d
- **Test criteria:** AC-%d.1
- **Allowed files:** `src/app.py`, `tests/test_app.py`
"""


def lines(n, text="filler"):
    return "\n".join("%s %d" % (text, i) for i in range(n)) + "\n"


def tasks_doc(count):
    return "# Tasks\n\n" + "\n".join(
        TASK_BLOCK % (i, i, i, i) for i in range(1, count + 1))


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "a thing")

    def stage(self, name, *extra):
        return h.cf(self.cwd, "set-stage", name, *extra, check=False)

    # --- each budget blocks the stage that would consume the document -------

    def test_an_oversized_brief_blocks_the_architects(self):
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF + lines(100))
        result = self.stage("architects")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("budget", result.stderr)
        self.assertIn("01-brief.md", result.stderr)
        self.assertEqual(h.read_state(self.cwd)["stage"], "analyst",
                         "a refused transition must not move the pipeline")

    def test_an_oversized_design_blocks_the_judge(self):
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-speed.md", DESIGN + lines(140))
        result = self.stage("judge")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("design-speed.md", result.stderr)

    def test_one_oversized_design_among_several_still_blocks(self):
        """The budget is per design file, not for all three together."""
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-speed.md", DESIGN)
        h.write_doc(self.cwd, "docs/design-simplicity.md", DESIGN)
        h.write_doc(self.cwd, "docs/design-scalability.md", DESIGN + lines(140))
        result = self.stage("judge")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("design-scalability.md", result.stderr)
        self.assertNotIn("design-speed.md", result.stderr)

    def test_an_oversized_spec_never_reaches_the_human_gate(self):
        """Check 10 exists because a human must actually read it at the gate."""
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", DESIGN)
        h.cf(self.cwd, "set-stage", "judge")
        h.write_spec(self.cwd, h.SPEC_BODY + lines(160))
        result = self.stage("awaiting_approval")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("02-spec.md", result.stderr)
        self.assertEqual(h.read_state(self.cwd)["stage"], "judge")

    def test_too_many_tasks_blocks_the_developer(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", tasks_doc(8))
        result = self.stage("developer")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("8 tasks", result.stderr)
        self.assertIn("budget 7", result.stderr)

    def test_seven_tasks_is_inside_the_budget(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", tasks_doc(7))
        self.assertEqual(self.stage("developer").returncode, 0)

    def test_an_oversized_qa_report_blocks_the_release(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", tasks_doc(2))
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "set-stage", "qa")
        h.write_doc(self.cwd, "docs/04-qa-report.md", "# QA\nVERDICT: PASS\n" + lines(80))
        result = self.stage("release")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("04-qa-report.md", result.stderr)

    # --- the override is a human's, and it is audited -----------------------

    def test_force_gets_a_human_past_a_budget_and_is_audited(self):
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF + lines(100))
        self.assertNotEqual(self.stage("architects").returncode, 0)
        self.assertEqual(self.stage("architects", "--force").returncode, 0)
        self.assertEqual(h.read_state(self.cwd)["stage"], "architects")
        self.assertIn("STAGE_FORCED", h.events(self.cwd))

    def test_the_budget_message_names_the_escape_hatch(self):
        """A deny that does not say how to proceed is a dead end."""
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF + lines(100))
        self.assertIn("--force", self.stage("architects").stderr)

    # --- budgets do not replace the existence check --------------------------

    def test_a_missing_artifact_is_still_reported_as_missing(self):
        """Existence and size are two problems; they must not share one name."""
        h.cf(self.cwd, "set-stage", "analyst")
        result = self.stage("architects")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not exist", result.stderr)
        self.assertNotIn("budget", result.stderr)

    def test_a_document_inside_its_budget_changes_nothing(self):
        """Backward compatibility: an ordinary run must behave exactly as before."""
        h.walk_to_awaiting_approval(self.cwd)
        self.assertEqual(h.read_state(self.cwd)["stage"], "awaiting_approval")

    # --- the budgets command -------------------------------------------------

    def test_budgets_reports_every_artifact_measured(self):
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        out = h.cf(self.cwd, "budgets").stdout
        self.assertIn("01-brief.md", out)
        self.assertIn("2/80", out)
        self.assertIn("not written yet", out)   # the artifacts still to come

    def test_budgets_names_what_is_over_and_stays_read_only(self):
        h.cf(self.cwd, "set-stage", "analyst")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF + lines(100))
        before = h.read_state(self.cwd)
        out = h.cf(self.cwd, "budgets").stdout
        self.assertIn("OVER BUDGET", out)
        self.assertIn("--force", out)
        self.assertEqual(before, h.read_state(self.cwd),
                         "budgets must not mutate state")

    def test_budgets_works_before_anything_is_written(self):
        out = h.cf(self.cwd, "budgets").stdout
        self.assertIn("not written yet", out)
        self.assertNotIn("OVER BUDGET", out)


if __name__ == "__main__":
    unittest.main()
