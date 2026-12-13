"""Differential QA — reuse what was authored, re-run everything that grades.

The saving here is real but narrow, and the narrowness is the design. On a heal
loop the spec is byte-frozen: `approve` recorded its sha256 and the gate denies
any write that would change it, so the acceptance criteria QA would derive tests
from are provably the same ones it already derived tests from. Re-deriving them
is the same opinion at twice the price.

What must NOT be trimmed is the part that grades the developer. Every loop still
runs the full suite, a mutation spot-check and a smoke test, and QA still writes
its own tests from the spec rather than reading the developer's. These tests
exist mostly to pin that line in place — most of them assert that something is
still happening, not that something was skipped.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402
from test_briefing import BRIEF_DOC, SPEC, TASKS, brief, brief_json  # noqa: E402

INDEX = os.path.join(h.ROOT, "scripts", "cf_index.py")

# Both fixtures carry operators mutate.py can actually flip (==, or, <=, +, >=).
# A file of bare returns has nothing to sabotage, which makes it useless for
# proving the spot-check happened.
APP = """def create(body):
    if body is None or len(body) == 0:
        return 400
    return 201


def listing(limit=10):
    return [] if limit <= 0 else ["item"]
"""

STORE = """def save(row, count=1):
    return count + 1


def load(limit=5):
    return [] if limit >= 0 else None
