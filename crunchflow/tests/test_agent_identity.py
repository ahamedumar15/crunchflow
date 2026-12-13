"""IMP-12 - the gate knows who is acting (W7).

Stage and task scope say WHAT may be written and WHERE. Until now nothing said
BY WHOM: during the developer stage the orchestrator, QA or any other subagent
could write the current task's files and the gate would allow it, because the
file was in scope. The TDD developer, its briefing and its handoff were then
optional.

Claude Code puts `agent_type` and `agent_id` on every hook payload from inside a
subagent and on none from the main session (measured in a spike - see
THREAT_MODEL.md, "Who is acting"). A plugin agent's type is namespaced
(`crunchflow:crunchflow-developer`), and a project cannot define a namespaced
agent, so the type cannot be claimed from the project. `claude --agent <type>`
gives the main session the type with NO agent_id, so both are required.

The rules under test:
- developer stage: code and tests only by the developer agent (rule 4b);
- qa stage: QA's own tests and the QA report only by the QA agent (rule 6b);
- the integrity check applies the same rule to what a shell command changed,
  where it knows who ran it, and never where it does not.
"""
import os
import subprocess
import sys
import tempfile
import unittest
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "hooks"))
import helpers as h  # noqa: E402

DEVELOPER = "crunchflow:crunchflow-developer"
QA = "crunchflow:crunchflow-qa"
FLAG_SESSION = {"agent_type": DEVELOPER}          # claude --agent: a type, no agent_id
INTEGRITY = os.path.join(h.ROOT, "hooks", "integrity.py")
ORIGINAL = "def main():\n    return 1\n"


class Build(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "x")
        h.write_spec(self.cwd)
        h.cf(self.cwd, "set-stage", "awaiting_approval", "--force")
        h.cf(self.cwd, "approve")

    def put(self, rel, text):
        path = os.path.join(self.cwd, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def read(self, rel):
        with open(os.path.join(self.cwd, *rel.split("/")), encoding="utf-8") as f:
            return f.read()

    def path(self, rel):
        return os.path.join(self.cwd, *rel.split("/"))

    def write(self, rel, agent):
        return h.gate(self.cwd, self.path(rel), agent=agent)

    def developer_stage(self):
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "t",
             "--files", "src/app.py,tests/test_app.py")

    def qa_stage(self):
        h.cf(self.cwd, "set-stage", "qa", "--force")


class DeveloperStageTest(Build):
    def setUp(self):
        super().setUp()
        self.developer_stage()

    def test_the_developer_agent_writes_its_task_files(self):
        """The control: the rule must not stop the agent it is for."""
        for rel in ("src/app.py", "tests/test_app.py"):
            with self.subTest(rel):
                self.assertEqual(h.decision(self.write(rel, DEVELOPER)), "allow")
        self.assertEqual(h.decision(h.bash_gate(self.cwd, "echo x > src/app.py",
                                                agent=DEVELOPER)), "allow")

    def test_the_orchestrator_may_not_write_the_task_s_files(self):
        r = self.write("src/app.py", h.MAIN)
        self.assertEqual(h.decision(r), "deny")
        self.assertIn("only by the developer agent", r.stdout)
        self.assertIn("the main session", r.stdout)

    def test_nor_the_task_s_tests(self):
        self.assertEqual(h.decision(self.write("tests/test_app.py", h.MAIN)), "deny")

    def test_nor_through_the_shell(self):
        for command in ("echo x > src/app.py", "cp src/app.py src/app.py.bak && "
                        "echo x > src/app.py"):
            with self.subTest(command):
                self.assertEqual(h.decision(h.bash_gate(self.cwd, command, agent=h.MAIN)),
                                 "deny")

    def test_any_other_subagent_is_refused(self):
        for agent in ("general-purpose", "Explore", QA, "crunchflow:crunchflow-planner"):
            with self.subTest(agent):
                r = self.write("src/app.py", agent)
                self.assertEqual(h.decision(r), "deny")
                self.assertIn("the '%s' agent" % agent, r.stdout)

    def test_a_project_agent_with_the_developer_s_bare_name_is_refused(self):
        """A project's .claude/agents/ can define 'crunchflow-developer', but
        its type then carries no plugin namespace."""
        self.assertEqual(h.decision(self.write("src/app.py", "crunchflow-developer")),
                         "deny")

    def test_a_session_started_as_the_developer_is_refused(self):
        """`claude --agent crunchflow:crunchflow-developer` carries the type and
        no agent_id: it is a session, not the dispatched subagent."""
        r = self.write("src/app.py", FLAG_SESSION)
        self.assertEqual(h.decision(r), "deny")
        self.assertIn("not a subagent", r.stdout)

    def test_the_refusal_is_on_the_record_with_who_made_it(self):
        self.write("src/app.py", "general-purpose")
        blocked = [e for e in h.audit_entries(self.cwd) if e["event"] == "BLOCKED"]
        self.assertTrue(any("general-purpose" in e["detail"]
                            and "not the developer" in e["detail"] for e in blocked),
                        blocked)

    def test_scope_still_applies_to_the_developer(self):
        """Identity is added to the rules, not substituted for them."""
        self.assertEqual(h.decision(self.write("src/other.py", DEVELOPER)), "deny")

    def test_files_that_are_not_code_are_unaffected(self):
        for rel in ("README.md", "notes/plan.txt"):
            with self.subTest(rel):
                self.assertEqual(h.decision(self.write(rel, h.MAIN)), "allow")


