"""The derived context index — cf_index.py.

The index sits between the bytes a human approved and what an agent will later
build against, which makes it a trust boundary rather than a convenience. So
these tests spend most of their effort on the properties that make it safe to
trust: it is byte-reproducible, every index is sha-bound to the documents it
came from, staleness is detected on READ and not merely at build time, and an
index built from a spec that is not the approved one reports itself untrusted
rather than serving a slice of it.

The shapes are checked too, but a wrong shape is a bug you find in a minute; a
silently stale index is a bug you find in production, in the form of code built
against a requirement nobody approved.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

INDEX = os.path.join(h.ROOT, "scripts", "cf_index.py")
CONTEXT = os.path.join(".crunchflow", "context")

BRIEF = """# Brief: expense tracker

## Functional requirements
1. **FR-1:** POST /expenses stores an expense and returns 201.
2. **FR-2:** GET /expenses lists expenses, newest first.

## Non-goals
- No authentication.
"""

SPEC = """# Spec: expense tracker
SPEC SCORE: 9/10

## Acceptance criteria
- AC-1.1: POST /expenses with a valid body returns 201 and an id.
- AC-1.2: POST /expenses with a missing amount returns 400.
- AC-2.1: GET /expenses returns expenses newest first.
- AC-2.2: GET /expenses returns [] when the store is empty.

## Non-goals
- No authentication.

## How to run
- Boot: `python src/app.py`
- Tests: `python -m unittest discover -s tests`
"""

TASKS = """# Tasks: expense tracker

## T1: Record an expense
- **Covers:** FR-1
- **Description:** POST /expenses validates the body and stores the row,
  returning 201 with the generated id.
- **Test criteria:** AC-1.1, AC-1.2
- **Allowed files:** `src/app.py`, `src/store.py`, `tests/test_app.py`

## T2: List expenses
- **Covers:** FR-2
- **Description:** GET /expenses returns rows newest first.
- **Test criteria:** AC-2.1, AC-2.2
- **Allowed files:** `src/app.py`, `tests/test_list.py`
"""

QA_REPORT = """# QA Report
VERDICT: FAIL

## Own tests written
tests/qa/test_contract.py covers AC-1.1, AC-1.2.

## Test run
2 failed.

