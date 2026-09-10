"""Configurable code/test roots — the gate governing a layout that is not src/.

Before this, the gate hardcoded src/ + tests/ + docs/. On a Java, Node or
monorepo layout it did not govern less loudly — it governed *nothing*, and
said nothing about it. These tests drive the real gate against real layouts.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import (bash_gate, cf, decision, events, gate, read_state,
                     write_doc, write_spec)

JAVA_SPEC = "\n".join(
    ["# Spec: thing", "SPEC SCORE: 9/10"]
    + ["- AC-1.%d: something measurable" % i for i in range(1, 12)]
    + ["## How to run", "- Boot: `mvn spring-boot:run`", "- Tests: `mvn test`"]) + "\n"


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def path(self, rel):
        return os.path.join(self.cwd, rel.replace("/", os.sep))

    def config(self):
        with open(os.path.join(self.cwd, ".crunchflow", "config.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    # -- writing the config --------------------------------------------------

    def test_default_layout_needs_no_config_file(self):
        out = cf(self.cwd, "config").stdout
        self.assertIn("src", out)
        self.assertIn("defaults", out)
        self.assertFalse(os.path.exists(
            os.path.join(self.cwd, ".crunchflow", "config.json")))

    def test_preset_writes_the_layout(self):
        cf(self.cwd, "config", "--preset", "java")
        self.assertEqual(self.config()["code_roots"],
                         ["src/main/java", "src/main/resources"])
        self.assertEqual(self.config()["test_roots"], ["src/test/java"])

    def test_detect_reads_the_project_for_a_marker(self):
        write_doc(self.cwd, "sub/package.json", "{}")   # not a marker at the root
        r = cf(self.cwd, "config", "--detect", check=False)
        self.assertNotEqual(r.returncode, 0)
        write_doc(self.cwd, "go.mod", "module x\n")
        out = cf(self.cwd, "config", "--detect").stdout
        self.assertIn("detected go", out)
        self.assertEqual(self.config()["code_roots"], ["cmd", "internal", "pkg"])

    def test_explicit_roots_win_over_a_preset(self):
        cf(self.cwd, "config", "--preset", "node", "--code-roots", "packages/api/src")
        self.assertEqual(self.config()["code_roots"], ["packages/api/src"])
        self.assertEqual(self.config()["test_roots"], ["tests", "__tests__"])

    def test_the_layout_cannot_change_mid_run(self):
        """The boundary a build is held to must not move under it."""
        cf(self.cwd, "init", "--idea", "x")
        r = cf(self.cwd, "config", "--preset", "java", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("pipeline is active", r.stderr)
        cf(self.cwd, "config", "--preset", "java", "--force")
        self.assertIn("CONFIG_SET", events(self.cwd))

    def test_the_run_records_the_layout_it_was_governed_under(self):
        cf(self.cwd, "config", "--preset", "go")
        cf(self.cwd, "init", "--idea", "x")
        self.assertEqual(read_state(self.cwd)["config"]["code_roots"],
                         ["cmd", "internal", "pkg"])

    # -- the gate governing a Java layout ------------------------------------

    def java_project(self):
        cf(self.cwd, "config", "--preset", "java")
        cf(self.cwd, "init", "--idea", "expense service")
        write_spec(self.cwd, JAVA_SPEC)
        cf(self.cwd, "set-stage", "awaiting_approval", "--force")
        cf(self.cwd, "approve")

    def test_java_code_is_locked_before_approval(self):
        cf(self.cwd, "config", "--preset", "java")
        cf(self.cwd, "init", "--idea", "x")
        r = gate(self.cwd, self.path("src/main/java/App.java"))
        self.assertEqual(decision(r), "deny")
        self.assertIn("No approved spec", r.stdout)

    def test_src_alone_is_not_code_under_a_java_layout(self):
        """src/ is a container there, not a code root: the gate must not
        invent governance the config did not ask for."""
        cf(self.cwd, "config", "--preset", "java")
        cf(self.cwd, "init", "--idea", "x")
        self.assertEqual(decision(gate(self.cwd, self.path("src/README.md"))), "allow")

    def test_scope_guard_applies_to_nested_java_paths(self):
        self.java_project()
        cf(self.cwd, "set-stage", "developer", "--force")
        cf(self.cwd, "start-task", "--id", "T1", "--title", "t",
           "--files", "src/main/java/App.java,src/test/java/AppTest.java")
        self.assertEqual(
            decision(gate(self.cwd, self.path("src/main/java/App.java"))), "allow")
        r = gate(self.cwd, self.path("src/main/java/Other.java"))
        self.assertEqual(decision(r), "deny")
        self.assertIn("not in task T1", r.stdout)

    def test_longest_prefix_decides_code_versus_tests(self):
        """src/main/java is code and src/test/java is tests, both under src/."""
        self.java_project()
        cf(self.cwd, "set-stage", "qa", "--force")
        self.assertEqual(
            decision(gate(self.cwd, self.path("src/main/java/App.java"))), "deny",
            "QA must not write code")
        self.assertEqual(
            decision(gate(self.cwd, self.path("src/test/java/AppTest.java"))), "deny",
            "QA must not write the developer's tests")
        self.assertEqual(
            decision(gate(self.cwd, self.path("src/test/java/qa/AcTest.java"))), "allow",
            "QA writes its own tests in the configured QA root")

    def test_bash_writes_follow_the_configured_roots(self):
        self.java_project()
        cf(self.cwd, "set-stage", "qa", "--force")
        r = bash_gate(self.cwd, "echo fixed > src/main/java/App.java")
        self.assertEqual(decision(r), "deny")
        self.assertEqual(decision(bash_gate(self.cwd, "echo x > notes.txt")), "allow")

    def test_a_configured_docs_root_moves_the_frozen_spec(self):
        cf(self.cwd, "config", "--code-roots", "app", "--test-roots", "spec",
           "--qa-test-root", "spec/qa", "--docs-root", "plan")
        cf(self.cwd, "init", "--idea", "x")
        write_spec(self.cwd, JAVA_SPEC)                      # docs/02-spec.md
        write_doc(self.cwd, "plan/02-spec.md", JAVA_SPEC)    # the configured one
        cf(self.cwd, "set-stage", "awaiting_approval", "--force")
        cf(self.cwd, "approve")
        self.assertEqual(read_state(self.cwd)["approved_commands"]["test"], "mvn test")
        self.assertEqual(decision(gate(self.cwd, self.path("plan/02-spec.md"))), "deny")
        self.assertEqual(decision(gate(self.cwd, self.path("docs/02-spec.md"))), "allow",
                         "an unconfigured docs/ is just an ordinary directory")

    def test_a_malformed_config_falls_back_to_the_defaults(self):
        """A broken config must not silently un-govern the project."""
        os.makedirs(os.path.join(self.cwd, ".crunchflow"), exist_ok=True)
        with open(os.path.join(self.cwd, ".crunchflow", "config.json"),
                  "w", encoding="utf-8") as f:
            f.write("{not json at all")
        cf(self.cwd, "init", "--idea", "x")
        self.assertEqual(decision(gate(self.cwd, self.path("src/app.py"))), "deny")


if __name__ == "__main__":
    unittest.main()
