"""cf_lint.py — the SPEC SCORE, measured instead of self-reported.

The number a human sees at the approval gate used to be produced by the Judge
grading its own spec against a prose checklist. These tests pin down the six
checks that are now decided by a script, and — just as important — that the
script stays silent about the four that genuinely need judgement rather than
inventing a verdict for them.

Every fixture here is a realistic artifact, because the parsers have to survive
real Markdown: bold IDs, em-dashed titles, ACs inside list items.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

BRIEF = """# Brief: item store

## Functional requirements
1. **FR-1:** POST /items stores an item and returns 201 with its id.
2. **FR-2:** GET /items lists items, newest first.

## Non-goals
- No authentication.
"""

SPEC = """# Spec: item store
SPEC SCORE: 9/10

## Stack
Python stdlib, sqlite3.

## Interface
- POST /items — input {name, amount}; 201 {id}; 400 on a missing field.
- GET /items — 200 [] when the store is empty.

## Acceptance criteria
- AC-1.1: POST /items with a valid body returns 201 and a non-empty id.
- AC-1.2: POST /items with a missing name returns 400.
- AC-2.1: GET /items returns items newest first.
- AC-2.2: GET /items returns [] when the store is empty.

## Non-goals
- No authentication.

## How to run
- Boot: `python src/app.py`
- Tests: `python -m unittest discover -s tests`
"""

TASKS = """# Tasks: item store

## T1: Record an item
- **Covers:** FR-1
- **Test criteria:** AC-1.1, AC-1.2
- **Allowed files:** `src/app.py`, `tests/test_app.py`

