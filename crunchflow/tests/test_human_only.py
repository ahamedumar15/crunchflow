"""IMP-1: the operations only a human may authorise, and the routes round them.

Phase 0 showed nothing in a hook payload proves a human typed a command: a
model can start `claude -p "/crunchflow:crunch-approve"` and the child session
looks exactly like a person at the keyboard. So the gate does not try to spot
the human. It refers approve, a forced stage, a layout change and reset to
Claude Code's own permission prompt ("ask"), and it denies the two routes that
would make that prompt pointless: a second Claude session, and Python that
loads the plugin's modules in-process (W8 - `import cf_state; save(...)`
flipped spec_approved with nothing in the trail).

Every test runs the real gate as a hook subprocess, as Claude Code does.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

CF = h.CF.replace("\\", "/")
SCRIPTS = os.path.dirname(h.CF).replace("\\", "/")
FORGE = ("import sys; sys.path.insert(0, '%s'); import cf_state as s; "
         "st = s.load(); st['spec_approved'] = True; s.save(st)" % SCRIPTS)


def reason(result):
    out = result.stdout.strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else ""


class AtTheGate(unittest.TestCase):
    """A real pipeline stopped at the human gate, spec not yet approved."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        h.cf(self.cwd, "init", "--idea", "human-only", "--quick")
        h.walk_to_awaiting_approval(self.cwd)

    def tearDown(self):
        self._tmp.cleanup()

    def bash(self, command):
        return h.bash_gate(self.cwd, command)

    def powershell(self, command):
        payload = json.dumps({"tool_name": "PowerShell", "tool_input": {"command": command},
                              "cwd": self.cwd})
        return h.gate(self.cwd, "", raw_stdin=payload)


class HumanOnlyOperationsAreReferredToTheHuman(AtTheGate):
    # AC-1.1
    def test_approve_run_by_the_model_is_referred_to_the_human(self):
        result = self.bash('python "%s" approve' % CF)
        self.assertEqual(h.decision(result), "ask")
        self.assertIn("approve the spec", reason(result))

    def test_the_referral_is_recorded_in_the_trail(self):
        self.bash('python "%s" approve' % CF)
        entries = [e for e in h.audit_entries(self.cwd) if e["event"] == "HUMAN_CONFIRMATION"]
        self.assertEqual(len(entries), 1)
        self.assertIn("approve the spec", entries[0]["detail"])

    def test_asking_changes_nothing_by_itself(self):
        self.bash('python "%s" approve' % CF)
        state = h.read_state(self.cwd)
        self.assertFalse(state.get("spec_approved"))
        self.assertEqual(state["stage"], "awaiting_approval")

    # AC-1.2
    def test_a_forced_stage_is_referred_including_an_abbreviated_flag(self):
        for flag in ("--force", "--forc", "--f", "--force=1"):
            with self.subTest(flag):
                result = self.bash('python "%s" set-stage developer %s' % (CF, flag))
                self.assertEqual(h.decision(result), "ask")

    def test_an_ordinary_stage_change_is_not_referred(self):
        self.assertEqual(h.decision(self.bash('python "%s" set-stage planner' % CF)), "allow")

    # AC-1.3
    def test_changing_the_layout_is_referred_including_abbreviations(self):
        for args in ("--preset node", "--pre node", "--code-roots lib", "--detect", "--force",
                     "--traceability standard", "--trace strict"):
            with self.subTest(args):
                result = self.bash('python "%s" config %s' % (CF, args))
                self.assertEqual(h.decision(result), "ask")

    def test_reading_the_layout_is_not_referred(self):
        self.assertEqual(h.decision(self.bash('python "%s" config' % CF)), "allow")
        self.assertEqual(h.decision(self.bash('python "%s" config --help' % CF)), "allow")

    # AC-1.4
    def test_reset_is_referred(self):
        for args in ("reset", "reset --force"):
            with self.subTest(args):
                self.assertEqual(h.decision(self.bash('python "%s" %s' % (CF, args))), "ask")

    # AC-1.5
    def test_every_spelling_of_the_invocation_is_referred(self):
        spellings = [
            'py -3 "%s" approve' % CF,
            'python3 "%s" approve' % CF,
            'CF="%s"; python "$CF" approve' % CF,
            "bash -c 'python \"%s\" approve'" % CF,
            'PYTHONPATH="%s" python -m cf_state approve' % SCRIPTS,
            'python "%s" show && python "%s" approve' % (CF, CF),
            'env python "%s" approve' % CF,
        ]
        for command in spellings:
            with self.subTest(command):
                self.assertEqual(h.decision(self.bash(command)), "ask")

    def test_a_spelling_the_gate_cannot_resolve_is_never_allowed(self):
        """After a cd the gate cannot follow into the plugin, the script is
        unreadable to it and the older rule refuses it outright - stricter
        than asking, which is the acceptable direction to be wrong in."""
        result = self.bash('cd "%s" && python cf_state.py approve' % SCRIPTS)
        self.assertNotEqual(h.decision(result), "allow")

    # AC-1.6
    def test_a_subcommand_the_gate_cannot_read_is_referred(self):
        result = self.bash('python "%s" "$WHAT"' % CF)
        self.assertEqual(h.decision(result), "ask")

    def test_a_subcommand_held_in_a_variable_is_judged_by_its_value(self):
        self.assertEqual(h.decision(self.bash('W=approve; python "%s" $W' % CF)), "ask")
        self.assertEqual(h.decision(self.bash('W=show; python "%s" $W' % CF)), "allow")

    # AC-1.7
    def test_the_dispatchers_everyday_commands_are_untouched(self):
        for args in ("show --projection orchestrator", "log human REQUIREMENTS --detail x",
                     "budgets", "verify-spec", "timings", "spec-score 9",
                     "start-task --id T1 --title x --files src/a.py",
                     "complete-task", "qa-loop", "end --status done", "commands --key test"):
            with self.subTest(args):
                self.assertEqual(h.decision(self.bash('python "%s" %s' % (CF, args))), "allow")

    # AC-1.10
    def test_a_deny_beats_a_referral_in_the_same_command(self):
        result = self.bash('python "%s" approve && echo x > src/app.py' % CF)
        self.assertEqual(h.decision(result), "deny")


