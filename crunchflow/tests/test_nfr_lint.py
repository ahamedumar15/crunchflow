"""IMP-7 - non-functional requirements in the spec linter.

`NFR-n` requirements, with criteria `AC-Nn.m`, each of which must say how it
is measured: `Measured by: benchmark | automated scan | manual`. The edge-case
check stays an FR check.

The acceptance criteria under test:
- a spec with NFRs lints cleanly;
- an NFR criterion without a measurement method fails the lint;
- an existing FR-only spec lints exactly as it did.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))
import helpers as h  # noqa: E402
import cf_common as common  # noqa: E402
from test_spec_lint import BRIEF, SPEC  # noqa: E402

NFR_BRIEF = BRIEF.replace("## Non-goals", """## Non-functional requirements
- **NFR-1:** Listing stays fast with a realistic number of items.
- **NFR-2:** No known-vulnerable dependency ships.

## Non-goals""")

NFR_CRITERIA = """
## Non-functional criteria
- AC-N1.1: GET /items returns 1,000 items in under 200 ms at p95. Measured by: benchmark (`python bench/list_items.py`).
- AC-N2.1: The dependency audit reports no known vulnerability. **Measured by:** automated scan (`pip-audit`).
- AC-N2.2: A reviewer confirms no secret is committed to the repo. Measured by - manual
"""

NFR_SPEC = SPEC.replace("\n## Non-goals", NFR_CRITERIA + "\n## Non-goals", 1)


class NfrLintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.write(NFR_BRIEF, NFR_SPEC)

    def write(self, brief, spec):
        h.write_doc(self.cwd, "docs/01-brief.md", brief)
        h.write_doc(self.cwd, "docs/02-spec.md", spec)

    # --- AC: a spec with NFRs lints cleanly ---------------------------------

    def test_a_spec_with_measured_nfrs_lints_cleanly(self):
        report = h.lint_json(self.cwd)
        self.assertEqual(report["nfr"]["status"], "pass", report["nfr"])
        self.assertEqual(report["measured_score"], report["measured_max"])
        self.assertEqual(h.lint(self.cwd).returncode, 0)
        self.assertIn("2 NFRs -> 3 criteria", report["nfr"]["detail"])
        self.assertIn("automated scan, benchmark, manual", report["nfr"]["detail"])

    def test_the_human_report_shows_the_nfr_line(self):
        self.assertIn("NFR: PASS", h.lint(self.cwd).stdout)

    def test_nfrs_are_not_counted_as_frs(self):
        """NFR-1 is not FR-1, and AC-N1.1 is not an AC of FR-1."""
        report = h.lint_json(self.cwd)
        coverage = next(c for c in report["checks"] if c["check"] == 1)
        self.assertIn("2/2 FRs covered", coverage["detail"])
        self.assertIn("4 ACs total", coverage["detail"])

    def test_the_edge_case_check_does_not_apply_to_nfrs(self):
        """No NFR criterion here is an edge case, and none needs to be."""
        report = h.lint_json(self.cwd)
        edge = next(c for c in report["checks"] if c["check"] == 3)
        self.assertTrue(edge["pass"], edge)
        self.assertIn("2/2 FRs", edge["detail"])

    def test_nfrs_declared_only_in_the_spec_are_accepted_without_a_brief_list(self):
        self.write(BRIEF, NFR_SPEC.replace(
            "## Non-functional criteria",
            "## Non-functional criteria\n- NFR-1: listing is fast.\n"
            "- NFR-2: no vulnerable dependency."))
        self.assertEqual(h.lint_json(self.cwd)["nfr"]["status"], "pass")

    # --- AC: an NFR criterion without a measurement method fails ------------

    def test_an_nfr_criterion_with_no_measurement_method_fails_the_lint(self):
        self.write(NFR_BRIEF, NFR_SPEC.replace(
            " Measured by: benchmark (`python bench/list_items.py`).", ""))
        report = h.lint_json(self.cwd)
        self.assertEqual(report["nfr"]["status"], "fail")
        self.assertIn("AC-N1.1 does not say how it is measured", report["nfr"]["detail"])
        result = h.lint(self.cwd)
        self.assertEqual(result.returncode, 1)
        self.assertIn("NFR: FAIL", result.stdout)

    def test_a_method_outside_the_three_does_not_count(self):
        self.write(NFR_BRIEF, NFR_SPEC.replace("Measured by: benchmark", "Measured by: vibes"))
        self.assertEqual(h.lint_json(self.cwd)["nfr"]["status"], "fail")

    def test_merely_mentioning_a_benchmark_is_not_naming_the_method(self):
        self.write(NFR_BRIEF, NFR_SPEC.replace(
            "Measured by: benchmark (`python bench/list_items.py`).",
            "We have a benchmark somewhere."))
        self.assertEqual(h.lint_json(self.cwd)["nfr"]["status"], "fail")

    def test_an_nfr_with_no_criterion_fails(self):
        self.write(NFR_BRIEF, NFR_SPEC.replace(
            "- AC-N1.1: GET /items returns 1,000 items in under 200 ms at p95. "
            "Measured by: benchmark (`python bench/list_items.py`).\n", ""))
        report = h.lint_json(self.cwd)
        self.assertEqual(report["nfr"]["status"], "fail")
        self.assertIn("NFR-1 has no criterion", report["nfr"]["detail"])
        self.assertEqual(h.lint(self.cwd).returncode, 1)

    def test_an_nfr_criterion_for_an_undeclared_nfr_fails(self):
        self.write(NFR_BRIEF, NFR_SPEC.replace("AC-N2.2", "AC-N3.1"))
        detail = h.lint_json(self.cwd)["nfr"]["detail"]
        self.assertIn("AC-N3.x belong to NFR-3, which the brief does not declare", detail)

    def test_the_measured_score_is_untouched_by_an_nfr_failure(self):
        """The NFR check fails the run like LAYOUT does; it is not a SPEC SCORE
        point, so the 6 measured + 4 judged split stays what it is."""
        self.write(NFR_BRIEF, NFR_SPEC.replace("Measured by: benchmark", "Timed"))
        report = h.lint_json(self.cwd)
        self.assertEqual(report["measured_score"], 6)
        self.assertEqual(report["measured_max"], 6)

    # --- AC: FR-only specs are unchanged ------------------------------------

    def test_an_fr_only_spec_reports_no_nfr_section(self):
        self.write(BRIEF, SPEC)
        report = h.lint_json(self.cwd)
        self.assertEqual(report["nfr"]["status"], "n/a")
        text = h.lint(self.cwd).stdout
        self.assertNotIn("NFR", text)
        self.assertEqual(h.lint(self.cwd).returncode, 0)

    def test_an_fr_only_spec_scores_exactly_as_with_the_nfrs_removed(self):
        with_nfrs = h.lint_json(self.cwd)
        self.write(BRIEF, SPEC)
        without = h.lint_json(self.cwd)
        strip = lambda checks: [(c["check"], c["pass"]) for c in checks]  # noqa: E731
        self.assertEqual(strip(with_nfrs["checks"]), strip(without["checks"]))
        self.assertEqual(with_nfrs["measured_score"], without["measured_score"])


