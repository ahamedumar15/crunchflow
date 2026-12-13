"""IMP-4 - tests say which acceptance criterion they are for.

Traceability used to resolve AC -> task -> code -> test through files alone: a
test counted for a criterion because it sat in the same task as the code. That
says a test is NEAR a criterion, not that it is FOR it. Now each test can name
its criterion - `test_ac_3_1_...`, or `AC-3.1` in a comment or title - and the
trace reports, per criterion, which developer and QA tests name it.

The acceptance criteria under test:
- an AC no test names is a warning, or a gap (exit 1) under
  `traceability: strict`;
- the ACs QA records as covered (`qa-record --acs`) are compared with the ones
  its tests name, and any difference is reported, both ways.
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
from test_traceability import BRIEF, SPEC, TASKS, QA_REPORT, INDEX, TRACE  # noqa: E402

ALL = ("AC-1.1", "AC-1.2", "AC-2.1", "AC-2.2")

NAMED_APP = '''import unittest


class AppTest(unittest.TestCase):
    def test_ac_1_1_valid_body_returns_201(self):
        pass

    def test_missing_name(self):
        """AC-1.2: a missing name is refused."""
        pass
'''

NAMED_LIST = '''# AC-2.1 and AC-2.2: listing
def test_ac2_1_newest_first():
    pass


def test_empty():
    # AC-2.2
    pass
'''


def trace(cwd, *args):
    return subprocess.run([sys.executable, TRACE] + list(args),
                          cwd=cwd, capture_output=True, text=True)


def trace_json(cwd):
    return json.loads(trace(cwd, "--json").stdout)


def row(report, ac_id):
    return next(r for r in report["rows"] if r["criterion"] == ac_id)


class ScannerTest(unittest.TestCase):
    """common.ac_tags, which the index calls for every test file."""

    def test_ac_x_y_in_text_is_attributed_to_the_function_it_sits_in(self):
        sigs = [{"name": "test_x", "kind": "function", "line": 1, "end_line": 3}]
        tags = common.ac_tags("def test_x():\n    # AC-1.2\n    pass\n", sigs)
        self.assertEqual(tags, {"AC-1.2": ["test_x"]})

    def test_a_test_name_names_its_criterion(self):
        sigs = [{"name": "T.test_ac_6_3_second_delete", "kind": "method",
                 "line": 2, "end_line": 3}]
        tags = common.ac_tags("class T:\n  def test_ac_6_3_second_delete(self):\n"
                              "    pass\n", sigs)
        self.assertEqual(tags, {"AC-6.3": ["T.test_ac_6_3_second_delete"]})

    def test_a_tag_outside_any_function_belongs_to_the_file(self):
        self.assertEqual(common.ac_tags("# covers AC-9.1\n", []),
                         {"AC-9.1": ["(file)"]})

    def test_names_that_only_look_like_a_tag_are_not_counted(self):
        sigs = [{"name": "test_vacuum_1_2", "kind": "function", "line": 1},
                {"name": "test_ac_12", "kind": "function", "line": 2},
                {"name": "test_back_1_2", "kind": "function", "line": 3}]
        self.assertEqual(common.ac_tags("x\ny\nz\n", sigs), {})

    def test_an_untagged_file_has_no_tags(self):
        self.assertEqual(common.ac_tags("def test_a():\n    pass\n",
                                        [{"name": "test_a", "line": 1}]), {})


class NamingTraceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "item store")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        h.cf(self.cwd, "set-stage", "analyst")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_doc(self.cwd, "docs/02-spec.md", SPEC)
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS)
        h.write_doc(self.cwd, "src/app.py", "def create(b):\n    return 201\n")
        h.write_doc(self.cwd, "src/store.py", "def save(r):\n    return r\n")
        h.write_doc(self.cwd, "docs/04-qa-report.md", QA_REPORT)

    def tests(self, app="def test_a():\n    pass\n",
              listing="def test_b():\n    pass\n"):
        h.write_doc(self.cwd, "tests/test_app.py", app)
        h.write_doc(self.cwd, "tests/test_list.py", listing)
        self.reindex()

    def reindex(self):
        subprocess.run([sys.executable, INDEX, "build"], cwd=self.cwd,
                       capture_output=True, check=True)

    def strict(self):
        h.cf(self.cwd, "config", "--traceability", "strict", "--force")

    def qa(self, acs, files="tests/qa/test_contract.py"):
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "set-stage", "qa")
        h.cf(self.cwd, "qa-record", "--acs", acs, "--files", files)

    # --- the index ---------------------------------------------------------

    def test_the_index_records_tags_for_test_files_in_both_forms(self):
        self.tests(NAMED_APP, NAMED_LIST)
        with open(os.path.join(self.cwd, ".crunchflow", "context", "symbols.json"),
                  encoding="utf-8") as f:
            files = dict((e["path"], e) for e in json.load(f)["files"])
        self.assertEqual(files["tests/test_app.py"]["ac_tags"], {
            "AC-1.1": ["AppTest.test_ac_1_1_valid_body_returns_201"],
            "AC-1.2": ["AppTest.test_missing_name"]})
        self.assertEqual(files["tests/test_list.py"]["ac_tags"], {
            "AC-2.1": ["(file)", "test_ac2_1_newest_first"],
            "AC-2.2": ["(file)", "test_empty"]})
        self.assertNotIn("ac_tags", files["src/app.py"])

    def test_an_index_built_before_tagging_is_rebuilt_not_misread(self):
        self.tests(NAMED_APP, NAMED_LIST)
        path = os.path.join(self.cwd, ".crunchflow", "context", "symbols.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for entry in data["files"]:
            entry.pop("ac_tags", None)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        report = trace_json(self.cwd)
        self.assertEqual(report["counts"]["named"], 4)

    # --- per-criterion naming ----------------------------------------------

    def test_each_criterion_lists_the_developer_tests_that_name_it(self):
        self.tests(NAMED_APP, NAMED_LIST)
        report = trace_json(self.cwd)
        self.assertEqual(row(report, "AC-1.1")["named_by"], {
            "developer": ["tests/test_app.py::AppTest.test_ac_1_1_valid_body_returns_201"],
            "qa": []})
        self.assertEqual(report["counts"]["named"], 4)
        self.assertEqual(report["warnings"], [])
        self.assertTrue(report["ok"])

    def test_qa_tests_are_counted_on_their_own_side(self):
        self.tests(NAMED_APP, NAMED_LIST)
        h.write_doc(self.cwd, "tests/qa/test_contract.py",
                    "def test_ac_1_2_rejects_missing_name():\n    pass\n")
        self.qa("AC-1.2")
        self.reindex()
        by = row(trace_json(self.cwd), "AC-1.2")["named_by"]
        self.assertEqual(by["qa"],
                         ["tests/qa/test_contract.py::test_ac_1_2_rejects_missing_name"])
        self.assertEqual(by["developer"], ["tests/test_app.py::AppTest.test_missing_name"])

    def test_the_table_shows_who_names_each_criterion(self):
        self.tests(NAMED_APP, "def test_b():\n    pass\n")
        out = trace(self.cwd).stdout
        self.assertIn("| Tests naming it |", out)
        self.assertIn("| 1 dev |", out)
        self.assertIn("| **none** |", out)
        self.assertIn("2/4 criteria are named by at least one test", out)

    # --- AC: unnamed criterion = warning, or a gap when strict --------------

    def test_an_unnamed_criterion_is_a_warning_by_default(self):
        self.tests(NAMED_APP, "def test_b():\n    pass\n")
        report = trace_json(self.cwd)
        self.assertFalse(report["strict"])
        self.assertTrue(report["ok"])
        self.assertEqual(report["gaps"], [])
        for ac in ("AC-2.1", "AC-2.2"):
            self.assertTrue(any(w.startswith("%s is named by no test" % ac)
                                for w in report["warnings"]), report["warnings"])
        result = trace(self.cwd)
        self.assertEqual(result.returncode, 0)
        self.assertIn("**Warnings:**", result.stdout)

    def test_an_unnamed_criterion_is_a_gap_under_strict(self):
        self.tests(NAMED_APP, "def test_b():\n    pass\n")
        self.strict()
        report = trace_json(self.cwd)
        self.assertTrue(report["strict"])
        self.assertFalse(report["ok"])
        self.assertEqual(sorted(g.split()[0] for g in report["gaps"]),
                         ["AC-2.1", "AC-2.2"])
        result = trace(self.cwd)
        self.assertEqual(result.returncode, 1)
        self.assertIn("**Unresolved:**", result.stdout)

    def test_strict_passes_when_every_criterion_is_named(self):
        self.tests(NAMED_APP, NAMED_LIST)
        self.strict()
        report = trace_json(self.cwd)
        self.assertTrue(report["ok"], report["gaps"])
        self.assertEqual(trace(self.cwd).returncode, 0)

    def test_a_tag_the_spec_does_not_declare_is_reported(self):
        self.tests(NAMED_APP + "\n\ndef test_ac_7_7_ghost():\n    pass\n", NAMED_LIST)
        self.assertIn("tests name AC-7.7, which the approved spec does not declare",
                      trace_json(self.cwd)["warnings"])

    # --- AC: QA's --acs compared with its tests' tags -----------------------

    def test_qa_claiming_an_ac_no_qa_test_names_is_reported(self):
        self.tests(NAMED_APP, NAMED_LIST)
        h.write_doc(self.cwd, "tests/qa/test_contract.py",
                    "def test_ac_1_1_created():\n    pass\n")
        self.qa("AC-1.1,AC-2.1")
        self.reindex()
        warnings = trace_json(self.cwd)["warnings"]
        self.assertIn("QA recorded AC-2.1 as covered, but no QA test names it", warnings)
        self.assertFalse(any("AC-1.1" in w for w in warnings), warnings)

    def test_qa_tests_naming_an_ac_qa_did_not_record_is_reported(self):
        self.tests(NAMED_APP, NAMED_LIST)
        h.write_doc(self.cwd, "tests/qa/test_contract.py",
                    "def test_ac_1_1_created():\n    pass\n\n\n"
                    "def test_ac_2_2_empty():\n    pass\n")
        self.qa("AC-1.1")
        self.reindex()
        self.assertIn("QA tests name AC-2.2, but QA did not record it as covered",
                      trace_json(self.cwd)["warnings"])

    def test_matching_qa_claims_raise_nothing(self):
        self.tests(NAMED_APP, NAMED_LIST)
        h.write_doc(self.cwd, "tests/qa/test_contract.py",
                    "def test_ac_1_1_created():\n    pass\n")
        self.qa("AC-1.1")
        self.reindex()
        self.assertEqual(trace_json(self.cwd)["warnings"], [])

    def test_the_written_summary_carries_the_counts_and_warnings(self):
        self.tests(NAMED_APP, "def test_b():\n    pass\n")
        out = trace(self.cwd, "--write").stdout
        self.assertIn("2/4 criteria named by a test", out)
        self.assertIn("WARN: AC-2.1 is named by no test", out)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def config(self):
        with open(os.path.join(self.cwd, ".crunchflow", "config.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def test_the_default_is_standard(self):
        self.assertEqual(common.load_config(self.cwd)["traceability"], "standard")
        self.assertIn("traceability", h.cf(self.cwd, "config").stdout)

    def test_setting_strict_keeps_the_layout(self):
        h.cf(self.cwd, "config", "--code-roots", "lib", "--test-roots", "spec")
        h.cf(self.cwd, "config", "--traceability", "strict")
        config = self.config()
        self.assertEqual(config["traceability"], "strict")
        self.assertEqual(config["code_roots"], ["lib"])
        self.assertEqual(config["test_roots"], ["spec"])

    def test_a_layout_change_keeps_traceability(self):
        h.cf(self.cwd, "config", "--traceability", "strict")
        h.cf(self.cwd, "config", "--code-roots", "lib")
        self.assertEqual(self.config()["traceability"], "strict")

    def test_an_unknown_mode_is_refused(self):
        r = h.cf(self.cwd, "config", "--traceability", "lenient", check=False)
        self.assertNotEqual(r.returncode, 0)

    def test_it_cannot_change_mid_run_without_force(self):
        h.cf(self.cwd, "init", "--idea", "x")
        r = h.cf(self.cwd, "config", "--traceability", "strict", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(common.load_config(self.cwd)["traceability"], "standard")


if __name__ == "__main__":
    unittest.main()
