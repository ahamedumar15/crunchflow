"""Structured handoffs — cf_handoff.py.

Every agent's final message lands in the orchestrator's context and is re-sent
on every turn for the rest of the run. Seven agents replying in prose meant the
orchestrator carried seven paragraphs and re-derived facts out of them by
reasoning — expensive, and wrong often enough to matter.

A reply is now a declared shape. These tests hold two lines in place: the
parser must be tolerant about presentation (agents write markdown) and strict
about content (a missing VERDICT must fail loudly rather than be guessed at),
and the two deliberate exemptions — CONCERNS, and over-budget-is-a-warning —
must stay exemptions, because neither a chatty agent nor an agent raising an
alarm should be able to strand a build.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

HANDOFF = os.path.join(h.ROOT, "scripts", "cf_handoff.py")
sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_handoff  # noqa: E402


def run(*args, **kwargs):
    return subprocess.run([sys.executable, HANDOFF] + list(args),
                          input=kwargs.get("stdin"), capture_output=True,
                          text=True)


class ParsingTest(unittest.TestCase):
    """Tolerant about presentation, strict about content."""

    def test_a_clean_reply_parses(self):
        report = cf_handoff.parse("qa", "VERDICT: PASS\nREASON: all green\n")
        self.assertTrue(report["ok"])
        self.assertEqual(report["fields"]["VERDICT"], "PASS")
        self.assertEqual(report["fields"]["REASON"], "all green")

    def test_markdown_furniture_is_ignored(self):
        """Agents write markdown. The parser should not care."""
        for reply in ("- **VERDICT:** FAIL\n- **REASON:** AC-5.2 broke\n",
                      "* VERDICT : fail\n* REASON: AC-5.2 broke\n",
                      "**VERDICT**: FAIL\n**REASON**: AC-5.2 broke\n"):
            report = cf_handoff.parse("qa", reply)
            self.assertTrue(report["ok"], reply)
            self.assertEqual(report["fields"]["VERDICT"], "FAIL", reply)

    def test_an_enum_is_normalised_to_its_declared_casing(self):
        report = cf_handoff.parse("qa", "VERDICT: pass\nREASON: x\n")
        self.assertEqual(report["fields"]["VERDICT"], "PASS")

    def test_an_invalid_enum_is_an_error_not_a_guess(self):
        report = cf_handoff.parse("qa", "VERDICT: mostly fine\nREASON: x\n")
        self.assertFalse(report["ok"])
        self.assertIn("VERDICT expected one of PASS/FAIL", report["errors"][0])

    def test_a_missing_required_field_fails_loudly(self):
        report = cf_handoff.parse("qa", "REASON: it broke\n")
        self.assertFalse(report["ok"])
        self.assertIn("VERDICT is missing", report["errors"])

    def test_an_optional_field_may_be_absent(self):
        report = cf_handoff.parse("qa", "VERDICT: PASS\nREASON: green\n")
        self.assertTrue(report["ok"])
        self.assertNotIn("FAILING_TASKS", report["fields"])

    def test_lists_are_split_and_cleaned(self):
        report = cf_handoff.parse(
            "developer",
            "TASK: T1\nTESTS: `test_a`, test_b , \nRESULT: 3 passed\n")
        self.assertEqual(report["fields"]["TESTS"], ["test_a", "test_b"])

    def test_a_none_placeholder_is_an_empty_list_not_a_value(self):
        report = cf_handoff.parse(
            "developer",
            "TASK: T1\nTESTS: test_a\nRESULT: 3 passed\nGRANTS: none\n")
        self.assertEqual(report["fields"]["GRANTS"], [])

    def test_an_out_of_range_integer_is_refused(self):
        report = cf_handoff.parse(
            "judge", "SPEC_SCORE: 93\nMEASURED: 6/6\nBASE: simplicity\n")
        self.assertFalse(report["ok"])
        self.assertIn("expected 0-10, got 93", report["errors"][0])

    def test_a_score_written_as_a_fraction_still_parses(self):
        report = cf_handoff.parse(
            "judge", "SPEC_SCORE: 9/10\nMEASURED: 6/6\nBASE: speed\n")
        self.assertTrue(report["ok"])
        self.assertEqual(report["fields"]["SPEC_SCORE"], 9)

    def test_prose_around_the_fields_is_ignored(self):
        report = cf_handoff.parse(
            "qa",
            "I ran everything and here is what I found.\n"
            "VERDICT: FAIL\n"
            "The suite was red in two places.\n"
            "REASON: AC-5.2 returns 500\n")
        self.assertTrue(report["ok"])
        self.assertEqual(report["fields"]["VERDICT"], "FAIL")

    def test_a_restated_field_does_not_override_the_first(self):
        report = cf_handoff.parse(
            "qa", "VERDICT: FAIL\nREASON: broke\nVERDICT: PASS\n")
        self.assertEqual(report["fields"]["VERDICT"], "FAIL")

    def test_an_empty_reply_reports_every_missing_field(self):
        report = cf_handoff.parse("developer", "")
        self.assertFalse(report["ok"])
        self.assertEqual(sorted(report["errors"]),
                         ["RESULT is missing", "TASK is missing",
                          "TESTS is missing"])

    # --- the planner's task rows -------------------------------------------

    def test_task_rows_are_parsed_into_the_work_list(self):
        report = cf_handoff.parse(
            "planner",
            "TASKS: 2\n"
            "T1: Walking skeleton — files: `src/app.py`, `tests/test_app.py`\n"
            "T2: Record an expense - files: src/app.py, src/store.py\n")
        self.assertTrue(report["ok"])
        self.assertEqual([t["id"] for t in report["tasks"]], ["T1", "T2"])
        self.assertEqual(report["tasks"][0]["title"], "Walking skeleton")
        self.assertEqual(report["tasks"][0]["files"],
                         ["src/app.py", "tests/test_app.py"])

    def test_a_task_row_with_no_files_is_refused(self):
        """The orchestrator locks the scope guard from these rows, so a row
        with no files is a task nobody can implement."""
        report = cf_handoff.parse("planner", "TASKS: 1\nT1: Do the thing\n")
        self.assertFalse(report["ok"])
        self.assertIn("no files listed for T1", report["errors"])

    def test_no_task_rows_at_all_is_refused(self):
        report = cf_handoff.parse("planner", "TASKS: 3\n")
        self.assertFalse(report["ok"])
        self.assertIn("no `Tn: title - files: ...` rows found", report["errors"])

    def test_a_miscounted_task_total_warns_and_trusts_the_rows(self):
        report = cf_handoff.parse(
            "planner", "TASKS: 5\nT1: One - files: a.py\nT2: Two - files: b.py\n")
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["tasks"]), 2)
        self.assertIn("using the rows", report["warnings"][0])

    # --- the two deliberate exemptions --------------------------------------

    def test_over_budget_warns_but_does_not_strand_the_build(self):
        reply = ("TASK: T1\nTESTS: a\nRESULT: 3 passed\n"
                 + "filler line\n" * 20)
        report = cf_handoff.parse("developer", reply)
        self.assertTrue(report["ok"], "a chatty agent must not fail the build")
        self.assertTrue(report["over_budget"])
        self.assertIn("against a 8-line budget", report["warnings"][0])

    def test_concerns_is_never_counted_against_the_budget(self):
        """An agent raising an alarm must not be told it exceeded a budget."""
        short = cf_handoff.parse(
            "developer", "TASK: T1\nTESTS: a\nRESULT: 3 passed\n")
        with_concern = cf_handoff.parse(
            "developer",
            "TASK: T1\nTESTS: a\nRESULT: 3 passed\n"
            "CONCERNS: AC-1.2 contradicts AC-1.1 and I could not satisfy both\n")
        self.assertEqual(short["lines"], with_concern["lines"])
        self.assertFalse(with_concern["over_budget"])

    def test_concerns_is_carried_through_in_full(self):
        text = ("AC-1.2 contradicts AC-1.1; satisfying one breaks the other, "
                "and I did not edit the spec because it is frozen.")
        report = cf_handoff.parse(
            "developer",
            "TASK: T1\nTESTS: a\nRESULT: 3 passed\nCONCERNS: %s\n" % text)
        self.assertEqual(report["fields"]["CONCERNS"], text)


class SchemaTest(unittest.TestCase):
    def test_every_role_has_a_schema_and_a_budget(self):
        for role in cf_handoff.ROLES:
            schema = cf_handoff.SCHEMAS[role]
            self.assertGreater(schema["max_lines"], 0, role)
            self.assertTrue(schema["fields"], role)
            self.assertTrue(any(required
                                for _n, required, _k, _d in schema["fields"]),
                            "%s has no required field" % role)

    def test_the_schema_is_printable_for_a_prompt(self):
        for role in cf_handoff.ROLES:
            text = cf_handoff.render_schema(role)
            self.assertIn("Budget:", text)
            for name, required, _kind, _doc in cf_handoff.SCHEMAS[role]["fields"]:
                if required:
                    self.assertIn(name, text, role)

    def test_the_roles_are_the_seven_shipped_agents(self):
        agents = set(n[:-3] for n in os.listdir(os.path.join(h.ROOT, "agents"))
                     if n.endswith(".md"))
        self.assertEqual(set(cf_handoff.ROLES), agents)


class CliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def test_parse_exits_zero_on_a_valid_reply(self):
        result = run("parse", "qa", "--text", "VERDICT: PASS\nREASON: green")
        self.assertEqual(result.returncode, 0)
        self.assertIn("OK", result.stdout)

    def test_parse_exits_one_on_a_missing_field(self):
        result = run("parse", "qa", "--text", "REASON: green")
        self.assertEqual(result.returncode, 1)
        self.assertIn("VERDICT is missing", result.stdout)
        self.assertIn("Do not infer the missing field", result.stdout)

    def test_a_reply_can_arrive_on_stdin(self):
        result = run("parse", "qa", stdin="VERDICT: FAIL\nREASON: red\n")
        self.assertEqual(result.returncode, 0)

    def test_a_reply_can_arrive_from_a_file(self):
        path = os.path.join(self.cwd, "reply.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("VERDICT: PASS\nREASON: green\n")
        result = run("parse", "qa", "--file", path, "--json")
        self.assertEqual(json.loads(result.stdout)["fields"]["VERDICT"], "PASS")

    def test_json_output_is_machine_readable(self):
        result = run("parse", "planner", "--json", "--text",
                     "TASKS: 1\nT1: Skeleton - files: src/app.py, tests/t.py")
        data = json.loads(result.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["tasks"][0]["files"], ["src/app.py", "tests/t.py"])

    def test_an_unknown_role_is_refused(self):
        self.assertEqual(run("parse", "wizard", "--text", "x").returncode, 2)

    def test_schema_prints_the_shape(self):
        result = run("schema", "developer")
        self.assertEqual(result.returncode, 0)
        self.assertIn("TASK:", result.stdout)
        self.assertIn("CONCERNS", result.stdout)

    def test_the_script_writes_nothing(self):
        before = sorted(os.listdir(self.cwd))
        run("parse", "qa", "--text", "VERDICT: PASS\nREASON: x")
        self.assertEqual(before, sorted(os.listdir(self.cwd)))


if __name__ == "__main__":
    unittest.main()