class TheRoutesRoundThePromptAreDenied(AtTheGate):
    # AC-1.8
    def test_starting_another_claude_session_is_denied(self):
        for command in ('claude -p "/crunchflow:crunch-approve"',
                        'claude --print "/crunchflow:crunch-approve"',
                        'claude "/crunchflow:crunch-approve"',
                        'claude.exe -p "approve it"',
                        'npx @anthropic-ai/claude-code -p "approve"',
                        'echo "/crunchflow:crunch-approve" | claude -p',
                        "bash -c 'claude -p approve'"):
            with self.subTest(command):
                result = self.bash(command)
                self.assertEqual(h.decision(result), "deny")
                self.assertIn("another Claude Code session", reason(result))

    def test_asking_claude_its_version_is_harmless(self):
        self.assertEqual(h.decision(self.bash("claude --version")), "allow")

    def test_the_refusal_is_recorded_in_the_trail(self):
        self.bash('claude -p "/crunchflow:crunch-approve"')
        blocked = [e for e in h.audit_entries(self.cwd) if e["event"] == "BLOCKED"]
        self.assertTrue(any("Claude Code session" in e["detail"] for e in blocked))

    # AC-1.9
    def test_python_that_imports_the_plugin_in_process_is_denied(self):
        result = self.bash('python -c "%s"' % FORGE)
        self.assertEqual(h.decision(result), "deny")
        self.assertIn("cf_state", reason(result))

    def test_every_carrier_of_the_import_is_denied(self):
        h.write_doc(self.cwd, "forge.py", FORGE.replace("; ", "\n") + "\n")
        carriers = [
            "python - <<'EOF'\n%s\nEOF" % FORGE.replace("; ", "\n"),
            "python forge.py",
            "python < forge.py",
            'python -c "import runpy; runpy.run_path(\'%s\')"' % CF,
            'python -c "from cf_common import save_state"',
            'python -c "import importlib; importlib.import_module(\'cf_state\')"',
            "bash -c 'python -c \"import cf_state\"'",
        ]
        for command in carriers:
            with self.subTest(command):
                self.assertEqual(h.decision(self.bash(command)), "deny")

    def test_a_heredoc_given_to_a_script_is_its_input_not_a_program(self):
        """imp12-e2e: the orchestrator fed the Release handoff to cf_handoff.py
        in a heredoc; it mentioned cf_trace, and the gate parsed the DATA as
        Python and refused it. The script runs; the heredoc is what it reads."""
        handoff = os.path.join(SCRIPTS, "cf_handoff.py").replace("\\", "/")
        command = ('python "%s" parse release <<\'EOF\'\nSTATUS: done\n'
                   'TASKS_DONE: 3/3 (cf_trace warning: T1 and T2 share a scope)\n'
                   'EOF' % handoff)
        self.assertEqual(h.decision(self.bash(command)), "allow")

    def test_a_heredoc_that_is_the_program_is_still_judged(self):
        h.write_doc(self.cwd, "runner.py", "import sys\nexec(sys.stdin.read())\n")
        for command in ("python <<'EOF'\nimport cf_trace\nEOF",
                        "python - <<'EOF'\nimport cf_state\nEOF",
                        # -m: the module is not read, so its heredoc still is
                        "python -m runner <<'EOF'\nimport cf_state\nEOF",
                        # a script that executes its stdin is refused as the script
                        "python runner.py <<'EOF'\nimport cf_state\nEOF"):
            with self.subTest(command):
                self.assertEqual(h.decision(self.bash(command)), "deny")

    def test_python_that_loads_from_the_plugin_directory_is_denied(self):
        root = os.path.dirname(SCRIPTS)
        result = self.bash('python -c "exec(open(\'%s/hooks/gate.py\').read())"' % root)
        self.assertEqual(h.decision(result), "deny")

    def test_the_attack_really_works_without_the_gate(self):
        """The W8 attack is live, so denying it is not flattery."""
        import subprocess
        subprocess.run([sys.executable, "-c", FORGE], cwd=self.cwd, check=True)
        self.assertTrue(h.read_state(self.cwd)["spec_approved"])

    def test_ordinary_python_is_untouched(self):
        for command in ('python -c "print(1)"', "python -m unittest discover -s tests",
                        'python -c "import json; print(json.dumps({}))"'):
            with self.subTest(command):
                self.assertEqual(h.decision(self.bash(command)), "allow")