## Failures for the developer
- `src/app.py` returns 500 instead of 400 for a missing amount, violating AC-1.2.
- `src/store.py` does not order rows by date, violating AC-2.1.
"""

APP_PY = '''"""The app."""
import json
import sqlite3


class Store:
    """Rows on disk."""

    def add(self, name, amount=0, *rest, **options):
        return None

    def list_all(self):
        return []


def create_app(config=None):
    """Build the app."""
    return Store()


async def shutdown():
    return None
'''


def index_cmd(cwd, *args):
    return subprocess.run([sys.executable, INDEX] + list(args),
                          cwd=cwd, capture_output=True, text=True)


def digests(cwd):
    out = {}
    for name in sorted(os.listdir(os.path.join(cwd, CONTEXT))):
        with open(os.path.join(cwd, CONTEXT, name), "rb") as f:
            out[name] = hashlib.sha256(f.read()).hexdigest()
    return out


class ContextIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "expense tracker")

    # --- fixtures -----------------------------------------------------------

    def write_docs(self, brief=BRIEF, spec=SPEC, tasks=None, qa=None):
        h.write_doc(self.cwd, "docs/01-brief.md", brief)
        h.write_doc(self.cwd, "docs/02-spec.md", spec)
        if tasks:
            h.write_doc(self.cwd, "docs/03-tasks.md", tasks)
        if qa:
            h.write_doc(self.cwd, "docs/04-qa-report.md", qa)

    def write_code(self):
        h.write_doc(self.cwd, "src/app.py", APP_PY)
        h.write_doc(self.cwd, "tests/test_app.py", "def test_x():\n    pass\n")

    def approve(self):
        """Drive the real state machine to an approved spec."""
        h.cf(self.cwd, "set-stage", "analyst")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")

    def load(self, name):
        with open(os.path.join(self.cwd, CONTEXT, name), encoding="utf-8") as f:
            return json.load(f)

    def statuses(self):
        report = json.loads(index_cmd(self.cwd, "verify", "--json").stdout)
        return dict((k, v["status"]) for k, v in report["indices"].items())

    # --- determinism and reproducibility ------------------------------------

    def test_a_rebuild_is_byte_identical(self):
        """No timestamps anywhere: 'has this changed?' must be answerable by
        comparison, which a generated_at field would make impossible."""
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        self.write_code()
        index_cmd(self.cwd, "build")
        first = digests(self.cwd)
        index_cmd(self.cwd, "build")
        self.assertEqual(first, digests(self.cwd))

    def test_output_is_sorted_and_newline_terminated(self):
        self.write_docs()
        index_cmd(self.cwd, "build")
        with open(os.path.join(self.cwd, CONTEXT, "requirements.json"),
                  "rb") as f:
            raw = f.read()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertNotIn(b"\r\n", raw, "CRLF would differ across platforms")
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(list(data), sorted(data))

    def test_all_four_indices_are_created(self):
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        self.write_code()
        index_cmd(self.cwd, "build")
        self.assertEqual(sorted(os.listdir(os.path.join(self.cwd, CONTEXT))),
                         ["qa-findings.json", "requirements.json",
                          "symbols.json", "tasks.json"])

    def test_an_index_is_skipped_while_its_source_is_unwritten(self):
        """Before the Planner runs there is no task list, and that is not an
        error - it is the pipeline being at an earlier stage."""
        self.write_docs()
        index_cmd(self.cwd, "build")
        self.assertFalse(os.path.exists(
            os.path.join(self.cwd, CONTEXT, "tasks.json")))
        self.assertEqual(self.statuses()["tasks"], "n/a")

    # --- requirements index --------------------------------------------------

    def test_requirements_index_maps_frs_to_their_text_and_criteria(self):
        self.write_docs()
        index_cmd(self.cwd, "build")
        data = self.load("requirements.json")
        fr1 = data["requirements"][0]
        self.assertEqual(fr1["id"], "FR-1")
        self.assertIn("POST /expenses stores an expense", fr1["text"])
        self.assertEqual(fr1["acceptance_criteria"], ["AC-1.1", "AC-1.2"])
        self.assertEqual(fr1["edge_case_criteria"], ["AC-1.2"])

    def test_requirements_index_carries_ac_text_and_relationships(self):
        self.write_docs()
        index_cmd(self.cwd, "build")
        data = self.load("requirements.json")
        ac = next(c for c in data["acceptance_criteria"] if c["id"] == "AC-1.2")
        self.assertIn("missing amount returns 400", ac["text"])
        self.assertEqual(ac["requirement"], "FR-1")
        self.assertTrue(ac["edge_case"])
        self.assertEqual(data["relationships"]["ac_to_fr"]["AC-2.1"], "FR-2")
        self.assertEqual(data["relationships"]["fr_to_ac"]["FR-2"],
                         ["AC-2.1", "AC-2.2"])
        self.assertEqual(data["relationships"]["uncovered_requirements"], [])
        self.assertEqual(data["relationships"]["orphan_criteria"], [])

    def test_requirements_index_records_its_source_shas(self):
        self.write_docs()
        index_cmd(self.cwd, "build")
        data = self.load("requirements.json")
        spec = os.path.join(self.cwd, "docs", "02-spec.md")
        with open(spec, "rb") as f:
            expected = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(data["source_sha256"], expected)
        self.assertEqual(data["sources"]["spec"]["sha256"], expected)
        self.assertIn("brief", data["sources"])

    def test_gaps_in_the_spine_are_recorded_not_hidden(self):
        self.write_docs(spec=SPEC.replace(
            "- AC-2.1: GET /expenses returns expenses newest first.\n", "")
            .replace("- AC-2.2: GET /expenses returns [] when the store is "
                     "empty.\n", "") + "- AC-9.1: something undeclared.\n")
        index_cmd(self.cwd, "build")
        rel = self.load("requirements.json")["relationships"]
        self.assertEqual(rel["uncovered_requirements"], ["FR-2"])
        self.assertEqual(rel["orphan_criteria"], ["AC-9.1"])

    # --- approved-spec inheritance -------------------------------------------

    def test_the_index_inherits_the_approved_sha(self):
        self.write_docs()
        self.approve()
        index_cmd(self.cwd, "build")
        approval = self.load("requirements.json")["approval"]
        self.assertTrue(approval["spec_approved"])
        self.assertEqual(approval["approved_sha256"],
                         h.read_state(self.cwd)["spec_sha256"])
        self.assertTrue(approval["matches_approved"])
        self.assertEqual(self.statuses()["requirements"], "ok")

    def test_an_index_built_before_approval_is_stale_after_it(self):
        """The bytes did not change, but the binding did - and nothing should
        build against an index that predates the human's decision."""
        self.write_docs()
        index_cmd(self.cwd, "build")
        self.assertEqual(self.statuses()["requirements"], "ok")
        self.approve()
        self.assertEqual(self.statuses()["requirements"], "stale")

    def test_an_index_built_from_an_unapproved_spec_is_untrusted(self):
        """The gate denies code writes on exactly this mismatch. The index must
        not be the way round it."""
        self.write_docs()
        self.approve()
        index_cmd(self.cwd, "build")
        h.write_doc(self.cwd, "docs/02-spec.md",
                    SPEC.replace("returns 201", "returns 200"))
        index_cmd(self.cwd, "build")          # rebuilt from the TAMPERED spec
        self.assertEqual(self.statuses()["requirements"], "untrusted")

    def test_an_untrusted_index_is_never_handed_back(self):
        self.write_docs()
        self.approve()
        index_cmd(self.cwd, "build")
        h.write_doc(self.cwd, "docs/02-spec.md",
                    SPEC.replace("returns 201", "returns 200"))
        index_cmd(self.cwd, "build")
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_index
        data, status = cf_index.load_verified("requirements", self.cwd)
        self.assertIsNone(data)
        self.assertEqual(status, "untrusted")

    # --- tasks index ---------------------------------------------------------

    def test_tasks_index_carries_criteria_files_and_state(self):
        self.write_docs(tasks=TASKS)
        self.approve()
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "Record",
             "--files", "src/app.py,src/store.py,tests/test_app.py")
        index_cmd(self.cwd, "build")
        t1 = self.load("tasks.json")["tasks"][0]
        self.assertEqual(t1["id"], "T1")
        self.assertEqual(t1["covers"], ["FR-1"])
        self.assertEqual(t1["acceptance_criteria"], ["AC-1.1", "AC-1.2"])
        self.assertIn("src/store.py", t1["allowed_files"])
        self.assertEqual(t1["state"]["status"], "in_progress")
        self.assertTrue(t1["state"]["current"])

    def test_a_multi_line_description_is_captured_without_its_markup(self):
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build")
        description = self.load("tasks.json")["tasks"][0]["description"]
        self.assertTrue(description.startswith("POST /expenses validates"),
                        "got: %r" % description[:40])
        self.assertIn("generated id", description, "continuation line was lost")
        self.assertNotIn("**", description)

    def test_scope_grants_are_distinguished_from_the_plan(self):
        """A file the developer was granted mid-task is part of the real scope,
        but it is not what the Planner wrote - the index says which is which."""
        self.write_docs(tasks=TASKS)
        self.approve()
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "Record",
             "--files", "src/app.py")
        h.cf(self.cwd, "request-file", "src/extra.py", "--reason", "needed")
        index_cmd(self.cwd, "build")
        t1 = self.load("tasks.json")["tasks"][0]
        self.assertNotIn("src/extra.py", t1["allowed_files"])
        self.assertEqual(t1["state"]["granted_files"], ["src/extra.py"])
        self.assertEqual(t1["state"]["file_requests"], 1)

    def test_shared_files_are_named(self):
        """Every path two tasks both touch is a file both of them re-read."""
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build")
        rel = self.load("tasks.json")["relationships"]
        self.assertEqual(rel["shared_files"], ["src/app.py"])
        self.assertEqual(rel["fr_to_task"], {"FR-1": ["T1"], "FR-2": ["T2"]})
        self.assertEqual(rel["ac_to_task"]["AC-2.2"], ["T2"])

    # --- qa findings index ---------------------------------------------------

    def test_findings_resolve_to_file_ac_and_owning_task(self):
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        index_cmd(self.cwd, "build")
        data = self.load("qa-findings.json")
        self.assertEqual(data["verdict"], "FAIL")
        self.assertEqual(data["counts"]["findings"], 2)
        first = data["findings"][0]
        self.assertEqual(first["files"], ["src/app.py"])
        self.assertEqual(first["acceptance_criteria"], ["AC-1.2"])
        self.assertEqual(first["tasks"], ["T1"])

    def test_a_finding_is_attributed_by_ac_as_well_as_by_file(self):
        """src/store.py belongs to no task's allowed files here, so the only
        way to route that finding is the AC it violates."""
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        index_cmd(self.cwd, "build")
        second = self.load("qa-findings.json")["findings"][1]
        self.assertIn("AC-2.1", second["acceptance_criteria"])
        self.assertEqual(second["tasks"], ["T2"])

    def test_a_passing_report_yields_no_findings(self):
        self.write_docs(tasks=TASKS,
                        qa="# QA Report\nVERDICT: PASS\n\n## Test run\nall green\n")
        index_cmd(self.cwd, "build")
        data = self.load("qa-findings.json")
        self.assertEqual(data["verdict"], "PASS")
        self.assertEqual(data["findings"], [])

    def test_findings_are_indexed_by_task_ac_and_file(self):
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        index_cmd(self.cwd, "build")
        rel = self.load("qa-findings.json")["relationships"]
        self.assertEqual(rel["task_to_findings"]["T1"], ["F1"])
        self.assertEqual(rel["ac_to_findings"]["AC-1.2"], ["F1"])
        self.assertEqual(rel["file_to_findings"]["src/store.py"], ["F2"])

    # --- symbols index -------------------------------------------------------

    def test_symbols_index_records_sha_lines_and_signatures(self):
        self.write_docs()
        self.write_code()
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/app.py")
        self.assertEqual(entry["kind"], "code")
        self.assertEqual(entry["lines"], len(APP_PY.splitlines()))
        self.assertTrue(entry["metadata"]["parsed"])
        self.assertEqual(entry["metadata"]["imports"], ["json", "sqlite3"])
        names = [s["name"] for s in entry["signatures"]]
        self.assertEqual(names, ["Store", "Store.add", "Store.list_all",
                                 "create_app", "shutdown"])

    def test_signatures_show_optionality_without_evaluating_defaults(self):
        self.write_docs()
        self.write_code()
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/app.py")
        by_name = dict((s["name"], s) for s in entry["signatures"])
        self.assertEqual(by_name["Store.add"]["signature"],
                         "def add(self, name, amount=..., *rest, **options)")
        self.assertEqual(by_name["create_app"]["signature"],
                         "def create_app(config=...)")
        self.assertEqual(by_name["shutdown"]["signature"], "async def shutdown()")
        self.assertEqual(by_name["Store"]["kind"], "class")
        self.assertEqual(by_name["Store.add"]["kind"], "method")
        self.assertEqual(by_name["create_app"]["doc"], "Build the app.")

    def test_other_languages_are_matched_and_labelled_as_matched(self):
        """Python is parsed; everything else is regex-matched. The difference
        is recorded, because a reader told 'these are the functions' will not
        think to check, and one told the list was matched will."""
        self.write_docs()
        h.write_doc(self.cwd, "src/api.ts",
                    "export interface Item { id: string }\n"
                    "export async function createItem(body: Item) {\n"
                    "  return body;\n"
                    "}\n"
                    "export class Store { }\n")
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/api.ts")
        self.assertEqual(entry["metadata"]["parser"], "regex")
        self.assertIn("approximation", entry["metadata"]["caveat"])
        names = [s["name"] for s in entry["signatures"]]
        self.assertEqual(names, ["Item", "createItem", "Store"])
        self.assertEqual(entry["signatures"][1]["line"], 2)

    def test_python_is_still_parsed_not_matched(self):
        self.write_docs()
        self.write_code()
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/app.py")
        self.assertEqual(entry["metadata"]["parser"], "ast")
        self.assertNotIn("caveat", entry["metadata"])

    def test_a_regex_map_carries_exact_line_numbers_and_no_end_line(self):
        """A regex cannot know where a body ends, so it does not claim to."""
        self.write_docs()
        h.write_doc(self.cwd, "src/serve.go",
                    "type Server struct { port int }\n"
                    "func NewServer(port int) *Server { return nil }\n")
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/serve.go")
        signature = entry["signatures"][1]
        self.assertEqual(signature["line"], 2)
        self.assertIsNone(signature["end_line"])

    def test_a_language_with_no_matcher_still_says_no_parser(self):
        self.write_docs()
        h.write_doc(self.cwd, "src/thing.sql", "SELECT 1;\n")
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/thing.sql")
        self.assertFalse(entry["metadata"]["parsed"])
        self.assertIn("no parser", entry["metadata"]["reason"])

    def test_a_file_whose_declarations_match_nothing_is_recorded_honestly(self):
        """The map degrades rather than invents. A file the matcher cannot read
        keeps its sha and line count and says it has no signatures — which is
        the true statement, and leaves the developer to read it."""
        self.write_docs()
        h.write_doc(self.cwd, "src/data.ts", "// just a comment\nconst x = 1;\n")
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/data.ts")
        self.assertFalse(entry["metadata"]["parsed"])
        self.assertEqual(entry["signatures"], [])
        self.assertIn("no declarations matched", entry["metadata"]["reason"])
        self.assertTrue(entry["sha256"])

    def test_a_python_file_that_does_not_parse_is_not_guessed_at(self):
        self.write_docs()
        h.write_doc(self.cwd, "src/broken.py", "def (((\n")
        index_cmd(self.cwd, "build")
        entry = next(f for f in self.load("symbols.json")["files"]
                     if f["path"] == "src/broken.py")
        self.assertFalse(entry["metadata"]["parsed"])
        self.assertIn("does not parse", entry["metadata"]["reason"])

    def test_qa_tests_are_classified_apart_from_the_developer_s(self):
        self.write_docs()
        h.write_doc(self.cwd, "tests/qa/test_contract.py", "def test_a():\n    pass\n")
        h.write_doc(self.cwd, "tests/test_app.py", "def test_b():\n    pass\n")
        index_cmd(self.cwd, "build")
        kinds = dict((f["path"], f["kind"]) for f in self.load("symbols.json")["files"])
        self.assertEqual(kinds["tests/qa/test_contract.py"], "qa_test")
        self.assertEqual(kinds["tests/test_app.py"], "test")

    def test_junk_directories_are_not_indexed(self):
        self.write_docs()
        self.write_code()
        h.write_doc(self.cwd, "src/__pycache__/app.py", "x = 1\n")
        h.write_doc(self.cwd, "src/logo.png", "not really a png\n")
        index_cmd(self.cwd, "build")
        paths = [f["path"] for f in self.load("symbols.json")["files"]]
        self.assertNotIn("src/__pycache__/app.py", paths)
        self.assertNotIn("src/logo.png", paths)

    # --- staleness -----------------------------------------------------------

    def test_editing_a_source_makes_its_index_stale(self):
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        index_cmd(self.cwd, "build")
        self.assertEqual(self.statuses()["tasks"], "ok")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS + "\n## T3: More\n")
        self.assertEqual(self.statuses()["tasks"], "stale")
        self.assertEqual(self.statuses()["requirements"], "ok",
                         "an unrelated index must not be dragged stale")

    def test_editing_the_brief_makes_requirements_stale(self):
        """A secondary source counts: the FR text comes from the brief."""
        self.write_docs()
        index_cmd(self.cwd, "build")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF + "\n3. **FR-3:** more.\n")
        self.assertEqual(self.statuses()["requirements"], "stale")

    def test_a_changed_source_file_makes_symbols_stale(self):
        self.write_docs()
        self.write_code()
        index_cmd(self.cwd, "build")
        self.assertEqual(self.statuses()["symbols"], "ok")
        h.write_doc(self.cwd, "src/app.py", APP_PY + "\ndef extra():\n    pass\n")
        self.assertEqual(self.statuses()["symbols"], "stale")

    def test_a_new_source_file_makes_symbols_stale(self):
        """A module the map has never heard of is exactly the case where a
        consumer would be handed a confidently incomplete picture."""
        self.write_docs()
        self.write_code()
        index_cmd(self.cwd, "build")
        h.write_doc(self.cwd, "src/brand_new.py", "def go():\n    pass\n")
        self.assertEqual(self.statuses()["symbols"], "stale")

    def test_a_deleted_source_makes_the_index_stale(self):
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build")
        os.remove(os.path.join(self.cwd, "docs", "03-tasks.md"))
        self.assertEqual(self.statuses()["tasks"], "stale")

    def test_an_unbuilt_index_with_a_live_source_is_missing(self):
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build", "--only", "requirements")
        self.assertEqual(self.statuses()["tasks"], "missing")

    def test_a_corrupt_index_is_invalid_not_trusted(self):
        self.write_docs()
        index_cmd(self.cwd, "build")
        with open(os.path.join(self.cwd, CONTEXT, "requirements.json"),
                  "w", encoding="utf-8") as f:
            f.write('{"kind": "something-else", "schema": 99}\n')
        self.assertEqual(self.statuses()["requirements"], "invalid")

    def test_load_verified_refuses_a_stale_index(self):
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build")
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_index
        data, status = cf_index.load_verified("tasks", self.cwd)
        self.assertEqual(status, "ok")
        self.assertEqual(data["counts"]["tasks"], 2)
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS + "\n## T3: More\n")
        data, status = cf_index.load_verified("tasks", self.cwd)
        self.assertIsNone(data)
        self.assertEqual(status, "stale")

    # --- cli -----------------------------------------------------------------

    def test_verify_exits_non_zero_when_something_is_stale(self):
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build")
        self.assertEqual(index_cmd(self.cwd, "verify").returncode, 0)
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS + "\n## T3: More\n")
        result = index_cmd(self.cwd, "verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("STALE", result.stdout)

    def test_build_only_touches_the_index_asked_for(self):
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build", "--only", "requirements")
        self.assertEqual(os.listdir(os.path.join(self.cwd, CONTEXT)),
                         ["requirements.json"])

    def test_the_index_never_writes_outside_its_own_directory(self):
        """It is derived. The documents and the audit trail are not its to edit."""
        self.write_docs(tasks=TASKS, qa=QA_REPORT)
        self.write_code()
        def snapshot():
            docs = os.path.join(self.cwd, "docs")
            out = {}
            for name in sorted(os.listdir(docs)):
                with open(os.path.join(docs, name), "rb") as f:
                    out[name] = f.read()
            return out

        before_state, before_docs = h.read_state(self.cwd), snapshot()
        index_cmd(self.cwd, "build")
        self.assertEqual(before_state, h.read_state(self.cwd))
        self.assertEqual(before_docs, snapshot())

    def test_the_gate_still_denies_hand_editing_the_index(self):
        """The index is only worth trusting because a deterministic builder is
        the only thing that can produce it. An agent that could edit
        requirements.json could grant itself a requirement nobody approved."""
        self.write_docs()
        index_cmd(self.cwd, "build")
        for target in (".crunchflow/context/requirements.json",
                       ".crunchflow/context/symbols.json"):
            self.assertEqual(h.decision(h.gate(self.cwd, target)), "deny", target)
            self.assertEqual(
                h.decision(h.bash_gate(self.cwd, 'echo "{}" > %s' % target)),
                "deny", target)

    def test_reset_archives_the_index_with_the_run_it_describes(self):
        """A stale index surviving into the next run would describe the last
        one's spec. Verification would catch it; not leaving it is better."""
        self.write_docs(tasks=TASKS)
        index_cmd(self.cwd, "build")
        h.cf(self.cwd, "reset", "--force")
        self.assertFalse(os.path.isdir(os.path.join(self.cwd, CONTEXT)))
        archive = os.path.join(self.cwd, ".crunchflow", "archive")
        kept = [n for n in os.listdir(archive) if n.endswith("-context")]
        self.assertEqual(len(kept), 1)
        self.assertIn("requirements.json", os.listdir(os.path.join(archive, kept[0])))


if __name__ == "__main__":
    unittest.main()