class ArchitectBriefingTest(unittest.TestCase):
    """The architects design from a slice of the brief; an NFR left out of it
    is one no design accounts for."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def briefing(self, brief_text, *flags):
        h.write_doc(self.cwd, "docs/01-brief.md", brief_text)
        return subprocess.run(
            [sys.executable, os.path.join(h.ROOT, "scripts", "cf_brief.py"),
             "architect", "--lens", "speed"] + list(flags),
            cwd=self.cwd, capture_output=True, text=True, encoding="utf-8")

    def test_nfrs_reach_the_architects(self):
        data = json.loads(self.briefing(NFR_BRIEF, "--json").stdout)
        self.assertEqual([r["id"] for r in data["non_functional"]], ["NFR-1", "NFR-2"])
        self.assertEqual([r["id"] for r in data["requirements"]], ["FR-1", "FR-2"])
        self.assertIn("## Non-functional requirements (2)", self.briefing(NFR_BRIEF).stdout)

    def test_an_fr_only_briefing_has_no_nfr_section(self):
        self.assertEqual(json.loads(self.briefing(BRIEF, "--json").stdout)
                         ["non_functional"], [])
        self.assertNotIn("Non-functional", self.briefing(BRIEF).stdout)


class ParserTest(unittest.TestCase):
    def test_fr_and_ac_patterns_never_match_nfr_ids(self):
        text = "- NFR-1: fast\n- AC-N1.1: p95 < 200 ms. Measured by: benchmark\n"
        self.assertEqual(common.fr_entries(text), {})
        self.assertEqual(common.ac_entries(text), {})
        self.assertEqual(common.nfr_entries(text), {1: "fast"})
        self.assertEqual(list(common.nfr_ac_entries(text)), [(1, 1)])

    def test_the_three_methods_are_recognised(self):
        for text, method in (("Measured by: benchmark", "benchmark"),
                             ("**Measured by:** Automated  scan", "automated scan"),
                             ("measured by - manual review", "manual"),
                             ("Measured by: guesswork", None),
                             ("needs a benchmark", None)):
            with self.subTest(text):
                self.assertEqual(common.measurement_method(text), method)


if __name__ == "__main__":
    unittest.main()
