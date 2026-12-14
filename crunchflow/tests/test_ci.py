"""The CI check - a pull request held to the run that produced it.

cf_ci.py runs where the session cannot reach: on the pull request, against a
diff the CI runner computed. These tests pin what it fails on (a receipt that
does not check out, a governed file outside every recorded scope, governed
changes with no fresh receipt, an unfinished run, QA's own FAIL), what it
deliberately does not judge (paths outside every governed root - the gate
does not govern them either), and that it classifies paths exactly as the
gate does, nested layouts included.

The git wrapper is tested with a stubbed `git`: this suite never creates or
commits to a repository. The real `git diff` runs in the Action itself.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
sys.path.insert(0, os.path.join(h.ROOT, "hooks"))
import cf_ci  # noqa: E402

CI = os.path.join(h.ROOT, "scripts", "cf_ci.py")
REPO = os.path.dirname(h.ROOT)
RECEIPT = ".crunchflow/receipt.json"
TRAIL = ".crunchflow/audit.jsonl"


def ci(cwd, changed, env=None, project_dir=None, run_from=None):
    args = [sys.executable, CI, "check", "--changed-files", "-"]
    if project_dir:
        args += ["--project-dir", project_dir]
    full_env = dict(os.environ)
    full_env.pop("GITHUB_ACTIONS", None)
    full_env.pop("GITHUB_STEP_SUMMARY", None)
    full_env.update(env or {})
    return subprocess.run(args, cwd=run_from or cwd, input="\n".join(changed) + "\n",
                          capture_output=True, text=True, env=full_env)


class CiCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def path(self, rel):
        return os.path.join(self.cwd, *rel.split("/"))

    def finished_pipeline(self, verdict="PASS", status="done"):
        h.cf(self.cwd, "init", "--idea", "expense tracker")
        h.write_spec(self.cwd)
        h.cf(self.cwd, "set-stage", "awaiting_approval", "--force")
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "skeleton",
             "--files", "src/app.py,tests/test_app.py")
        h.cf(self.cwd, "complete-task", "--unproven", "fixture: no code runs here")
        h.cf(self.cwd, "log", "qa", "VERDICT", "--detail", "%s - checked" % verdict)
        h.cf(self.cwd, "end", "--status", status)

    # --- the verdict --------------------------------------------------------

    def test_a_diff_inside_the_receipts_scopes_passes(self):
        self.finished_pipeline()
        r = ci(self.cwd, ["src/app.py", "tests/test_app.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PASS", r.stdout)
        self.assertIn("2 governed file(s) in scope, 0 outside", r.stdout)

    def test_a_governed_file_outside_every_scope_fails_and_is_named(self):
        self.finished_pipeline()
        r = ci(self.cwd, ["src/app.py", "src/backdoor.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("out of scope: src/backdoor.py", r.stdout)

    def test_qa_may_write_its_own_root(self):
        self.finished_pipeline()
        r = ci(self.cwd, ["src/app.py", "tests/qa/test_contract.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_ungoverned_paths_are_listed_never_judged(self):
        self.finished_pipeline()
        r = ci(self.cwd, ["README.md", "docs/notes.md", ".github/workflows/ci.yml"])
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("3 ungoverned (not judged)", r.stdout)

    def test_governed_changes_need_a_fresh_receipt_in_the_diff(self):
        """An old receipt whose scopes happen to cover the files is not the run
        that wrote them."""
        self.finished_pipeline()
        r = ci(self.cwd, ["src/app.py"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not update .crunchflow/receipt.json", r.stdout)

    def test_no_receipt_and_governed_changes_fails(self):
        h.write_doc(self.cwd, "src/app.py", "x = 1\n")
        r = ci(self.cwd, ["src/app.py", "README.md"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("missing or unreadable", r.stdout)
        self.assertIn("out of scope: src/app.py", r.stdout)

    def test_no_receipt_and_only_ungoverned_changes_passes(self):
        r = ci(self.cwd, ["README.md"])
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_failed_run_fails(self):
        self.finished_pipeline(status="failed")
        r = ci(self.cwd, ["src/app.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("the run did not finish", r.stdout)

    def test_qa_reporting_fail_fails(self):
        self.finished_pipeline(verdict="FAIL")
        r = ci(self.cwd, ["src/app.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("QA's own report says FAIL", r.stdout)

    def test_a_tampered_receipt_fails(self):
        self.finished_pipeline()
        with open(self.path(RECEIPT), encoding="utf-8") as f:
            rec = json.load(f)
        rec["tasks"][0]["allowed_files"].append("src/backdoor.py")
        with open(self.path(RECEIPT), "w", encoding="utf-8") as f:
            json.dump(rec, f)
        r = ci(self.cwd, ["src/backdoor.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("receipt was edited", r.stdout)

    def test_a_spec_changed_after_the_run_fails(self):
        self.finished_pipeline()
        h.write_spec(self.cwd, h.TAMPERED_SPEC)
        r = ci(self.cwd, ["src/app.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("no longer matches the approved sha256", r.stdout)

    def test_a_spec_that_only_changed_line_endings_still_matches(self):
        """Approved on Windows with autocrlf, checked out LF on a Linux runner."""
        self.finished_pipeline()
        with open(self.path("docs/02-spec.md"), "rb") as f:
            raw = f.read()
        with open(self.path("docs/02-spec.md"), "wb") as f:
            f.write(raw.replace(b"\n", b"\r\n"))
        r = ci(self.cwd, ["src/app.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("once line endings are normalised", r.stdout)

    # --- sessions -----------------------------------------------------------

    def test_a_session_is_held_to_its_scope_prefixes(self):
        h.cf(self.cwd, "govern", "--intent", "rate limit", "--scope", "src/api")
        h.cf(self.cwd, "govern-end")
        ok = ci(self.cwd, ["src/api/limits.py", RECEIPT, TRAIL])
        self.assertEqual(ok.returncode, 0, ok.stdout)
        bad = ci(self.cwd, ["src/api/limits.py", "src/db/schema.py", RECEIPT, TRAIL])
        self.assertEqual(bad.returncode, 1)
        self.assertIn("out of scope: src/db/schema.py", bad.stdout)

    def test_an_open_session_fails(self):
        h.cf(self.cwd, "govern", "--intent", "x", "--scope", "src/api")
        h.cf(self.cwd, "receipt")
        r = ci(self.cwd, ["src/api/a.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("status is 'open'", r.stdout)

    def test_an_unrestricted_session_passes_but_says_so(self):
        h.cf(self.cwd, "govern", "--intent", "explore")
        h.cf(self.cwd, "govern-end")
        r = ci(self.cwd, ["src/anything.py", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("unrestricted", r.stdout)

    # --- classification matches the gate ------------------------------------

    def test_nested_java_layout_is_classified_like_the_gate(self):
        h.cf(self.cwd, "config", "--preset", "java")
        h.cf(self.cwd, "govern", "--intent", "x",
             "--scope", "src/main/java/app,src/test/java/app")
        h.cf(self.cwd, "govern-end")
        r = ci(self.cwd, ["src/main/java/app/A.java", "src/test/java/app/ATest.java",
                          "src/main/java/other/B.java", "src/build.gradle", RECEIPT, TRAIL])
        self.assertEqual(r.returncode, 1)
        self.assertIn("out of scope: src/main/java/other/B.java", r.stdout)
        self.assertNotIn("out of scope: src/build.gradle", r.stdout,
                         "plain src/ is a container in the java layout, not a code root")

    def test_classify_matches_the_gate_on_every_preset(self):
        import gate as gate_module   # noqa: E402  (hooks/ on path below)
        cases = ["src/a.py", "tests/t.py", "tests/qa/q.py", "src/main/java/A.java",
                 "src/test/java/T.java", "lib/x.js", "__tests__/x.js", "cmd/m.go",
                 "README.md", "docs/02-spec.md", "srcfoo/a.py"]
        for preset in ("python", "node", "java", "go"):
            with self.subTest(preset=preset):
                d = tempfile.mkdtemp(dir=self.cwd)
                h.cf(d, "config", "--preset", preset)
                gate_config = gate_module.load_config(d)
                with open(os.path.join(d, ".crunchflow", "config.json"), encoding="utf-8") as f:
                    layout = json.load(f)
                for path in cases:
                    self.assertEqual(cf_ci.classify(path, layout),
                                     gate_module.classify(gate_module.fold(path), gate_config),
                                     "%s under %s" % (path, preset))

    # --- plumbing -----------------------------------------------------------

    def test_project_dir_points_at_a_project_inside_the_repo(self):
        project = os.path.join(self.cwd, "services", "api")
        os.makedirs(project)
        h.cf(project, "govern", "--intent", "x", "--scope", "src/api")
        h.cf(project, "govern-end")
        r = ci(project, ["src/api/a.py", RECEIPT, TRAIL],
               project_dir=os.path.join("services", "api"), run_from=self.cwd)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_github_annotations_and_step_summary(self):
        self.finished_pipeline()
        summary = os.path.join(self.cwd, "summary.md")
        r = ci(self.cwd, ["src/backdoor.py", RECEIPT, TRAIL],
               env={"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": summary})
        self.assertIn("::error file=src/backdoor.py::", r.stdout)
        with open(summary, encoding="utf-8") as f:
            md = f.read()
        self.assertIn("FAIL", md)
        self.assertIn("`src/backdoor.py`", md)
        self.assertIn("not signed", md)

    def test_no_annotations_outside_actions(self):
        self.finished_pipeline()
        r = ci(self.cwd, ["src/backdoor.py", RECEIPT, TRAIL])
        self.assertNotIn("::error", r.stdout)

    def test_json_output_stays_pure_json_even_inside_actions(self):
        """Caught by CI itself: GITHUB_ACTIONS=true on the runner put ::error
        annotations after the JSON on stdout. A --json caller is a program."""
        self.finished_pipeline()
        summary = os.path.join(self.cwd, "summary.md")
        env = dict(os.environ, GITHUB_ACTIONS="true", GITHUB_STEP_SUMMARY=summary)
        r = subprocess.run([sys.executable, CI, "check", "--changed-files", "-", "--json"],
                           cwd=self.cwd, input="src/backdoor.py\n", capture_output=True,
                           text=True, env=env)
        result = json.loads(r.stdout)
        self.assertNotIn("::error", r.stdout)
        self.assertTrue(os.path.exists(summary), "the step summary is still written")
        self.assertEqual(result["out_of_scope"], ["src/backdoor.py"])
        self.assertEqual(result["receipt"]["kind"], "pipeline")

    # --- the git wrapper, with git stubbed ----------------------------------

    def test_git_diff_is_read_only_split_renames_and_nul_separated(self):
        done = subprocess.CompletedProcess([], 0, stdout=b"src/a.py\0src/old name.py\0", stderr=b"")
        with mock.patch.object(cf_ci.subprocess, "run", return_value=done) as run:
            files = cf_ci.git_changed_files("origin/main", "HEAD", "/proj")
        self.assertEqual(files, ["src/a.py", "src/old name.py"])
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[:4], ["git", "-C", "/proj", "diff"])
        for flag in ("--name-only", "--no-renames", "--relative", "-z", "origin/main...HEAD"):
            self.assertIn(flag, cmd)

    def test_a_git_failure_exits_2_not_1(self):
        failed = subprocess.CompletedProcess([], 128, stdout=b"",
                                             stderr=b"fatal: bad revision")
        with mock.patch.object(cf_ci.subprocess, "run", return_value=failed):
            with mock.patch("sys.stderr"):
                code = cf_ci.main(["check", "--base", "nope", "--project-dir", self.cwd])
        self.assertEqual(code, 2)


class CommitByDefaultTest(unittest.TestCase):
    """The evidence is committed; the working state is not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.ignore = os.path.join(self.cwd, ".crunchflow", ".gitignore")

    def test_init_writes_a_gitignore_that_keeps_the_evidence(self):
        h.cf(self.cwd, "init", "--idea", "x")
        with open(self.ignore, encoding="utf-8") as f:
            rules = [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
        self.assertEqual(rules[0], "*")
        for kept in ("!.gitignore", "!receipt.json", "!audit.jsonl", "!config.json",
                     "!evidence/", "!evidence/*"):
            self.assertIn(kept, rules)
        self.assertNotIn("!state.json", rules)

    def test_an_existing_gitignore_is_never_overwritten(self):
        os.makedirs(os.path.dirname(self.ignore))
        with open(self.ignore, "w", encoding="utf-8") as f:
            f.write("# ours\n*\n")
        h.cf(self.cwd, "init", "--idea", "x")
        with open(self.ignore, encoding="utf-8") as f:
            self.assertEqual(f.read(), "# ours\n*\n")

    def test_a_read_only_command_creates_nothing(self):
        h.cf(self.cwd, "show", check=False)
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow")))


class ActionWiringTest(unittest.TestCase):
    """action.yml is the only thing a project references; keep it honest."""

    def setUp(self):
        with open(os.path.join(REPO, "action.yml"), encoding="utf-8") as f:
            self.action = f.read()

    def test_the_action_runs_the_script_that_exists(self):
        self.assertIn("${{ github.action_path }}/crunchflow/scripts/cf_ci.py", self.action)
        self.assertTrue(os.path.isfile(CI))

    def test_inputs_reach_the_shell_through_env_never_inline(self):
        """`${{ inputs.x }}` inside `run:` is a script-injection vector."""
        run_block = self.action.split("run: |", 1)[1]
        self.assertNotIn("${{", run_block)


if __name__ == "__main__":
    unittest.main()
