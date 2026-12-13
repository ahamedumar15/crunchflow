"""Mechanized traceability — cf_trace.py (R10) and file affinity (R9).

The traceability table is the artifact that claims the build did what was
asked, and it used to be written by a model reading four documents. That is
the one artifact where inference is least acceptable: a model can complete a
cell it could not actually resolve, and the resulting table looks exactly like
a true one.

So these tests care most about the negative space. A gap must show as a gap —
an FR with no AC, an AC no task covers, a task with no test file, a path that
was never written. And the table must never be produced at all from an index
that is not built from the approved spec, because a traceability table drawn
from unapproved bytes is worse than none.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

TRACE = os.path.join(h.ROOT, "scripts", "cf_trace.py")
INDEX = os.path.join(h.ROOT, "scripts", "cf_index.py")

BRIEF = """# Brief

## Functional requirements
1. **FR-1:** POST /items stores an item and returns 201.
2. **FR-2:** GET /items lists items newest first.

## Non-goals
- No auth.

## Constraints
- Python 3.9+, stdlib only.
"""

SPEC = """# Spec: item store
SPEC SCORE: 9/10

## Acceptance criteria
- AC-1.1: POST /items with a valid body returns 201 and an id.
- AC-1.2: POST /items with a missing name returns 400.
- AC-2.1: GET /items returns items newest first.
- AC-2.2: GET /items returns [] when the store is empty.

## Non-goals
- No auth.

## How to run
- Boot: `python src/app.py`
- Tests: `python -m unittest discover -s tests`
"""

TASKS = """# Tasks

## T1: Record an item
- **Covers:** FR-1
- **Description:** POST /items validates and stores.
- **Test criteria:** AC-1.1, AC-1.2
- **Allowed files:** `src/app.py`, `tests/test_app.py`

