"""The plugin manifests and hook wiring — the claims a broken release breaks.

The gate can be perfect and still never run. Nothing in the suite used to
check that it is actually wired to the tools it governs, or that the fallback
which makes it fail closed is present. These are cheap assertions about the
JSON that ships.
"""
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(ROOT)


def load(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return json.load(f)


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.hooks = load(ROOT, "hooks", "hooks.json")["hooks"]

    def test_gate_governs_the_write_tools_and_bash(self):
        matchers = [entry.get("matcher") for entry in self.hooks["PreToolUse"]]
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"):
            self.assertTrue(any(tool in (m or "") for m in matchers),
                            "%s is not governed by the gate" % tool)

    def test_every_pretooluse_hook_runs_the_gate(self):
        for entry in self.hooks["PreToolUse"]:
            for hook in entry["hooks"]:
                self.assertIn("hooks/gate.py", hook["command"], entry.get("matcher"))

    def test_pretooluse_fails_closed_when_no_interpreter_resolves(self):
        """python || python3 || py -3 can all fail. A non-zero exit would be a
        non-blocking error and the write would proceed ungoverned, so the
        chain ends in exit 2 - Claude Code's 'block this tool call'."""
        for entry in self.hooks["PreToolUse"]:
            for hook in entry["hooks"]:
                self.assertTrue(hook["command"].rstrip().endswith("|| exit 2"),
                                "%s can fail open" % entry.get("matcher"))

    def test_the_stop_hook_can_never_block_or_nag(self):
        for entry in self.hooks["Stop"]:
            for hook in entry["hooks"]:
                self.assertTrue(hook["command"].rstrip().endswith("|| exit 0"))
                self.assertIn("usage --from-hook", hook["command"])

    def test_plugin_and_marketplace_manifests_are_valid(self):
        plugin = load(ROOT, ".claude-plugin", "plugin.json")
        self.assertEqual(plugin["name"], "crunchflow")
        market = load(REPO, ".claude-plugin", "marketplace.json")
        names = [p["name"] for p in market["plugins"]]
        self.assertIn("crunchflow", names)

    def test_agents_that_must_not_write_code_have_no_write_path(self):
        """The governance story depends on tool lists as much as on the hook:
        an Analyst with Bash is an Analyst that can write src/."""
        expected = {
            "analyst.md": False, "architect.md": False, "judge.md": False,
            "planner.md": False, "developer.md": True, "qa.md": True,
            "release.md": True,
        }
        for name, may_shell in expected.items():
            path = os.path.join(ROOT, "agents", name)
            with open(path, encoding="utf-8") as f:
                line = next(ln for ln in f if ln.startswith("tools:"))
            self.assertEqual("Bash" in line, may_shell,
                             "%s Bash access changed: %s" % (name, line.strip()))

    def test_every_shipped_command_has_frontmatter(self):
        """A command with no description does not appear in the /-menu."""
        expected = {"crunch.md", "crunch-approve.md", "crunch-status.md",
                    "govern.md", "govern-end.md"}
        found = set(os.listdir(os.path.join(ROOT, "commands")))
        self.assertEqual(expected, found)
        for name in sorted(found):
            with open(os.path.join(ROOT, "commands", name), encoding="utf-8") as f:
                text = f.read()
            self.assertTrue(text.startswith("---"), name)
            self.assertIn("description:", text.split("---")[1], name)


if __name__ == "__main__":
    unittest.main()
