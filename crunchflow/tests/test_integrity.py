"""IMP-16: the integrity check - what a command actually changed.

The gate reads a command before it runs; a program can still write from
inside its own process (a planted module, a test runner, `node -e`). After
every command, and before every tool call, hooks/integrity.py judges each
change to a protected file with the gate's own rules and undoes the refused
ones. Every test runs the real hook as a subprocess with Claude Code's payload.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

INTEGRITY = os.path.join(h.ROOT, "hooks", "integrity.py")
ORIGINAL = "def main():\n    return 1\n"


def hook(cwd, event="PostToolUse", command="python -c 'import helper'", tool="Bash",
         agent="stage"):
    payload = {"hook_event_name": event, "tool_name": tool, "cwd": cwd,
               "tool_input": {"command": command} if tool == "Bash" else {"file_path": "x"}}
    payload.update(h.identity(cwd, agent))
    return subprocess.run([sys.executable, INTEGRITY], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", cwd=cwd,
                          timeout=60)


class Run(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.put("src/app.py", ORIGINAL)
        h.cf(self.cwd, "init", "--idea", "imp16", "--quick")

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, rel):
        return os.path.join(self.cwd, *rel.split("/"))

    def put(self, rel, text):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def read(self, rel):
        try:
            with open(self.path(rel), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None

    def approved(self):
        h.walk_to_awaiting_approval(self.cwd)
        h.cf(self.cwd, "approve")

    def to_qa(self):
        self.approved()
        h.cf(self.cwd, "set-stage", "qa", "--force")

    def to_developer(self):
        self.approved()
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "x",
             "--files", "src/app.py,tests/test_app.py")

    def blocked(self):
        return [e for e in h.audit_entries(self.cwd)
                if e["event"] == "BLOCKED" and e["detail"].startswith("integrity:")]


class Undone(Run):
    # AC-16.1: a change the rules refuse is undone, whoever made it
    def test_a_modified_file_is_restored(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")                       # the baseline
        self.put("src/app.py", "pwned")                    # from inside some program
        r = hook(self.cwd)
        self.assertEqual(self.read("src/app.py"), ORIGINAL)
        self.assertEqual(json.loads(r.stdout)["decision"], "block")
        self.assertIn("src/app.py", json.loads(r.stdout)["reason"])

    def test_a_deleted_file_is_restored(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        os.remove(self.path("src/app.py"))
        hook(self.cwd)
        self.assertEqual(self.read("src/app.py"), ORIGINAL)

    def test_a_created_source_file_is_quarantined(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("src/backdoor.py", "x = 1\n")
        self.put("helper.py", "x = 1\n")                   # rule 2c: outside every root
        hook(self.cwd)
        self.assertIsNone(self.read("src/backdoor.py"))
        self.assertIsNone(self.read("helper.py"))
        kept = os.path.join(self.cwd, ".crunchflow", "integrity", "quarantine")
        found = [f for _d, _s, files in os.walk(kept) for f in files]
        self.assertIn("backdoor.py", found)

    def test_every_refusal_is_recorded(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "pwned")
        hook(self.cwd)
        self.assertTrue(any("src/app.py modified" in e["detail"] for e in self.blocked()))

    # AC-16.2: every checkpoint catches it
    def test_a_failing_command_is_checked_too(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "pwned")
        r = hook(self.cwd, "PostToolUseFailure")
        self.assertEqual(self.read("src/app.py"), ORIGINAL)
        self.assertIn("src/app.py",
                      json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_the_gate_catches_what_a_background_job_left(self):
        """gate.py runs the checkpoint before it decides any file-changing call."""
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "pwned")
        r = h.bash_gate(self.cwd, "echo harmless")
        self.assertEqual(self.read("src/app.py"), ORIGINAL)
        self.assertEqual(h.decision(r), "deny")
        self.assertIn("integrity check", r.stdout)

    def test_the_gate_takes_the_first_baseline(self):
        self.to_qa()
        h.bash_gate(self.cwd, "echo harmless")
        self.assertTrue(os.path.exists(os.path.join(self.cwd, ".crunchflow", "integrity",
                                                    "manifest.json")))

    def test_subagent_stop_catches_it(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "pwned")
        hook(self.cwd, "SubagentStop")
        self.assertEqual(self.read("src/app.py"), ORIGINAL)

    def test_a_frozen_document_is_restored(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        brief = self.read("docs/01-brief.md")
        self.put("docs/01-brief.md", brief + "\nFR-9: added after approval\n")
        hook(self.cwd)
        self.assertEqual(self.read("docs/01-brief.md"), brief)

    def test_the_spec_is_left_to_its_hash(self):
        """A human may edit the approved spec and re-approve; the hash binding
        refuses every code write until then. Undoing the edit would break that."""
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        spec = self.read("docs/02-spec.md") + "\n- AC-9.9: a human's change\n"
        self.put("docs/02-spec.md", spec)
        hook(self.cwd)
        self.assertEqual(self.read("docs/02-spec.md"), spec)

    def test_a_removed_fingerprint_record_is_recorded(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        os.remove(os.path.join(self.cwd, ".crunchflow", "integrity", "manifest.json"))
        hook(self.cwd)
        self.assertTrue(any("missing or damaged" in e["detail"] for e in self.blocked()))


class Kept(Run):
    # AC-16.3: what the rules allow stays exactly as written
    def test_the_developer_keeps_its_own_files(self):
        self.to_developer()
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "def main():\n    return 2\n")
        self.put("tests/test_app.py", "import unittest\n")
        r = hook(self.cwd)
        self.assertEqual(r.stdout.strip(), "")
        self.assertEqual(self.read("src/app.py"), "def main():\n    return 2\n")
        self.assertEqual(self.read("tests/test_app.py"), "import unittest\n")
        self.assertEqual(self.blocked(), [])

    def test_qa_keeps_its_own_tests(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("tests/qa/test_x.py", "import unittest\n")
        hook(self.cwd)
        self.assertEqual(self.read("tests/qa/test_x.py"), "import unittest\n")

    def test_files_that_are_not_protected_are_ignored(self):
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put("tasks.json", "[]")
        self.put("dashboard.html", "<html>")
        hook(self.cwd)
        self.assertEqual(self.read("tasks.json"), "[]")
        self.assertEqual(self.blocked(), [])

    def test_a_command_that_moves_the_stage_on_is_judged_by_where_it_started(self):
        self.to_developer()
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "def main():\n    return 3\n")
        h.cf(self.cwd, "set-stage", "qa", "--force")        # same command, say
        hook(self.cwd, agent=h.STAGE_AGENTS["developer"])   # ...run by the developer
        self.assertEqual(self.read("src/app.py"), "def main():\n    return 3\n")

    def test_the_traceability_writer_is_excused_for_the_qa_report_only(self):
        self.to_qa()
        self.put("docs/04-qa-report.md", "# QA\nVERDICT: PASS\n")
        h.cf(self.cwd, "set-stage", "release", "--force")
        hook(self.cwd, "PreToolUse")
        self.put("docs/04-qa-report.md", "# QA\nVERDICT: PASS\n\n## Traceability\n")
        hook(self.cwd, command='python "/p/scripts/cf_trace.py" --write')
        self.assertIn("Traceability", self.read("docs/04-qa-report.md"))
        self.put("docs/04-qa-report.md", "# QA\nVERDICT: FAIL\n")
        hook(self.cwd, command="python -c 'import helper'")
        self.assertIn("Traceability", self.read("docs/04-qa-report.md"))

    # AC-16.4: outside a run nothing is watched
    def test_outside_a_run_nothing_is_kept_or_changed(self):
        h.cf(self.cwd, "end", "--status", "failed")
        hook(self.cwd, "PreToolUse")
        self.put("src/app.py", "anything")
        hook(self.cwd)
        self.assertEqual(self.read("src/app.py"), "anything")
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow", "integrity")))


class MutationSpotCheck(Run):
    """AC-16.5: QA's own mutation check lives across commands - sabotage, run
    the suite, restore - so exactly its recorded mutant is left in place."""
    CODE = "def check(a, b):\n    return a == b\n"

    def sabotaged(self):
        self.put("src/app.py", self.CODE)
        self.to_qa()
        hook(self.cwd, "PreToolUse")                       # the accepted bytes
        h.mutate(self.cwd, "sabotage", "--seed", "1")
        self.assertNotEqual(self.read("src/app.py"), self.CODE)
        return self.read("src/app.py")

    def test_the_mutant_survives_every_checkpoint(self):
        mutant = self.sabotaged()
        hook(self.cwd, command="python mutate.py sabotage")
        hook(self.cwd, command="python -m unittest")
        self.assertEqual(self.read("src/app.py"), mutant)
        self.assertEqual(self.blocked(), [])

    def test_restoring_it_is_accepted(self):
        self.sabotaged()
        hook(self.cwd)
        h.mutate(self.cwd, "restore")
        hook(self.cwd)
        self.assertEqual(self.read("src/app.py").replace("\r\n", "\n"), self.CODE)
        self.assertEqual(self.blocked(), [])

    def test_anything_beyond_the_recorded_line_is_undone(self):
        mutant = self.sabotaged()
        self.put("src/app.py", mutant + "import os\nos.remove('x')\n")
        hook(self.cwd)
        self.assertEqual(self.read("src/app.py"), self.CODE)
        self.assertEqual(len(self.blocked()), 1)

    def test_a_forged_record_excuses_nothing(self):
        self.put("src/app.py", self.CODE)
        self.to_qa()
        hook(self.cwd, "PreToolUse")
        self.put(".crunchflow/backups/fake.bak", "def check(a, b):\n    return 1\n")
        self.put(".crunchflow/mutation.json", json.dumps({
            "file": "src/app.py", "backup": ".crunchflow/backups/fake.bak", "line": 2,
            "original": "    return 1", "mutated": "    return 2", "applied": True}))
        self.put("src/app.py", "def check(a, b):\n    return 2\n")
        hook(self.cwd)
        self.assertEqual(self.read("src/app.py"), self.CODE)


class Wiring(unittest.TestCase):
    def test_the_hook_runs_at_every_checkpoint(self):
        with open(os.path.join(h.ROOT, "hooks", "hooks.json"), encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]

        def runs(event, matcher=None):
            return any("integrity.py" in hk["command"]
                       for group in hooks.get(event, [])
                       if matcher is None or group.get("matcher") == matcher
                       for hk in group["hooks"])
        self.assertTrue(runs("PostToolUse", "Bash|PowerShell"))
        self.assertTrue(runs("PostToolUseFailure", "Bash|PowerShell"))
        self.assertTrue(runs("SubagentStop"))
        # before a call: inside the gate, which every file-changing tool reaches
        with open(os.path.join(h.ROOT, "hooks", "gate.py"), encoding="utf-8") as f:
            self.assertIn("integrity_checkpoint(cwd, state)", f.read())

    def test_a_missing_interpreter_never_blocks_a_tool_call(self):
        with open(os.path.join(h.ROOT, "hooks", "hooks.json"), encoding="utf-8") as f:
            text = f.read()
        for line in text.splitlines():
            if "integrity.py" in line:
                self.assertTrue(line.rstrip().rstrip('"').endswith("exit 0"), line)


if __name__ == "__main__":
    unittest.main()