class QaStageTest(Build):
    def setUp(self):
        super().setUp()
        self.qa_stage()

    def test_the_qa_agent_writes_its_own_tests_and_its_report(self):
        for rel in ("tests/qa/test_contract.py", "docs/04-qa-report.md"):
            with self.subTest(rel):
                self.assertEqual(h.decision(self.write(rel, QA)), "allow")

    def test_nobody_else_writes_qa_s_tests(self):
        for agent in (h.MAIN, DEVELOPER, "general-purpose", {"agent_type": QA}):
            with self.subTest(agent=agent):
                r = self.write("tests/qa/test_contract.py", agent)
                self.assertEqual(h.decision(r), "deny")
                self.assertIn("only by the QA agent", r.stdout)

    def test_nobody_else_writes_qa_s_verdict(self):
        for agent in (h.MAIN, DEVELOPER):
            with self.subTest(agent=agent):
                r = self.write("docs/04-qa-report.md", agent)
                self.assertEqual(h.decision(r), "deny")
                self.assertIn("written only by the QA agent", r.stdout)

    def test_qa_still_may_not_write_code(self):
        self.assertEqual(h.decision(self.write("src/app.py", QA)), "deny")


class UnchangedOutsideTheStagesTest(Build):
    def test_outside_a_run_identity_is_not_asked(self):
        h.cf(self.cwd, "end", "--status", "failed")
        self.assertEqual(h.decision(self.write("src/app.py", h.MAIN)), "allow")

    def test_the_planner_stage_is_unchanged(self):
        """Only code, tests and QA's own files are bound to an agent; the
        Planner's document keeps its stage rule alone."""
        self.assertEqual(h.decision(self.write("docs/03-tasks.md", h.MAIN)), "allow")


class RuleFunctionTest(unittest.TestCase):
    """gate.evaluate stays a pure function, and its new argument is optional."""

    def setUp(self):
        import gate
        self.gate = gate
        self.config = gate.load_config(tempfile.gettempdir())
        self.state = {"pipeline_active": True, "stage": "developer",
                      "spec_approved": True,
                      "current_task": {"id": "T1", "allowed_files": ["src/app.py"]}}

    def judge(self, actor):
        return self.gate.evaluate("src/app.py", "src/app.py", "Write", self.state,
                                  tempfile.gettempdir(), self.config, actor)[0]

    def test_an_unknown_actor_is_not_judged_by_identity(self):
        self.assertEqual(self.judge(None), self.gate.ALLOW)

    def test_a_known_actor_is(self):
        self.assertEqual(self.judge(self.gate.actor_of({})), self.gate.DENY)
        self.assertEqual(self.judge(self.gate.actor_of(
            {"agent_type": DEVELOPER, "agent_id": "a1"})), self.gate.ALLOW)

    def test_the_six_argument_call_still_works(self):
        decision = self.gate.evaluate("src/app.py", "src/app.py", "Write", self.state,
                                      tempfile.gettempdir(), self.config)[0]
        self.assertEqual(decision, self.gate.ALLOW)


class IntegrityTest(Build):
    """What a program writes from inside its own process, the gate cannot see
    beforehand. After a shell command, the integrity check knows who ran it."""

    PLANT = "open('s'+'rc/'+'app.py','w').write('def main():\\n    return 2\\n')\n"

    def setUp(self):
        super().setUp()
        self.developer_stage()
        self.put("src/app.py", ORIGINAL)
        self.put("helper.py", self.PLANT)
        self.hook("PreToolUse", h.MAIN)                  # the baseline

    def hook(self, event, agent, command='python -c "import helper"'):
        payload = {"hook_event_name": event, "tool_name": "Bash", "cwd": self.cwd,
                   "tool_input": {"command": command}}
        payload.update(h.identity(self.cwd, agent))
        return subprocess.run([sys.executable, INTEGRITY], input=json.dumps(payload),
                              capture_output=True, text=True, encoding="utf-8",
                              cwd=self.cwd, timeout=60)

    def run_helper(self):
        subprocess.run([sys.executable, "-c", "import helper"], cwd=self.cwd, check=True)

    def test_the_orchestrator_s_in_program_write_is_undone(self):
        self.run_helper()
        r = self.hook("PostToolUse", h.MAIN)
        self.assertEqual(self.read("src/app.py"), ORIGINAL)
        self.assertIn("only by the developer agent", r.stdout)

    def test_a_failing_command_is_judged_the_same(self):
        self.run_helper()
        self.hook("PostToolUseFailure", "general-purpose")
        self.assertEqual(self.read("src/app.py"), ORIGINAL)

    def test_the_developer_s_in_program_write_is_kept(self):
        self.run_helper()
        self.hook("PostToolUse", DEVELOPER)
        self.assertEqual(self.read("src/app.py"), "def main():\n    return 2\n")

    def test_where_the_author_is_unknown_identity_is_not_judged(self):
        """At the checkpoint before a call, a change may be the developer's own
        earlier Write; guessing its author would undo legitimate work."""
        self.run_helper()
        self.hook("PreToolUse", h.MAIN)
        self.assertEqual(self.read("src/app.py"), "def main():\n    return 2\n")


if __name__ == "__main__":
    unittest.main()