## T2: List items
- **Covers:** FR-2
- **Test criteria:** AC-2.1, AC-2.2
- **Allowed files:** `src/app.py`, `tests/test_list.py`
"""


def named(report, number):
    return next(c for c in report["checks"] if c["check"] == number)


class SpecLintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.write(BRIEF, SPEC)

    def write(self, brief=None, spec=None, tasks=None):
        if brief is not None:
            h.write_doc(self.cwd, "docs/01-brief.md", brief)
        if spec is not None:
            h.write_doc(self.cwd, "docs/02-spec.md", spec)
        if tasks is not None:
            h.write_doc(self.cwd, "docs/03-tasks.md", tasks)

    # --- the happy path -----------------------------------------------------

    def test_a_good_spec_scores_every_measured_check(self):
        report = h.lint_json(self.cwd)
        self.assertEqual(report["measured_score"], report["measured_max"])
        self.assertEqual(report["measured_max"], 6)
        self.assertEqual(h.lint(self.cwd).returncode, 0)

    def test_the_four_judged_checks_are_reported_not_guessed(self):
        """A linter that scored 'is this AC measurable?' would be lying."""
        report = h.lint_json(self.cwd)
        self.assertEqual(report["judged_points"], 4)
        judged = {entry["check"] for entry in report["judged"]}
        self.assertEqual(judged, {2, 4, 5, 8})
        measured = {c["check"] for c in report["checks"]}
        self.assertFalse(measured & judged, "a judged check was scored mechanically")

    def test_the_linter_writes_nothing(self):
        """It must be safe to run at any stage, by any actor, under the gate."""
        before = sorted(os.listdir(self.cwd))
        h.lint(self.cwd)
        self.assertEqual(before, sorted(os.listdir(self.cwd)))
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow")))

    # --- check 1: coverage, in both directions ------------------------------

    def test_an_uncovered_requirement_fails_coverage(self):
        self.write(spec=SPEC.replace("- AC-2.1: GET /items returns items newest "
                                     "first.\n", "")
                   .replace("- AC-2.2: GET /items returns [] when the store is "
                            "empty.\n", ""))
        report = h.lint_json(self.cwd)
        check = named(report, 1)
        self.assertFalse(check["pass"])
        self.assertIn("FR-2", check["detail"])
        self.assertEqual(h.lint(self.cwd).returncode, 1)

    def test_an_orphan_ac_fails_coverage(self):
        """An AC for a requirement nobody asked for is scope the human never saw."""
        self.write(spec=SPEC.replace(
            "## Non-goals", "- AC-9.1: some invented thing returns 400.\n\n## Non-goals"))
        check = named(h.lint_json(self.cwd), 1)
        self.assertFalse(check["pass"])
        self.assertIn("FR-9", check["detail"])

    def test_a_bare_mention_of_an_fr_does_not_define_it(self):
        """'as required by FR-3' must not silently add FR-3 to the brief."""
        self.write(brief=BRIEF + "\nThe store is durable, as required by FR-1.\n")
        self.assertTrue(named(h.lint_json(self.cwd), 1)["pass"])

    # --- check 3: an edge case per requirement ------------------------------

    def test_a_requirement_with_no_edge_case_ac_fails(self):
        self.write(spec=SPEC.replace(
            "- AC-1.2: POST /items with a missing name returns 400.",
            "- AC-1.2: POST /items stores the amount it was given."))
        check = named(h.lint_json(self.cwd), 3)
        self.assertFalse(check["pass"])
        self.assertIn("FR-1", check["detail"])

    def test_edge_cases_are_counted_per_requirement_not_per_spec(self):
        """FR-1's edge case must not excuse FR-2 from having one."""
        self.write(spec=SPEC.replace(
            "- AC-2.2: GET /items returns [] when the store is empty.",
            "- AC-2.2: GET /items returns every stored item."))
        check = named(h.lint_json(self.cwd), 3)
        self.assertFalse(check["pass"])
        self.assertIn("FR-2", check["detail"])
        self.assertNotIn("FR-1", check["detail"])

    # --- checks 6 and 7: the only strings approval authorises ---------------

    def test_a_missing_boot_command_fails_check_six(self):
        self.write(spec=SPEC.replace("- Boot: `python src/app.py`\n", ""))
        self.assertFalse(named(h.lint_json(self.cwd), 6)["pass"])
        self.assertTrue(named(h.lint_json(self.cwd), 7)["pass"])

    def test_a_missing_test_command_fails_check_seven(self):
        self.write(spec=SPEC.replace(
            "- Tests: `python -m unittest discover -s tests`\n", ""))
        self.assertFalse(named(h.lint_json(self.cwd), 7)["pass"])

    def test_the_linter_reads_commands_the_way_approve_does(self):
        """If these two ever disagree, the human approves one thing and QA runs
        another. Same extractor, so they cannot."""
        report = h.lint_json(self.cwd)
        h.cf(self.cwd, "init", "--idea", "item store")
        h.walk_to_awaiting_approval(self.cwd)
        self.write(spec=SPEC)
        h.cf(self.cwd, "approve")
        approved = h.read_state(self.cwd)["approved_commands"]
        self.assertEqual(named(report, 6)["detail"], approved["boot"])
        self.assertEqual(named(report, 7)["detail"], approved["test"])

    # --- checks 9 and 10 ----------------------------------------------------

    def test_a_spec_that_drops_the_non_goals_fails_check_nine(self):
        self.write(spec=SPEC.replace("## Non-goals\n- No authentication.\n", ""))
        self.assertFalse(named(h.lint_json(self.cwd), 9)["pass"])

    def test_an_oversized_spec_fails_the_budget_check(self):
        padding = "\n".join("- note %d" % i for i in range(200))
        self.write(spec=SPEC + padding)
        check = named(h.lint_json(self.cwd), 10)
        self.assertFalse(check["pass"])
        self.assertIn("budget 150", check["detail"])

    # --- traceability -------------------------------------------------------

    def test_traceability_is_not_asserted_before_the_planner_has_run(self):
        report = h.lint_json(self.cwd)
        self.assertEqual(report["traceability"]["status"], "n/a")
        self.assertEqual(h.lint(self.cwd).returncode, 0,
                         "a missing task list is not a spec failure")

    def test_traceability_passes_end_to_end(self):
        self.write(tasks=TASKS)
        trace = h.lint_json(self.cwd)["traceability"]
        self.assertEqual(trace["status"], "pass")
        self.assertIn("2 FRs", trace["detail"])

    def test_an_uncovered_requirement_fails_traceability(self):
        self.write(tasks=TASKS.split("## T2:")[0])
        trace = h.lint_json(self.cwd)["traceability"]
        self.assertEqual(trace["status"], "fail")
        self.assertIn("FR-2", trace["detail"])
        self.assertEqual(h.lint(self.cwd).returncode, 1)

    def test_a_double_covered_requirement_fails_traceability(self):
        """Two tasks owning one FR means two tasks fighting over the same file."""
        self.write(tasks=TASKS.replace("- **Covers:** FR-2", "- **Covers:** FR-1"))
        trace = h.lint_json(self.cwd)["traceability"]
        self.assertEqual(trace["status"], "fail")
        self.assertIn("more than one task", trace["detail"])

    def test_a_task_naming_an_ac_the_spec_does_not_define_fails(self):
        """Paraphrase drift between tasks and spec is how bugs get approved."""
        self.write(tasks=TASKS.replace("AC-2.1, AC-2.2", "AC-2.1, AC-2.9"))
        trace = h.lint_json(self.cwd)["traceability"]
        self.assertEqual(trace["status"], "fail")
        self.assertIn("AC-2.9", trace["detail"])

    def test_a_task_list_with_no_task_blocks_fails(self):
        self.write(tasks="# Tasks\nWe will build the thing.\n")
        self.assertEqual(h.lint_json(self.cwd)["traceability"]["status"], "fail")

    # --- degenerate inputs --------------------------------------------------

    def test_a_missing_spec_exits_two_rather_than_scoring_zero(self):
        os.remove(os.path.join(self.cwd, "docs", "02-spec.md"))
        result = h.lint(self.cwd)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(h.lint_json(self.cwd)["readable"])

    def test_a_spec_with_no_brief_says_where_its_requirements_came_from(self):
        """Grading without a brief is weaker. The report must say so rather than
        present a vacuous pass as a verified one."""
        os.remove(os.path.join(self.cwd, "docs", "01-brief.md"))
        report = h.lint_json(self.cwd)
        self.assertTrue(report["readable"])
        self.assertIn("inferred from AC numbering", report["requirements_source"])
        self.assertIn("inferred from AC numbering", named(report, 1)["detail"])

    def test_requirements_come_from_the_brief_when_there_is_one(self):
        report = h.lint_json(self.cwd)
        self.assertEqual(report["requirements_source"], "brief")

    def test_a_happy_path_ac_is_not_mistaken_for_an_edge_case(self):
        """'a non-empty id' contains 'empty' and asserts nothing about an edge."""
        self.write(spec=SPEC.replace(
            "- AC-1.2: POST /items with a missing name returns 400.",
            "- AC-1.2: POST /items returns a non-empty, not-null identifier."))
        check = named(h.lint_json(self.cwd), 3)
        self.assertFalse(check["pass"])
        self.assertIn("FR-1", check["detail"])

    def test_a_genuinely_negative_edge_case_still_counts(self):
        self.write(spec=SPEC.replace(
            "- AC-1.2: POST /items with a missing name returns 400.",
            "- AC-1.2: POST /items with a non-numeric amount is rejected."))
        self.assertTrue(named(h.lint_json(self.cwd), 3)["pass"])

    def test_the_human_report_and_the_json_agree(self):
        text = h.lint(self.cwd).stdout
        report = h.lint_json(self.cwd)
        self.assertIn("MEASURED SCORE: %d/%d" % (report["measured_score"],
                                                 report["measured_max"]), text)
        self.assertIn("TRACEABILITY: %s" % report["traceability"]["status"].upper(),
                      text)



