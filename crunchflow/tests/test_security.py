"""IMP-11 - security and privacy, written down and measured.

A product that holds accounts, credentials or personal data used to get the
same spec shape as a to-do list: nothing asked how a password is stored or
whether a secret ships. Now:

- the lint requires a `## Security & privacy` section, with at least one
  acceptance criterion in it, whenever the brief describes accounts,
  credentials or personal data - and a brief that does not lints as before;
- `- Audit: <cmd>` lines under How to run (a dependency audit, a secret scan)
  are approved with boot and test, run by `cf_verify.py run`, recorded as
  AUDIT_RUN with their logs, and release needs each to pass on the current
  code. The receipt carries them and re-hashes their logs.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))
import helpers as h  # noqa: E402
import cf_common as common  # noqa: E402
import cf_verify  # noqa: E402
from test_spec_lint import SPEC  # noqa: E402

VERIFY = os.path.join(h.ROOT, "scripts", "cf_verify.py")

ACCOUNT_BRIEF = """# Brief: item store

## Users
People log in with an email address and a password, and see only their own items.

## Functional requirements
1. **FR-1:** POST /items stores an item and returns 201 with its id.
2. **FR-2:** GET /items lists items, newest first.

## Non-goals
- No payments.
"""

PLAIN_BRIEF = """# Brief: item store

## Users
A single person on their own machine, with no
account, server or setup.

## Functional requirements
1. **FR-1:** POST /items stores an item and returns 201 with its id.
2. **FR-2:** GET /items lists items, newest first.

