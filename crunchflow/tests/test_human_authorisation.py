"""IMP-1b: approvals that cannot be forged.

The gate refers the human-only operations (approve, set-stage --force, config
changes, reset, complete-task --unproven) to Claude Code's permission prompt.
These tests pin what makes that referral hard to walk round:

  * the gate writes a one-time record of each prompt it shows, and inside
    Claude Code (CLAUDECODE set) cf_state.py refuses the operation unless it
    takes a fresh, unused record for that operation and that --by name - so a
    command that reached the script without passing the gate does nothing;
  * a subagent never gets the prompt: its human-only command is denied;
  * in auto, bypassPermissions and dontAsk modes the prompt may not reach a
    person, so the gate denies instead of asking;
  * a command that names CLAUDECODE is refused during a run;
  * --by must name a person, not a model, and be on `approvers` when set.

Every test drives the real gate and cf_state.py as subprocesses.
"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

CF = h.CF.replace("\\", "/")
INSIDE = {"CLAUDECODE": "1"}          # cf_state.py run from a Claude Code tool shell


def payload(cwd, command, mode=None, agent=None):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd,
            "session_id": "s-test"}
    if mode is not None:
        body["permission_mode"] = mode
    if agent:
        body.update({"agent_type": agent, "agent_id": "a1"})
    return json.dumps(body)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "approvals", "--quick")
        h.walk_to_awaiting_approval(self.cwd)

    def tearDown(self):
        self._tmp.cleanup()

    def ask(self, args, mode="default", agent=None):
        """The main session runs `cf_state.py <args>` through the gate."""
        return h.gate(self.cwd, "", raw_stdin=payload(
            self.cwd, 'python "%s" %s' % (CF, args), mode, agent))

    def records(self):
        path = os.path.join(self.cwd, ".crunchflow", "asks.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def events(self, name):
        return [e for e in h.audit_entries(self.cwd) if e["event"] == name]

    def approve(self, by="Alice Example", env=INSIDE):
        return h.cf(self.cwd, "approve", "--by", by, env=env, check=False)

    def approved(self):
        return bool(h.read_state(self.cwd).get("spec_approved"))


class TheGateRecordsWhatItAsks(Base):
    def test_asking_writes_a_record_of_the_operation_and_name(self):
        self.assertEqual(h.decision(self.ask('approve --by "Alice Example"')), "ask")
        record = self.records()[-1]
        self.assertEqual(record["kind"], "approve")
        self.assertEqual(record["by"], "Alice Example")
        self.assertEqual(record["session"], "s-test")

    def test_each_operation_is_recorded_by_its_kind(self):
        for args, kind in (("set-stage developer --force --by Al", "set-stage --force"),
                           ("config --preset node --by Al", "config"),
                           ("reset --by=Al", "reset"),
                           ("complete-task --unproven x --by Al", "complete-task --unproven"),
                           ("$OP", "unknown")):
            with self.subTest(args):
                self.assertEqual(h.decision(self.ask(args)), "ask")
                self.assertEqual(self.records()[-1]["kind"], kind)

    def test_a_subagent_is_denied_and_nothing_is_recorded(self):
        result = self.ask("approve --by Al", agent="crunchflow:crunchflow-developer")
        self.assertEqual(h.decision(result), "deny")
        self.assertIn("subagent never runs it", result.stdout)
        self.assertEqual(self.records(), [])

    def test_unattended_modes_are_denied(self):
        for mode in ("auto", "bypassPermissions", "dontAsk"):
            with self.subTest(mode):
                result = self.ask("approve --by Al", mode=mode)
                self.assertEqual(h.decision(result), "deny")
                self.assertIn("default permission mode", result.stdout)
        self.assertEqual(self.records(), [])

    def test_attended_modes_still_ask(self):
        for mode in ("default", "acceptEdits", "plan", None):
            with self.subTest(mode):
                self.assertEqual(h.decision(self.ask("approve --by Al", mode=mode)), "ask")

    def test_clearing_claudecode_is_refused_during_a_run(self):
        for command in ('env -u CLAUDECODE python "%s" approve --by Al' % CF,
                        'CLAUDECODE= python "%s" approve --by Al' % CF,
                        'unset CLAUDECODE; python "%s" approve --by Al' % CF,
                        'python -c "import os; os.environ.pop(\'CLAUDECODE\')"'):
            with self.subTest(command):
                result = h.gate(self.cwd, "", raw_stdin=payload(self.cwd, command))
                self.assertEqual(h.decision(result), "deny")

    def test_claudecode_is_not_policed_outside_a_project(self):
        with tempfile.TemporaryDirectory() as other:
            result = h.gate(other, "", raw_stdin=payload(other, "echo $CLAUDECODE"))
            self.assertEqual(h.decision(result), "allow")


class TheScriptNeedsThePrompt(Base):
    def test_inside_claude_code_approve_without_a_prompt_is_refused(self):
        r = self.approve()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no permission prompt was shown", r.stderr)
        self.assertFalse(self.approved())

    def test_approve_after_the_prompt_succeeds_and_names_the_person(self):
        self.ask('approve --by "Alice Example"')
        r = self.approve()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("approved by Alice Example", r.stdout)
        state = h.read_state(self.cwd)
        self.assertEqual(state["spec_approved_by"], "Alice Example")
        self.assertIn("by Alice Example", self.events("SPEC_APPROVED")[-1]["detail"])
        detail = self.events("HUMAN_AUTHORISED")[-1]["detail"]
        self.assertIn("approve by Alice Example - permission prompt", detail)

    def test_a_prompt_authorises_one_run(self):
        h.cf(self.cwd, "approve")                          # own terminal
        self.ask("set-stage planner --force --by Al")
        ok = h.cf(self.cwd, "set-stage", "planner", "--force", "--by", "Al",
                  env=INSIDE, check=False)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        again = h.cf(self.cwd, "set-stage", "planner", "--force", "--by", "Al",
                     env=INSIDE, check=False)
        self.assertIn("no permission prompt was shown", again.stderr)

    def test_the_prompt_is_for_the_name_it_showed(self):
        self.ask("approve --by Alice")
        r = self.approve(by="Bob")
        self.assertIn("no permission prompt was shown", r.stderr)
        self.assertFalse(self.approved())

    def test_the_prompt_is_for_the_operation_it_showed(self):
        self.ask("reset --by Alice")
        r = self.approve(by="Alice")
        self.assertIn("no permission prompt was shown", r.stderr)

    def test_a_stale_prompt_does_not_count(self):
        self.ask("approve --by Alice")
        path = os.path.join(self.cwd, ".crunchflow", "asks.jsonl")
        records = self.records()
        records[-1]["at"] = time.time() - 16 * 60
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in records))
        self.assertIn("no permission prompt was shown", self.approve(by="Alice").stderr)

    def test_a_command_the_gate_could_not_read_was_shown_whole(self):
        self.ask("$WHAT")
        self.assertEqual(self.approve(by="Alice").returncode, 0)

    def test_outside_claude_code_no_prompt_is_needed(self):
        r = self.approve(env={})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("own terminal", self.events("HUMAN_AUTHORISED")[-1]["detail"])

    def test_every_human_only_operation_checks(self):
        h.cf(self.cwd, "approve")
        for args in (["set-stage", "planner", "--force", "--by", "Al"],
                     ["config", "--traceability", "strict", "--force", "--by", "Al"],
                     ["reset", "--force", "--by", "Al"]):
            with self.subTest(args[0]):
                r = h.cf(self.cwd, *args, env=INSIDE, check=False)
                self.assertIn("no permission prompt was shown", r.stderr)


class TheNameMustBeAPerson(Base):
    def test_a_name_is_required(self):
        r = h.cf(self.cwd, "approve", by=None, check=False)
        self.assertIn("--by", r.stderr)
        self.assertFalse(self.approved())

    def test_model_names_are_refused(self):
        for name in ("Claude", "the AI", "Opus 5", "approval-bot", "CrunchFlow orchestrator"):
            with self.subTest(name):
                r = self.approve(by=name, env={})
                self.assertIn("names a model or a tool", r.stderr)
        self.assertFalse(self.approved())

    def test_the_approvers_list_is_enforced(self):
        h.cf(self.cwd, "config", "--approvers", "Alice Example, Bob", "--force")
        self.assertIn("not on this project's approver list",
                      self.approve(by="Mallory", env={}).stderr)
        self.assertEqual(self.approve(by="alice example", env={}).returncode, 0)

    def test_the_approvers_list_refuses_model_names_and_can_be_cleared(self):
        r = h.cf(self.cwd, "config", "--approvers", "Alice,Claude", "--force", check=False)
        self.assertIn("names a model or a tool", r.stderr)
        h.cf(self.cwd, "config", "--approvers", "Alice", "--force")
        h.cf(self.cwd, "config", "--approvers", "none", "--force", by="Alice")
        self.assertIn("any person", h.cf(self.cwd, "config").stdout)

    def test_the_layout_carries_the_list_across_a_preset(self):
        h.cf(self.cwd, "config", "--approvers", "Alice", "--force")
        h.cf(self.cwd, "config", "--preset", "node", "--force", by="Alice")
        self.assertIn("Alice", h.cf(self.cwd, "config").stdout)

    def test_the_receipt_names_the_approver(self):
        self.approve(env={})
        h.cf(self.cwd, "end", "--status", "failed")
        with open(os.path.join(self.cwd, ".crunchflow", "receipt.json"),
                  encoding="utf-8") as f:
            self.assertEqual(json.load(f)["spec"]["approved_by"], "Alice Example")


if __name__ == "__main__":
    unittest.main()
