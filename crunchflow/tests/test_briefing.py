"""Pre-flight briefings — cf_brief.py (R2) and the file-size rule (R3).

A briefing is a faster route to information the Developer and QA could have
found themselves. That makes it a trust boundary twice over: it must carry
everything they no longer go looking for, and it must not become a way of
handing an agent something the approval gate would have refused.

So these tests check both halves. The content half — ACs verbatim, scope,
launcher, commands, task-scoped findings — is what makes the discovery turns
removable. The refusal half — untrusted spec, drifted task list — is what stops
the optimisation from quietly becoming a hole in the governance.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

BRIEF = os.path.join(h.ROOT, "scripts", "cf_brief.py")
INDEX = os.path.join(h.ROOT, "scripts", "cf_index.py")

BRIEF_DOC = """# Brief

## Functional requirements
1. **FR-1:** POST /items stores an item and returns 201.
2. **FR-2:** GET /items lists items newest first.

## Non-goals
- No auth.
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
- **Description:** POST /items validates the body and stores the row.
- **Test criteria:** AC-1.1, AC-1.2
- **Allowed files:** `src/app.py`, `tests/test_app.py`

## T2: List items
- **Covers:** FR-2
- **Description:** GET /items returns rows newest first.
- **Test criteria:** AC-2.1, AC-2.2
- **Allowed files:** `src/app.py`, `tests/test_list.py`
"""

QA_FAIL = """# QA Report
VERDICT: FAIL