## T2: List items
- **Covers:** FR-2
- **Description:** GET /items returns rows newest first.
- **Test criteria:** AC-2.1, AC-2.2
- **Allowed files:** `src/store.py`, `tests/test_list.py`
"""

QA_REPORT = "# QA Report\nVERDICT: PASS\n\n## Test run\n8 passed.\n"


def trace(cwd, *args):
    return subprocess.run([sys.executable, TRACE] + list(args),
                          cwd=cwd, capture_output=True, text=True)


def trace_json(cwd):
    result = trace(cwd, "--json")
    return json.loads(result.stdout)


class TraceabilityTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "item store")
        self.stand_up()

    def stand_up(self, tasks=TASKS, spec=SPEC):
        # Re-standing-up with a different fixture means starting a fresh run:
        # the state machine refuses to walk backwards, which is the point of it.
        if h.read_state(self.cwd).get("stage") != "idle":
            h.cf(self.cwd, "reset", "--force")
            h.cf(self.cwd, "init", "--idea", "item store")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        h.cf(self.cwd, "set-stage", "analyst")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_doc(self.cwd, "docs/02-spec.md", spec)
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", tasks)
        h.write_doc(self.cwd, "src/app.py", "def create(b):\n    return 201\n")
        h.write_doc(self.cwd, "src/store.py", "def save(r):\n    return r\n")
        h.write_doc(self.cwd, "tests/test_app.py", "def test_a():\n    pass\n")
        h.write_doc(self.cwd, "tests/test_list.py", "def test_b():\n    pass\n")
        h.write_doc(self.cwd, "docs/04-qa-report.md", QA_REPORT)
        self.reindex()

    def reindex(self):
        subprocess.run([sys.executable, INDEX, "build"], cwd=self.cwd,
                       capture_output=True)

    # --- the chain resolves -------------------------------------------------

    def test_every_criterion_resolves_end_to_end(self):
        report = trace_json(self.cwd)
        self.assertTrue(report["ok"])
        self.assertEqual(report["counts"]["resolved"], 4)
        self.assertEqual(report["counts"]["unresolved"], 0)
        self.assertEqual(report["gaps"], [])
        self.assertEqual(trace(self.cwd).returncode, 0)

    def test_each_link_in_the_chain_is_present(self):
        row = next(r for r in trace_json(self.cwd)["rows"]
                   if r["criterion"] == "AC-1.2")
        self.assertEqual(row["requirement"], "FR-1")
        self.assertIn("POST /items with a missing name", row["criterion_text"])
        self.assertTrue(row["edge_case"])
        self.assertEqual(row["tasks"], ["T1"])
        self.assertEqual(row["code"], ["src/app.py"])
        self.assertEqual(row["tests"], ["tests/test_app.py"])

    def test_code_and_tests_are_split_by_what_the_gate_calls_them(self):
        """The columns come from the symbol index's classification, which is
        the same config the scope guard polices by."""
        row = next(r for r in trace_json(self.cwd)["rows"]
                   if r["criterion"] == "AC-2.1")
        self.assertEqual(row["code"], ["src/store.py"])
        self.assertEqual(row["tests"], ["tests/test_list.py"])

    def test_qa_s_own_tests_are_reported_separately(self):
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "set-stage", "qa")
        h.cf(self.cwd, "qa-record", "--acs", "AC-1.1",
             "--files", "tests/qa/test_contract.py")
        self.assertEqual(trace_json(self.cwd)["qa_own_tests"],
                         ["tests/qa/test_contract.py"])

    # --- the gaps, which is the point ---------------------------------------

    def test_criterion_text_comes_from_its_definition_not_a_mention(self):
        """imp47-e2e: a mention above the definition briefed AC-7.3 as `).`."""
        self.stand_up(spec=SPEC.replace(
            "- AC-1.2: POST /items with a missing name returns 400.\n",
            "- AC-1.2: POST /items with a missing name returns 400.\n").replace(
            "# Spec: item store\n",
            "# Spec: item store\nA missing name is handled (see AC-1.2).\n", 1))
        row = next(r for r in trace_json(self.cwd)["rows"]
                   if r["criterion"] == "AC-1.2")
        self.assertEqual(row["criterion_text"],
                         "POST /items with a missing name returns 400.")

    def test_a_requirement_with_no_criterion_is_a_gap(self):
        self.stand_up(spec=SPEC.replace(
            "- AC-2.1: GET /items returns items newest first.\n", "")
            .replace("- AC-2.2: GET /items returns [] when the store is empty.\n",
                     ""))
        report = trace_json(self.cwd)
        self.assertFalse(report["ok"])
        self.assertIn("FR-2 has no acceptance criterion", report["gaps"])
        self.assertEqual(trace(self.cwd).returncode, 1)

    def test_a_requirement_no_task_covers_is_a_gap(self):
        self.stand_up(tasks=TASKS.split("## T2:")[0])
        report = trace_json(self.cwd)
        self.assertFalse(report["ok"])
        self.assertIn("FR-2 is covered by no task", report["gaps"])

    def test_a_doubly_covered_requirement_is_a_gap(self):
        self.stand_up(tasks=TASKS.replace("- **Covers:** FR-2",
                                          "- **Covers:** FR-1"))
        self.assertIn("FR-1 is covered by more than one task (T1, T2)",
                      trace_json(self.cwd)["gaps"])

    def test_a_task_with_no_test_file_is_a_gap(self):
        self.stand_up(tasks=TASKS.replace(
            "- **Allowed files:** `src/store.py`, `tests/test_list.py`",
            "- **Allowed files:** `src/store.py`"))
        report = trace_json(self.cwd)
        self.assertFalse(report["ok"])
        self.assertIn("AC-2.1 resolves to no test file", report["gaps"])

    def test_a_task_with_no_code_file_is_a_gap(self):
        self.stand_up(tasks=TASKS.replace(
            "- **Allowed files:** `src/store.py`, `tests/test_list.py`",
            "- **Allowed files:** `tests/test_list.py`"))
        self.assertIn("AC-2.1 resolves to no code file",
                      trace_json(self.cwd)["gaps"])

    def test_a_file_that_was_never_written_is_not_counted_as_evidence(self):
        """The plan named it; nobody created it. Filing it under Code would
        claim the requirement is implemented by a file that does not exist."""
        os.remove(os.path.join(self.cwd, "src", "store.py"))
        self.reindex()
        report = trace_json(self.cwd)
        row = next(r for r in report["rows"] if r["criterion"] == "AC-2.1")
        self.assertEqual(row["code"], [])
        self.assertFalse(row["resolves"])
        self.assertIn("AC-2.1 resolves to no code file", report["gaps"])

    def test_an_unresolved_row_is_rendered_as_a_dash_not_invented(self):
        self.stand_up(tasks=TASKS.split("## T2:")[0])
        markdown = trace(self.cwd).stdout
        self.assertIn("| FR-2 |", markdown)
        self.assertIn("**Unresolved:**", markdown)

    # --- the refusal --------------------------------------------------------

    def test_it_refuses_to_trace_an_unapproved_spec(self):
        """A table drawn from bytes nobody approved is worse than no table."""
        h.write_doc(self.cwd, "docs/02-spec.md",
                    SPEC.replace("returns 201", "returns 200"))
        self.reindex()
        result = trace(self.cwd)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not the approved one", result.stderr)
        self.assertIn("no human signed off", result.stderr)

    def test_it_refuses_before_the_planner_has_run(self):
        os.remove(os.path.join(self.cwd, "docs", "03-tasks.md"))
        for name in ("tasks.json",):
            path = os.path.join(self.cwd, ".crunchflow", "context", name)
            if os.path.exists(path):
                os.remove(path)
        self.assertEqual(trace(self.cwd).returncode, 2)

    # --- reproducibility and writing ----------------------------------------

    def test_the_table_is_byte_reproducible(self):
        first = trace(self.cwd).stdout
        self.reindex()
        self.assertEqual(first, trace(self.cwd).stdout)

    def test_write_appends_the_section_to_the_qa_report(self):
        self.assertEqual(trace(self.cwd, "--write").returncode, 0)
        with open(os.path.join(self.cwd, "docs", "04-qa-report.md"),
                  encoding="utf-8") as f:
            text = f.read()
        self.assertIn("## Traceability", text)
        self.assertIn("| FR-1 | AC-1.1 | T1 |", text)
        self.assertIn("VERDICT: PASS", text, "QA's own report must survive")

    def test_writing_twice_replaces_rather_than_duplicates(self):
        trace(self.cwd, "--write")
        trace(self.cwd, "--write")
        with open(os.path.join(self.cwd, "docs", "04-qa-report.md"),
                  encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count("## Traceability"), 1)

    def test_the_table_says_what_it_does_not_claim(self):
        """It resolves IDs. Whether a test exercises its criterion is a
        different question, and the artifact should not imply it answered it."""
        self.assertIn("does not answer", trace(self.cwd).stdout)

    def test_it_never_touches_the_spec_or_the_state(self):
        before = h.read_state(self.cwd)
        with open(os.path.join(self.cwd, "docs", "02-spec.md"), "rb") as f:
            spec = f.read()
        trace(self.cwd, "--write")
        self.assertEqual(before, h.read_state(self.cwd))
        with open(os.path.join(self.cwd, "docs", "02-spec.md"), "rb") as f:
            self.assertEqual(spec, f.read())


class FileAffinityTest(unittest.TestCase):
    """R9: the plan's overlap is measured, and reported, but never enforced."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "thing")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)

    def affinity(self, tasks):
        h.write_doc(self.cwd, "docs/03-tasks.md", tasks)
        h.write_doc(self.cwd, "docs/02-spec.md", SPEC)
        subprocess.run([sys.executable, INDEX, "build", "--only", "tasks"],
                       cwd=self.cwd, capture_output=True)
        with open(os.path.join(self.cwd, ".crunchflow", "context", "tasks.json"),
                  encoding="utf-8") as f:
            return json.load(f)["affinity"]

    def test_disjoint_tasks_have_no_overlap(self):
        affinity = self.affinity(TASKS)
        self.assertEqual(affinity["identical_scopes"], [])
        self.assertEqual(affinity["overlapping_pairs"], [])
        self.assertEqual(affinity["overlap_ratio"], 0.0)

    def test_identical_scopes_are_named(self):
        """Two tasks with the same allowed-file set are usually one task
        written twice — the worked example's T1 and T2 exactly."""
        same = TASKS.replace(
            "- **Allowed files:** `src/store.py`, `tests/test_list.py`",
            "- **Allowed files:** `src/app.py`, `tests/test_app.py`")
        affinity = self.affinity(same)
        self.assertEqual(affinity["identical_scopes"], [["T1", "T2"]])
        self.assertEqual(affinity["overlap_ratio"], 1.0)

    def test_partial_overlap_is_reported_without_being_called_identical(self):
        shared = TASKS.replace(
            "- **Allowed files:** `src/store.py`, `tests/test_list.py`",
            "- **Allowed files:** `src/app.py`, `tests/test_list.py`")
        affinity = self.affinity(shared)
        self.assertEqual(affinity["identical_scopes"], [])
        self.assertEqual(affinity["overlapping_pairs"],
                         [{"tasks": ["T1", "T2"], "files": ["src/app.py"]}])

    def test_overlap_is_measured_never_enforced(self):
        """A plan with total overlap must still build. Affinity is evidence for
        the next plan, not a gate on this one."""
        same = TASKS.replace(
            "- **Allowed files:** `src/store.py`, `tests/test_list.py`",
            "- **Allowed files:** `src/app.py`, `tests/test_app.py`")
        h.write_doc(self.cwd, "docs/03-tasks.md", same)
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", same)
        self.assertEqual(
            h.cf(self.cwd, "set-stage", "developer", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