"""


class DifferentialQaTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "item store")
        self.stand_up()

    def stand_up(self):
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF_DOC)
        h.cf(self.cwd, "set-stage", "analyst")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_doc(self.cwd, "docs/02-spec.md", SPEC)
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS)
        h.write_doc(self.cwd, "src/app.py", APP)
        h.write_doc(self.cwd, "src/store.py", STORE)
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "set-stage", "qa")
        self.reindex()

    def reindex(self):
        subprocess.run([sys.executable, INDEX, "build"], cwd=self.cwd,
                       capture_output=True)

    def qa_brief(self):
        return brief_json(self.cwd, "qa")

    def record(self, acs, files="tests/qa/test_contract.py"):
        h.cf(self.cwd, "qa-record", "--acs", acs, "--files", files)

    # --- loop 1: nothing is trimmed -----------------------------------------

    def test_loop_one_authors_every_criterion(self):
        data = self.qa_brief()
        self.assertEqual(data["loop"], 1)
        self.assertEqual(data["mode"], "full")
        self.assertEqual(data["author_for"],
                         ["AC-1.1", "AC-1.2", "AC-2.1", "AC-2.2"])
        self.assertEqual(data["already_covered"], [])

    def test_loop_one_mutates_the_whole_code_base(self):
        text = brief(self.cwd, "qa").stdout
        self.assertIn("sabotage` - full scope", text)
        self.assertNotIn("sabotage --files", text)

    # --- recording what QA covered ------------------------------------------

    def recorded(self):
        return h.read_state(self.cwd)["qa"]["authored"]["acceptance_criteria"]

    def test_any_separator_records_the_same_criteria(self):
        for acs in ("AC-1.1,AC-2.1", "AC-1.1 AC-2.1", "AC-1.1, AC-2.1", "AC-1.1;AC-2.1"):
            with self.subTest(acs):
                self.record(acs)
                self.assertEqual(self.recorded(), ["AC-1.1", "AC-2.1"])

    def test_a_token_the_spec_does_not_declare_is_refused_whole(self):
        r = h.cf(self.cwd, "qa-record", "--acs", "AC-1.1 covered AC-9.9",
                 "--files", "tests/qa/test_contract.py", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("covered", r.stderr + r.stdout)
        self.assertIn("AC-9.9", r.stderr + r.stdout)
        self.assertNotIn("authored", h.read_state(self.cwd).get("qa") or {})

    # --- loop 2: only authoring is differential ------------------------------

    def test_loop_two_reuses_what_was_authored(self):
        self.record("AC-1.1,AC-1.2,AC-2.1")
        h.cf(self.cwd, "qa-loop")
        data = self.qa_brief()
        self.assertEqual(data["loop"], 2)
        self.assertEqual(data["mode"], "differential")
        self.assertEqual(data["already_covered"], ["AC-1.1", "AC-1.2", "AC-2.1"])
        self.assertEqual(data["author_for"], ["AC-2.2"])
        self.assertEqual(data["existing_test_files"],
                         ["tests/qa/test_contract.py"])

    def test_loop_two_still_runs_the_whole_suite(self):
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        text = brief(self.cwd, "qa").stdout
        self.assertIn("## 2. Run everything", text)
        self.assertIn("the developer's tests and yours", text)

    def test_loop_two_still_mutation_checks_and_smoke_tests(self):
        """The parts that grade the developer are not what gets trimmed."""
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        text = brief(self.cwd, "qa").stdout
        self.assertIn("Mutation spot-check", text)
        self.assertIn("sabotage", text)
        self.assertIn("MUST fail", text)
        self.assertIn("Smoke test", text)
        self.assertIn("record the response verbatim", text)

    def test_loop_two_mutates_only_what_changed(self):
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        h.write_doc(self.cwd, "src/app.py", APP + "\n\ndef extra():\n    return 1\n")
        self.reindex()
        data = self.qa_brief()
        self.assertEqual(data["changed_files"], ["src/app.py"])
        self.assertNotIn("src/store.py", brief(self.cwd, "qa").stdout)

    def test_a_heal_that_changed_only_tests_mutates_the_whole_code_base(self):
        """todo-app run: a heal that only added tests briefed `sabotage --files
        tests/test_app.py`. Mutation tests the suite against the code; a test
        file has nothing to mutate, so the scope must be the code."""
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        h.write_doc(self.cwd, "tests/test_app.py", "def test_x():\n    assert 1 == 1\n")
        self.reindex()
        self.assertEqual(self.qa_brief()["changed_files"], [])
        text = brief(self.cwd, "qa").stdout
        self.assertIn("full scope", text)
        self.assertNotIn("tests/test_app.py", text)

    def test_an_untouched_code_base_narrows_the_mutation_to_nothing(self):
        """Then it widens back to full scope rather than skipping the check."""
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        data = self.qa_brief()
        self.assertEqual(data["changed_files"], [])
        self.assertIn("full scope", brief(self.cwd, "qa").stdout)

    def test_full_coverage_on_a_heal_loop_authors_nothing_new(self):
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        data = self.qa_brief()
        self.assertEqual(data["author_for"], [])
        self.assertIn("Author nothing new", brief(self.cwd, "qa").stdout)

    # --- the conditions that force a full re-author --------------------------

    def test_a_record_written_against_different_spec_bytes_is_not_trusted(self):
        """The whole argument for reuse is that the bytes are identical.

        The gate makes this unreachable in a real run - the spec is frozen at
        approval - so the record is edited directly here to reach the branch.
        That is the point: 'unreachable' is not a reason to trust a record that
        says it came from a different spec.
        """
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        path = os.path.join(self.cwd, ".crunchflow", "state.json")
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        state["qa"]["authored"]["spec_sha256"] = "0" * 64
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        data = self.qa_brief()
        self.assertEqual(data["mode"], "full")
        self.assertIn("spec changed", data["reason"])
        self.assertEqual(data["already_covered"], [])
        self.assertEqual(data["author_for"],
                         ["AC-1.1", "AC-1.2", "AC-2.1", "AC-2.2"])

    def test_a_heal_loop_with_no_authoring_record_authors_in_full(self):
        """QA may have died before recording. Reuse must never be assumed."""
        h.cf(self.cwd, "qa-loop")
        data = self.qa_brief()
        self.assertEqual(data["mode"], "full")
        self.assertIn("no authoring record", data["reason"])

    # --- the record itself ---------------------------------------------------

    def test_the_record_accumulates_across_loops(self):
        """Loop 2 adds what it found missing; it does not shrink the record."""
        self.record("AC-1.1,AC-1.2")
        h.cf(self.cwd, "qa-loop")
        self.record("AC-2.1", files="tests/qa/test_listing.py")
        authored = h.read_state(self.cwd)["qa"]["authored"]
        self.assertEqual(authored["acceptance_criteria"],
                         ["AC-1.1", "AC-1.2", "AC-2.1"])
        self.assertEqual(authored["test_files"],
                         ["tests/qa/test_contract.py", "tests/qa/test_listing.py"])

    def test_the_record_is_bound_to_the_approved_spec(self):
        self.record("AC-1.1")
        authored = h.read_state(self.cwd)["qa"]["authored"]
        self.assertEqual(authored["spec_sha256"],
                         h.read_state(self.cwd)["spec_sha256"])

    def test_the_record_snapshots_code_shas_for_the_next_loop(self):
        self.record("AC-1.1")
        shas = h.read_state(self.cwd)["qa"]["code_shas"]
        self.assertIn("src/app.py", shas)
        self.assertIn("src/store.py", shas)

    def test_recording_is_audited(self):
        self.record("AC-1.1,AC-1.2")
        entry = [e for e in h.audit_entries(self.cwd)
                 if e["event"] == "QA_AUTHORED"][-1]
        self.assertIn("2 AC(s)", entry["detail"])

    # --- governance ----------------------------------------------------------

    def test_qa_still_writes_only_its_own_tests(self):
        """Independence is not what differential QA trims. The hook is
        unchanged, and QA remains unable to touch code or the developer's
        tests on any loop."""
        self.record("AC-1.1,AC-1.2,AC-2.1,AC-2.2")
        h.cf(self.cwd, "qa-loop")
        self.assertEqual(h.decision(h.gate(self.cwd, "src/app.py")), "deny")
        self.assertEqual(h.decision(h.gate(self.cwd, "tests/test_app.py")), "deny")
        self.assertEqual(h.decision(h.gate(self.cwd, "tests/qa/test_mine.py")),
                         "allow")

    def test_the_briefing_names_the_qa_test_root_from_config(self):
        self.assertEqual(self.qa_brief()["qa_test_root"], "tests/qa")

    def test_the_qa_briefing_carries_resolved_commands_and_launcher(self):
        data = self.qa_brief()
        self.assertEqual(data["commands"]["test"],
                         "python -m unittest discover -s tests")
        self.assertTrue(os.path.exists(data["launcher"].strip('"')))

    def test_the_briefing_tells_qa_to_record_what_it_authored(self):
        self.assertIn("qa-record", brief(self.cwd, "qa").stdout)


class ScopedMutationTest(unittest.TestCase):
    """mutate.py --files: prefer the changed files, never skip the check."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "thing")
        h.write_doc(self.cwd, "src/app.py", APP)
        h.write_doc(self.cwd, "src/store.py", STORE)

    def record(self):
        with open(os.path.join(self.cwd, ".crunchflow", "mutation.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def test_the_named_file_is_the_one_mutated(self):
        for _ in range(6):      # the file choice is randomised; pin it anyway
            h.mutate(self.cwd, "sabotage", "--files", "src/store.py")
            record = self.record()
            self.assertEqual(record["file"], "src/store.py")
            self.assertEqual(record["scope"], "changed files")
            h.mutate(self.cwd, "restore")

    def test_an_unmutable_named_file_widens_rather_than_skipping(self):
        """A loop that quietly performed no spot-check would stop being QA."""
        h.write_doc(self.cwd, "src/blank.py", "# nothing to flip here\n")
        h.mutate(self.cwd, "sabotage", "--files", "src/blank.py")
        record = self.record()
        self.assertNotEqual(record["file"], "src/blank.py")
        self.assertIn("no mutable line in the named files", record["scope"])
        h.mutate(self.cwd, "restore")

    def test_an_unknown_named_file_is_ignored_not_fatal(self):
        r = h.mutate(self.cwd, "sabotage", "--files", "src/does_not_exist.py")
        scope = self.record()["scope"]
        self.assertTrue(scope.startswith("all code"), scope)
        self.assertIn("src/does_not_exist.py", scope, "named, not silently dropped")
        self.assertIn("src/does_not_exist.py", r.stdout)
        h.mutate(self.cwd, "restore")

    def test_the_default_scope_is_unchanged(self):
        h.mutate(self.cwd, "sabotage")
        self.assertEqual(self.record()["scope"], "all code")
        h.mutate(self.cwd, "restore")

    def app_source(self):
        with open(os.path.join(self.cwd, "src", "app.py"), encoding="utf-8") as f:
            return f.read()

    def test_restore_still_puts_every_byte_back(self):
        before = self.app_source()
        h.mutate(self.cwd, "sabotage", "--files", "src/app.py")
        self.assertNotEqual(before, self.app_source())
        h.mutate(self.cwd, "restore")
        self.assertEqual(before, self.app_source())


if __name__ == "__main__":
    unittest.main()