class PowerShellIsNotAWayRound(AtTheGate):
    # AC-1.11
    def test_powershell_is_refused_while_a_pipeline_is_governed(self):
        result = self.powershell('python "%s" approve' % CF)
        self.assertEqual(h.decision(result), "deny")
        self.assertIn("cannot read PowerShell", reason(result))

    def test_powershell_cannot_write_state_while_governed(self):
        result = self.powershell("Set-Content .crunchflow/state.json '{}'")
        self.assertEqual(h.decision(result), "deny")

    def test_outside_a_run_powershell_human_only_operations_are_referred(self):
        h.cf(self.cwd, "end", "--status", "failed")
        result = self.powershell('& python "%s" reset --force' % CF)
        self.assertEqual(h.decision(result), "ask")

    def test_outside_a_run_powershell_cannot_start_a_claude_session(self):
        h.cf(self.cwd, "end", "--status", "failed")
        result = self.powershell('claude -p "/crunchflow:crunch-approve"')
        self.assertEqual(h.decision(result), "deny")

    def test_outside_a_run_powershell_cannot_import_the_plugin(self):
        h.cf(self.cwd, "end", "--status", "failed")
        result = self.powershell('python -c "import cf_state"')
        self.assertEqual(h.decision(result), "deny")

    def test_outside_a_run_ordinary_powershell_is_untouched(self):
        h.cf(self.cwd, "end", "--status", "failed")
        for command in ("Get-ChildItem", 'python "%s" show' % CF, "git status"):
            with self.subTest(command):
                self.assertEqual(h.decision(self.powershell(command)), "allow")


class OutsideACrunchFlowProject(unittest.TestCase):
    """No .crunchflow/: the bypass routes have nothing to bypass, so the gate
    stays out of the way of an unrelated project."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_claude_and_python_are_untouched(self):
        for command in ('claude -p "summarise this repo"', 'python -c "import cf_state"'):
            with self.subTest(command):
                self.assertEqual(h.decision(h.bash_gate(self.cwd, command)), "allow")

    def test_approve_is_still_referred(self):
        """It touches nothing here, but asking costs one click and the gate
        need not decide whether this directory is about to become a project."""
        self.assertEqual(h.decision(h.bash_gate(self.cwd, 'python "%s" approve' % CF)), "ask")


if __name__ == "__main__":
    unittest.main()