## Failures for the developer
- `src/app.py` returns 500 not 400 for a missing name, violating AC-1.2.
- Ordering is wrong, violating AC-2.1.
"""

SMALL_APP = "def create(body):\n    return 201\n"


def big_module(functions=40):
    body = ['"""A large module."""', ""]
    for i in range(functions):
        body += ["def handler_%d(request, retries=3):" % i,
                 '    """Handle %d."""' % i,
                 "    return %d" % i, ""]
    return "\n".join(body) + "\n"


def brief(cwd, *args):
    return subprocess.run([sys.executable, BRIEF] + list(args),
                          cwd=cwd, capture_output=True, text=True)


def brief_json(cwd, *args):
    result = brief(cwd, *(list(args) + ["--json"]))
    if result.returncode != 0:
        raise AssertionError("cf_brief %s failed:\n%s" % (args, result.stderr))
    return json.loads(result.stdout)


class BriefingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "item store")

    def stand_up(self, app=SMALL_APP, tasks=TASKS, spec=SPEC):
        """Drive the real state machine to a developer stage on T1."""
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF_DOC)
        h.cf(self.cwd, "set-stage", "analyst")
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_doc(self.cwd, "docs/02-spec.md", spec)
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", tasks)
        if app is not None:
            h.write_doc(self.cwd, "src/app.py", app)
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "Record an item",
             "--files", "src/app.py,tests/test_app.py")

    # --- R2: everything the developer no longer has to discover -------------

    def test_the_briefing_quotes_the_acceptance_criteria_verbatim(self):
        """The whole point: four criteria, not a 150-line spec."""
        self.stand_up()
        data = brief_json(self.cwd, "developer", "--task", "T1")
        ids = [c["id"] for c in data["acceptance_criteria"]]
        self.assertEqual(ids, ["AC-1.1", "AC-1.2"])
        self.assertIn("missing name returns 400",
                      data["acceptance_criteria"][1]["text"])
        self.assertTrue(data["acceptance_criteria"][1]["edge_case"])
        self.assertNotIn("AC-2.1", json.dumps(data["acceptance_criteria"]))

    def test_the_briefing_carries_the_task_itself(self):
        self.stand_up()
        task = brief_json(self.cwd, "developer", "--task", "T1")["task"]
        self.assertEqual(task["id"], "T1")
        self.assertEqual(task["title"], "Record an item")
        self.assertIn("validates the body", task["description"])
        self.assertEqual(task["covers"], ["FR-1"])

    def test_the_launcher_is_resolved_not_guessed(self):
        """Four prompts used to say 'try python, then python3, then py -3'.
        The interpreter that produced the briefing demonstrably runs."""
        self.stand_up()
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertTrue(data["launcher"])
        resolved = data["launcher"].strip('"')
        self.assertTrue(os.path.exists(resolved), resolved)

    def test_the_commands_come_from_the_approval_record(self):
        self.stand_up()
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertEqual(data["commands"]["test"],
                         h.read_state(self.cwd)["approved_commands"]["test"])
        self.assertEqual(data["commands"]["boot"], "python src/app.py")

    def test_the_scope_is_stated_including_granted_files(self):
        self.stand_up()
        h.cf(self.cwd, "request-file", "src/extra.py", "--reason", "needed")
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertIn("src/app.py", data["allowed_files"])
        self.assertIn("src/extra.py", data["allowed_files"])

    def test_the_rendered_briefing_tells_the_developer_not_to_go_looking(self):
        self.stand_up()
        text = brief(self.cwd, "developer", "--task", "T1").stdout
        self.assertIn("You do not need to open docs/02-spec.md", text)
        self.assertIn("AC-1.1", text)
        self.assertIn("already resolved", text)

    # --- R2: heal-loop findings, scoped to the task -------------------------

    def test_only_this_task_s_qa_findings_are_included(self):
        """A heal loop must not hand one developer the whole QA report."""
        self.stand_up()
        h.write_doc(self.cwd, "docs/04-qa-report.md", QA_FAIL)
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertTrue(data["heal_loop"])
        self.assertEqual(len(data["qa_findings"]), 1)
        self.assertIn("AC-1.2", data["qa_findings"][0]["acceptance_criteria"])
        self.assertNotIn("Ordering is wrong", json.dumps(data["qa_findings"]))

    def test_a_passing_qa_report_produces_no_heal_loop(self):
        self.stand_up()
        h.write_doc(self.cwd, "docs/04-qa-report.md",
                    "# QA Report\nVERDICT: PASS\n\n## Test run\ngreen\n")
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertFalse(data["heal_loop"])
        self.assertEqual(data["qa_findings"], [])

    # --- R3: small files => content, large files => symbols ------------------

    def test_a_small_file_is_handed_over_whole(self):
        self.stand_up()
        view = self.view_for("src/app.py")
        self.assertEqual(view["mode"], "content")
        self.assertIn("def create(body):", view["content"])

    def test_a_large_file_is_described_not_pasted(self):
        self.stand_up(app=big_module())
        view = self.view_for("src/app.py")
        self.assertEqual(view["mode"], "symbols")
        self.assertNotIn("content", view)
        self.assertEqual(len(view["signatures"]), 40)
        self.assertEqual(view["signatures"][0]["signature"],
                         "def handler_0(request, retries=...)")

    def test_a_described_file_carries_line_ranges_to_read(self):
        """Symbols replace a full read only if you can find your way back."""
        self.stand_up(app=big_module())
        signature = self.view_for("src/app.py")["signatures"][5]
        self.assertIsInstance(signature["line"], int)
        self.assertIsInstance(signature["end_line"], int)
        self.assertGreater(signature["end_line"], signature["line"])

    def test_the_threshold_is_the_one_shared_with_the_index(self):
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_common
        limit = cf_common.INLINE_MAX_LINES

        def sized(total):
            head = ["def go():", "    return 1", ""]
            return "\n".join(head + ["# pad"] * (total - len(head))) + "\n"

        self.stand_up(app=sized(limit))
        self.assertEqual(self.view_for("src/app.py")["mode"], "content")
        h.write_doc(self.cwd, "src/app.py", sized(limit + 1))
        self.assertEqual(self.view_for("src/app.py")["mode"], "symbols")

    def test_a_large_file_with_nothing_to_describe_says_so(self):
        """It parses, but a module of bare assignments has no signatures. There
        is nothing to hand over short of the file, so say that plainly."""
        self.stand_up(app="x = 1\n" * 400)
        view = self.view_for("src/app.py")
        self.assertEqual(view["mode"], "read_on_demand")
        self.assertIn("read the file directly", view["note"])

    def test_a_large_unparseable_file_falls_back_rather_than_guessing(self):
        """A regex guess at a TypeScript signature would be wrong in ways
        nothing downstream could detect. Inlining thousands of lines would cost
        more than the turn this exists to remove."""
        self.stand_up()
        h.write_doc(self.cwd, "src/big.ts", "export const x = 1;\n" * 400)
        h.cf(self.cwd, "request-file", "src/big.ts", "--reason", "needed")
        view = self.view_for("src/big.ts")
        self.assertEqual(view["mode"], "read_on_demand")
        self.assertEqual(view.get("signatures", []), [])
        self.assertTrue(view["sha256"])

    def test_a_small_unparseable_file_is_still_handed_over_whole(self):
        self.stand_up()
        h.write_doc(self.cwd, "src/tiny.ts", "export const x = 1;\n")
        h.cf(self.cwd, "request-file", "src/tiny.ts", "--reason", "needed")
        self.assertEqual(self.view_for("src/tiny.ts")["mode"], "content")

    def test_a_repeated_path_does_not_inject_the_file_twice(self):
        """A Planner listing src/app.py twice is harmless to the gate, which
        compares against a set — but a briefing would inline the whole file
        once per mention, which is the duplicate injection this all exists to
        remove."""
        self.stand_up(tasks=TASKS.replace(
            "- **Allowed files:** `src/app.py`, `tests/test_app.py`",
            "- **Allowed files:** `src/app.py`, `src/app.py`, `tests/test_app.py`"))
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertEqual(data["allowed_files"], ["src/app.py", "tests/test_app.py"])
        self.assertEqual([v["path"] for v in data["files"]],
                         ["src/app.py", "tests/test_app.py"])

    def test_a_file_that_does_not_parse_does_not_break_the_briefing(self):
        self.stand_up(app="def (((\n" + "x = 1\n" * 200)
        view = self.view_for("src/app.py")
        self.assertEqual(view["mode"], "read_on_demand")
        self.assertIn("parse", view["note"])

    def test_a_file_the_task_creates_is_marked_new(self):
        self.stand_up()
        view = self.view_for("tests/test_app.py")
        self.assertEqual(view["mode"], "new")

    def test_a_project_with_no_code_yet_can_still_be_briefed(self):
        """Greenfield: nothing exists under a governed root, so the symbols
        index is "n/a" - not stale, not missing. That used to refuse the
        briefing ("symbols.json is n/a"), so the first developer task of a
        project built from scratch could never be briefed and the run stalled
        at the build stage. There is nothing to index; every file is new."""
        self.stand_up(app=None)
        data = brief_json(self.cwd, "developer", "--task", "T1")
        self.assertEqual([c["id"] for c in data["acceptance_criteria"]],
                         ["AC-1.1", "AC-1.2"])
        self.assertEqual({v["path"]: v["mode"] for v in data["files"]},
                         {"src/app.py": "new", "tests/test_app.py": "new"})

    def test_only_the_symbols_index_may_be_absent(self):
        """The greenfield pass is narrow: an index the briefing cannot do
        without (the tasks it scopes) still refuses when it cannot be built."""
        self.stand_up(app=None)
        os.remove(os.path.join(self.cwd, "docs", "03-tasks.md"))
        result = brief(self.cwd, "developer", "--task", "T1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot brief", result.stderr)

    def view_for(self, path):
        data = brief_json(self.cwd, "developer", "--task", "T1")
        return next(v for v in data["files"] if v["path"] == path)

    # --- the refusals that keep this from being a hole ----------------------

    def test_a_briefing_is_refused_when_the_spec_is_not_the_approved_one(self):
        """The gate denies code writes on this mismatch. A briefing assembled
        from the new bytes would be the way round it."""
        self.stand_up()
        h.write_doc(self.cwd, "docs/02-spec.md",
                    SPEC.replace("returns 201", "returns 200"))
        result = brief(self.cwd, "developer", "--task", "T1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not the one a human approved", result.stderr)

    def test_a_briefing_is_refused_when_the_task_names_an_unknown_ac(self):
        """Tasks and spec drifted: building from it would implement a criterion
        nobody approved."""
        self.stand_up(tasks=TASKS.replace("AC-1.1, AC-1.2", "AC-1.1, AC-9.9"))
        result = brief(self.cwd, "developer", "--task", "T1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("AC-9.9", result.stderr)
        self.assertIn("never approved", result.stderr)

    def test_an_unknown_task_is_refused_with_the_ones_that_exist(self):
        self.stand_up()
        result = brief(self.cwd, "developer", "--task", "T9")
        self.assertEqual(result.returncode, 1)
        self.assertIn("T1", result.stderr)

    def test_a_stale_index_is_rebuilt_rather_than_refused(self):
        """Staleness is trivially fixable — the index is derived and cheap."""
        self.stand_up()
        subprocess.run([sys.executable, INDEX, "build"], cwd=self.cwd,
                       capture_output=True)
        h.write_doc(self.cwd, "docs/03-tasks.md",
                    TASKS + "\n## T3: Extra\n- **Covers:** FR-1\n"
                            "- **Test criteria:** AC-1.1\n"
                            "- **Allowed files:** `src/extra.py`\n")
        data = brief_json(self.cwd, "developer", "--task", "T3")
        self.assertEqual(data["task"]["id"], "T3")

    def test_the_briefing_writes_nothing_but_the_index(self):
        self.stand_up()
        before = h.read_state(self.cwd)
        with open(os.path.join(self.cwd, "docs", "02-spec.md"), "rb") as f:
            spec = f.read()
        brief(self.cwd, "developer", "--task", "T1")
        self.assertEqual(before, h.read_state(self.cwd))
        with open(os.path.join(self.cwd, "docs", "02-spec.md"), "rb") as f:
            self.assertEqual(spec, f.read())


class ArchitectBriefingTest(unittest.TestCase):
    """R9: architects get a requirement slice, so they can write a delta.

    This briefing deliberately does NOT come from the derived index: at the
    architect stage there is no spec, so there is no approval to inherit and
    nothing for an index to be stale against.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "item store")
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF_DOC + "\n## Constraints\n"
                    "- Python 3.9+, stdlib only.\n")

    def test_the_requirements_arrive_verbatim_with_their_ids(self):
        data = brief_json(self.cwd, "architect", "--lens", "speed")
        self.assertEqual([r["id"] for r in data["requirements"]],
                         ["FR-1", "FR-2"])
        self.assertIn("POST /items stores an item", data["requirements"][0]["text"])

    def test_the_scope_fence_travels_with_the_requirements(self):
        data = brief_json(self.cwd, "architect", "--lens", "simplicity")
        self.assertEqual(data["non_goals"], ["No auth."])
        self.assertEqual(data["constraints"], ["Python 3.9+, stdlib only."])

    def test_a_requirement_wrapped_over_several_lines_arrives_whole(self):
        """todo-e2e run: the Analyst wraps long bullets; the briefing handed the
        architect only each requirement's first line."""
        h.write_doc(self.cwd, "docs/01-brief.md",
                    "# Brief\n\n## Functional requirements\n"
                    "- FR-1: A task has a title (required, 1-200 characters), an\n"
                    "  optional due date (YYYY-MM-DD) and a priority.\n"
                    "- FR-2: GET /tasks lists tasks.\n"
                    "- FR-3: POST /tasks rejects an empty title,\n"
                    "  an invalid priority, or a bad due date,\n"
                    "  with HTTP 400.\n\n"
                    "Free prose after a blank line is not part of FR-3.\n\n"
                    "## Non-goals\n"
                    "- Editing a task after creation (assumed; only\n"
                    "  complete and delete are must-haves).\n"
                    "- No auth.\n")
        data = brief_json(self.cwd, "architect", "--lens", "speed")
        text = dict((r["id"], r["text"]) for r in data["requirements"])
        self.assertEqual(text["FR-1"], "A task has a title (required, 1-200 characters), an "
                                       "optional due date (YYYY-MM-DD) and a priority.")
        self.assertEqual(text["FR-2"], "GET /tasks lists tasks.")
        self.assertEqual(text["FR-3"], "POST /tasks rejects an empty title, an invalid "
                                       "priority, or a bad due date, with HTTP 400.")
        self.assertEqual(data["non_goals"],
                         ["Editing a task after creation (assumed; only complete and "
                          "delete are must-haves).", "No auth."])

    def test_the_briefing_is_utf8_whatever_the_console_encoding(self):
        """todo-e2e run: on Windows a piped cf_brief wrote cp1252, and an em
        dash in an AC reached the developer as U+FFFD. A briefing carries the
        spec's exact words; it must carry its exact characters too."""
        h.write_doc(self.cwd, "docs/01-brief.md",
                    "# Brief\n- FR-1: boundary edge case — due today is not overdue.\n")
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        result = subprocess.run([sys.executable, BRIEF, "architect", "--lens", "speed"],
                                cwd=self.cwd, capture_output=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("edge case — due today".encode("utf-8"), result.stdout)

    def test_the_lens_is_carried_and_explained(self):
        for lens in ("speed", "simplicity", "scalability"):
            data = brief_json(self.cwd, "architect", "--lens", lens)
            self.assertEqual(data["lens"], lens)
            self.assertIn(lens, brief(self.cwd, "architect", "--lens", lens).stdout)

    def test_the_briefing_tells_the_architect_not_to_restate(self):
        """Three designs repeating the same requirements is that text four
        times in the Judge's context, and none of the copies is a decision."""
        text = brief(self.cwd, "architect", "--lens", "speed").stdout
        self.assertIn("Do not restate them", text)
        self.assertIn("write only what your lens", text)

    def test_an_unknown_lens_is_refused(self):
        self.assertEqual(
            brief(self.cwd, "architect", "--lens", "elegance").returncode, 2)

    def test_a_brief_with_no_requirements_is_refused(self):
        """An architect briefed on nothing designs against its own guesses."""
        h.write_doc(self.cwd, "docs/01-brief.md", "# Brief\nWe want a thing.\n")
        result = brief(self.cwd, "architect", "--lens", "speed")
        self.assertEqual(result.returncode, 1)
        self.assertIn("declares no FR-n", result.stderr)

    def test_a_missing_brief_is_refused(self):
        os.remove(os.path.join(self.cwd, "docs", "01-brief.md"))
        result = brief(self.cwd, "architect", "--lens", "speed")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Analyst has not run", result.stderr)

    def test_it_needs_no_index_and_builds_none(self):
        brief(self.cwd, "architect", "--lens", "speed")
        self.assertFalse(os.path.exists(
            os.path.join(self.cwd, ".crunchflow", "context")))


if __name__ == "__main__":
    unittest.main()