class CriterionTextTest(unittest.TestCase):
    """An AC's text comes from where it is DEFINED, never from a mention.

    imp47-e2e: the spec said "(pinned by AC-7.3)." in its design notes, above
    "- AC-7.3 Edge: with `.nextid` removed ...". The parser kept the first text
    it saw, so the developer and QA were briefed on AC-7.3 as `).` - and QA,
    with nothing to test, recorded no coverage for it.
    """

    def setUp(self):
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_common
        self.common = cf_common

    def test_a_mention_above_the_definition_does_not_become_its_text(self):
        text = ("- Known gap: a reused id is possible (pinned by AC-7.3).\n"
                "## Acceptance criteria\n"
                "- AC-7.3 Edge: with the counter removed, add prints 3.\n")
        self.assertEqual(self.common.ac_entries(text)[(7, 3)],
                         "Edge: with the counter removed, add prints 3.")

    def test_every_way_specs_write_a_definition_counts(self):
        for line, expected in (
                ("- AC-1.1: returns 201.", "returns 201."),
                ("- **AC-1.1** (FR-1) returns 201.", "(FR-1) returns 201."),
                ("1. AC-1.1 returns 201.", "returns 201."),
                ("### AC-1.1: returns 201", "returns 201"),
                ("AC-1.1: returns 201.", "returns 201.")):
            with self.subTest(line):
                text = "See AC-1.1, AC-1.2 below.\n" + line + "\n"
                self.assertEqual(self.common.ac_entries(text)[(1, 1)], expected)

    def test_a_table_row_defines_its_criterion(self):
        text = ("| FR-1 | AC-1.1, AC-1.2 |\n"
                "| AC-1.1 | returns 201 | I |\n")
        self.assertIn("returns 201", self.common.ac_entries(text)[(1, 1)])

    def test_ids_and_their_order_do_not_depend_on_where_they_are_defined(self):
        text = ("Covers AC-2.1 and AC-1.1.\n"
                "- AC-1.1: first.\n- AC-2.1: second.\n")
        self.assertEqual(list(self.common.ac_entries(text)), [(2, 1), (1, 1)])

    def test_an_id_that_is_only_mentioned_keeps_its_mention(self):
        text = "Edge cases are in AC-3.2: an empty title is refused.\n"
        self.assertEqual(self.common.ac_entries(text)[(3, 2)],
                         "an empty title is refused.")

    def test_nfr_criteria_follow_the_same_rule(self):
        text = ("Speed is pinned by AC-N1.1).\n"
                "- AC-N1.1: p95 under 200 ms. Measured by: benchmark\n")
        self.assertEqual(self.common.nfr_ac_entries(text)[(1, 1)],
                         "p95 under 200 ms. Measured by: benchmark")


if __name__ == "__main__":
    unittest.main()