## Non-goals
- User accounts, log-in or authentication.
"""

SECURITY_SECTION = """
## Security & privacy
- AC-1.3: A password is stored only as a salted hash; the plaintext appears nowhere on disk.
- AC-2.3: GET /items never returns another user's items (404 for them).
"""

SECURE_SPEC = SPEC.replace("\n## Non-goals", SECURITY_SECTION + "\n## Non-goals", 1)


def verify(cwd, *args):
    return subprocess.run([sys.executable, VERIFY] + list(args), cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", timeout=300)


class Docs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def write(self, brief, spec):
        h.write_doc(self.cwd, "docs/01-brief.md", brief)
        h.write_doc(self.cwd, "docs/02-spec.md", spec)


class LintTest(Docs):
    # --- AC: accounts and no section -> lint failure ------------------------

    def test_accounts_without_a_security_section_fail_the_lint(self):
        self.write(ACCOUNT_BRIEF, SPEC)
        report = h.lint_json(self.cwd)
        self.assertEqual(report["security"]["status"], "fail")
        self.assertIn("no `## Security & privacy` section", report["security"]["detail"])
        self.assertIn("password", report["security"]["detail"])
        result = h.lint(self.cwd)
        self.assertEqual(result.returncode, 1)
        self.assertIn("SECURITY: FAIL", result.stdout)

    def test_a_section_with_no_criterion_fails(self):
        self.write(ACCOUNT_BRIEF, SPEC.replace(
            "\n## Non-goals", "\n## Security & privacy\nWe take security seriously.\n"
            "\n## Non-goals", 1))
        report = h.lint_json(self.cwd)
        self.assertEqual(report["security"]["status"], "fail")
        self.assertIn("has no acceptance criterion", report["security"]["detail"])

    def test_a_section_with_criteria_passes(self):
        self.write(ACCOUNT_BRIEF, SECURE_SPEC)
        report = h.lint_json(self.cwd)
        self.assertEqual(report["security"]["status"], "pass", report["security"])
        self.assertEqual(report["security"]["criteria"], ["AC-1.3", "AC-2.3"])
        self.assertEqual(h.lint(self.cwd).returncode, 0)
        self.assertIn("SECURITY: PASS", h.lint(self.cwd).stdout)

    def test_an_invented_criterion_scheme_is_named_not_accepted(self):
        """imp11-e2e: the Judge wrote AC-S1..AC-S5, which nothing reads, traces
        or tests. The failure says so, and says what to write instead."""
        self.write(ACCOUNT_BRIEF, SPEC.replace(
            "\n## Non-goals", "\n## Security & privacy\n- AC-S1: passwords are hashed.\n"
            "- AC-S2: no plaintext in logs.\n\n## Non-goals", 1))
        detail = h.lint_json(self.cwd)["security"]["detail"]
        self.assertIn("AC-S1, AC-S2 are not criterion IDs the pipeline reads", detail)
        self.assertIn("(AC-n.m)", detail)

    def test_it_is_not_a_spec_score_point(self):
        self.write(ACCOUNT_BRIEF, SPEC)
        report = h.lint_json(self.cwd)
        self.assertEqual((report["measured_score"], report["measured_max"]), (6, 6))

    # --- AC: other specs are unchanged ----------------------------------------

    def test_a_brief_without_accounts_or_personal_data_is_not_asked(self):
        self.write(PLAIN_BRIEF, SPEC)
        report = h.lint_json(self.cwd)
        self.assertEqual(report["security"]["status"], "n/a")
        result = h.lint(self.cwd)
        self.assertNotIn("SECURITY", result.stdout)
        self.assertEqual(result.returncode, 0)


class DetectionTest(unittest.TestCase):
    def test_what_counts(self):
        for text, terms in (
                ("People log in with a password.", ["log in", "password"]),
                ("Each user account has an email address.", ["email address", "user account"]),
                ("Store a phone number and date of birth.", ["date of birth", "phone number"]),
                ("Customers pay by credit card.", ["credit card"]),
                ("Users sign up, then sign in.", ["sign in", "sign up"]),
                # imp11-e2e: the brief the lint first missed
                ("store and look up their personal contacts (name, phone, email)",
                 ["email", "personal contacts", "phone"])):
            with self.subTest(text):
                self.assertEqual(common.sensitive_terms(text), terms)

    def test_what_does_not(self):
        for text in ("We take the cost into account.",
                     "Delayed on account of rain.",
                     "Out of scope: accounts, sync and reminders.",
                     "A single person, with no\naccount, server or setup.",
                     "# Brief\n## Non-goals\n- Passwords and log-in.\n",
                     "Add, list, complete and delete tasks."):
            with self.subTest(text):
                self.assertEqual(common.sensitive_terms(text), [])

    def test_a_negation_ends_with_its_sentence(self):
        self.assertEqual(common.sensitive_terms("No sync is needed. Users log in."),
                         ["log in"])

    def test_the_section_s_criteria_are_read_to_the_next_heading_of_its_level(self):
        present, ids = common.security_section(
            "## Security & privacy\n- AC-3.1 x\n### Detail\n- AC-N1.1 y\n## Next\n- AC-4.1 z\n")
        self.assertTrue(present)
        self.assertEqual(ids, ["AC-3.1", "AC-N1.1"])

    def test_security_and_privacy_heading_variants(self):
        for heading in ("## Security & privacy", "## Security and Privacy",
                        "### Security / privacy"):
            with self.subTest(heading):
                self.assertTrue(common.security_section(heading + "\n- AC-1.1 x\n")[0])


class AuditCommandTest(Docs):
    def spec_with(self, *lines):
        return SPEC.replace("- Tests: `python -m unittest discover -s tests`",
                            "- Tests: `python -m unittest discover -s tests`\n"
                            + "\n".join(lines))

    def test_audit_lines_are_extracted_in_order(self):
        self.write(PLAIN_BRIEF, self.spec_with("- Audit: `python tests/scan.py`",
                                               "- Secret scan: `python tests/secrets.py`"))
        commands = common.extract_run_commands(self.cwd)
        self.assertEqual(commands["audit-1"], "python tests/scan.py")
        self.assertEqual(commands["audit-2"], "python tests/secrets.py")
        self.assertEqual(commands["boot"], "python src/app.py")
        self.assertEqual(commands["test"], "python -m unittest discover -s tests")
        self.assertEqual(common.audit_keys(commands), ["audit-1", "audit-2"])

    def test_a_spec_without_audits_extracts_what_it_always_did(self):
        self.write(PLAIN_BRIEF, SPEC)
        self.assertEqual(sorted(common.extract_run_commands(self.cwd)), ["boot", "test"])


SCAN = ("import os, sys\n"
        "for root, _, files in os.walk('src'):\n"
        "    for name in files:\n"
        "        if 'SECRET_KEY =' in open(os.path.join(root, name)).read():\n"
        "            print('secret found in', name); sys.exit(1)\n"
        "print('no secrets')\n")
APP = "def same(a, b):\n    return a == b\n"
TEST = ("import unittest\nimport sys, os\n"
        "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))\n"
        "from app import same\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_equal(self):\n        self.assertTrue(same(1, 1))\n")
AUDIT_SPEC = h.SPEC_BODY.replace(
    "- Tests: `python -m unittest discover -s tests`",
    "- Tests: `python -m unittest discover -s tests`\n- Audit: `python tests/scan.py`")


class MeasuredAuditTest(unittest.TestCase):
    """The approved audit runs and is recorded; release needs it to pass."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "imp11", "--quick")
        h.walk_to_awaiting_approval(self.cwd)
        h.write_doc(self.cwd, "docs/02-spec.md", AUDIT_SPEC)
        self.put("tests/scan.py", SCAN)
        self.approval = h.cf(self.cwd, "approve")
        self.put("src/app.py", APP)
        self.put("tests/test_app.py", TEST)
        h.write_doc(self.cwd, "docs/03-tasks.md", "# Tasks\n")
        h.cf(self.cwd, "set-stage", "qa", "--force")
        h.write_doc(self.cwd, "docs/04-qa-report.md", "# QA\nVERDICT: PASS\n")

    def put(self, rel, text):
        path = os.path.join(self.cwd, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def state(self):
        return h.read_state(self.cwd)

    def test_approval_authorises_and_shows_the_audit(self):
        self.assertEqual(self.state()["approved_commands"]["audit-1"], "python tests/scan.py")
        self.assertIn("audit-1:", self.approval.stdout)
        self.assertIn("python tests/scan.py", h.cf(self.cwd, "commands").stdout)

    # --- AC: approved audit commands run and are recorded -------------------

    def test_run_runs_the_audit_and_records_it(self):
        r = verify(self.cwd, "run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("AUDIT audit-1: PASS", r.stdout)
        audit = self.state()["evidence"]["audit_runs"][-1]
        self.assertEqual(audit["command_key"], "audit-1")
        self.assertEqual(audit["approved_command"], "python tests/scan.py")
        self.assertEqual(audit["exit_code"], 0)
        with open(os.path.join(self.cwd, *audit["log"].split("/")), encoding="utf-8") as f:
            self.assertIn("no secrets", f.read())
        entry = [e for e in h.audit_entries(self.cwd) if e["event"] == "AUDIT_RUN"][-1]
        self.assertIn("audit-1: PASS", entry["detail"])
        self.assertIn(audit["log_sha256"], entry["detail"])

    def test_a_passing_audit_lets_the_release_through(self):
        verify(self.cwd, "run")
        r = h.cf(self.cwd, "set-stage", "release", check=False)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_failing_audit_is_recorded_and_blocks_the_release(self):
        self.put("src/config.py", "SECRET_KEY = 'hunter2'\n")
        r = verify(self.cwd, "run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("MEASURED: PASS", r.stdout)          # the tests still pass
        self.assertIn("AUDIT audit-1: FAIL", r.stdout)
        r = h.cf(self.cwd, "set-stage", "release", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("approved audit-1 command failed", r.stderr)

    def test_an_audit_that_never_ran_blocks_the_release(self):
        verify(self.cwd, "run")
        state = self.state()
        state["evidence"].pop("audit_runs")
        self.assertIn("has not been run", cf_verify.release_problem(state, self.cwd))

    def test_code_changed_after_the_audit_blocks_the_release(self):
        verify(self.cwd, "run")
        state = self.state()
        current = common.code_fingerprint(cwd=self.cwd)
        state["evidence"]["audit_runs"][-1]["code_fingerprint"] = "stale"
        self.assertIn("changed after audit-1 last ran",
                      cf_verify.audit_problem(state, current, self.cwd))

    def test_the_receipt_carries_the_audit_and_rehashes_its_log(self):
        verify(self.cwd, "run")
        h.cf(self.cwd, "set-stage", "release")
        h.cf(self.cwd, "end", "--status", "done")
        with open(os.path.join(self.cwd, ".crunchflow", "receipt.json"), encoding="utf-8") as f:
            receipt = json.load(f)
        self.assertEqual(receipt["evidence"]["audits"]["audit-1"]["exit_code"], 0)
        checked = h.cf(self.cwd, "verify-receipt", check=False)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("audit-1: PASS", checked.stdout)
        log = receipt["evidence"]["audits"]["audit-1"]["log"]
        with open(os.path.join(self.cwd, *log.split("/")), "a", encoding="utf-8") as f:
            f.write("edited\n")
        self.assertNotEqual(h.cf(self.cwd, "verify-receipt", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
