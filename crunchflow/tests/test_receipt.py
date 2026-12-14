"""The run receipt - what was approved, what was allowed, and the trail it
happened in, bound into one file a reviewer can check.

The receipt commits to the trail (its head and entry count), and the trail
commits to the receipt (RECEIPT_ISSUED carries its sha256). These tests hold
both directions, the content a reviewer relies on (spec hash, scopes, gate
counts), and the labelling: QA's verdict is reported, never measured. They
also pin the stated limit - a consistent regeneration is not detectable
without a signature - so it cannot quietly turn into a claim.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_common as common  # noqa: E402
import cf_receipt  # noqa: E402

RECEIPT = os.path.join(".crunchflow", "receipt.json")
TRAIL = os.path.join(".crunchflow", "audit.jsonl")


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.receipt_file = os.path.join(self.cwd, RECEIPT)
        self.trail = os.path.join(self.cwd, TRAIL)

    # --- helpers ------------------------------------------------------------

    def path(self, rel):
        return os.path.join(self.cwd, *rel.split("/"))

    def finished_pipeline(self):
        """Approved spec, two tasks (one with a grant), a denial, a verdict."""
        h.cf(self.cwd, "init", "--idea", "expense tracker")
        h.write_spec(self.cwd)
        h.cf(self.cwd, "set-stage", "awaiting_approval", "--force")
        h.cf(self.cwd, "approve")
        h.cf(self.cwd, "set-stage", "developer", "--force")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "skeleton",
             "--files", "src/app.py,tests/test_app.py")
        h.gate(self.cwd, self.path("src/other.py"))                    # BLOCKED
        h.cf(self.cwd, "request-file", "src/util.py", "--reason", "shared helper")
        h.cf(self.cwd, "complete-task", "--unproven", "fixture: no code runs here")
        h.cf(self.cwd, "start-task", "--id", "T2", "--title", "totals",
             "--files", "src/totals.py")
        h.cf(self.cwd, "complete-task", "--unproven", "fixture: no code runs here")
        h.cf(self.cwd, "log", "qa", "VERDICT", "--detail", "PASS - 7 passed, mutation caught")
        return h.cf(self.cwd, "end", "--status", "done")

    def receipt(self):
        with open(self.receipt_file, encoding="utf-8") as f:
            return json.load(f)

    def verify(self, *args):
        return h.cf(self.cwd, "verify-receipt", *args, check=False)

    def lines(self):
        return cf_receipt.nonblank_lines(self.trail)

    def write_lines(self, lines):
        with open(self.trail, "wb") as f:
            f.write(b"".join(ln + b"\n" for ln in lines))

    # --- issue --------------------------------------------------------------

    def test_ending_a_pipeline_issues_a_receipt_that_checks_out(self):
        r = self.finished_pipeline()
        self.assertIn("receipt: .crunchflow/receipt.json", r.stdout)
        v = self.verify()
        self.assertEqual(v.returncode, 0, v.stdout + v.stderr)
        self.assertIn("receipt checks out", v.stdout)
        self.assertIn("Not a signature", v.stdout)

    def test_the_receipt_carries_what_a_reviewer_checks_code_against(self):
        self.finished_pipeline()
        rec = self.receipt()
        self.assertEqual(rec["schema"], cf_receipt.SCHEMA)
        self.assertEqual(rec["kind"], "pipeline")
        self.assertEqual(rec["spec"]["sha256"], common.spec_sha256(self.cwd))
        self.assertTrue(rec["spec"]["matches_at_issue"])
        self.assertIn("test", rec["approved_commands"])
        tasks = {t["id"]: t for t in rec["tasks"]}
        self.assertEqual(tasks["T1"]["allowed_files"],
                         ["src/app.py", "tests/test_app.py", "src/util.py"])
        self.assertEqual(tasks["T1"]["grants_used"], 1)
        self.assertEqual(tasks["T2"]["allowed_files"], ["src/totals.py"])
        self.assertEqual(rec["gate"]["BLOCKED"], 1)
        self.assertEqual(rec["gate"]["REQUEST_FILE"], 1)
        self.assertEqual(rec["layout"]["code_roots"], ["src"])
        self.assertEqual(rec["run"]["status"], "done")

    def test_qa_verdict_is_labelled_as_reported_not_measured(self):
        self.finished_pipeline()
        qa = self.receipt()["qa"]
        self.assertEqual(qa["verdict"], "PASS")
        self.assertIn("QA's report", qa["source"])
        self.assertIn("reported, not measured", self.verify().stdout)

    def test_qa_verdict_falls_back_to_the_report_and_says_so(self):
        h.cf(self.cwd, "init", "--idea", "x")
        h.write_doc(self.cwd, "docs/04-qa-report.md", "# QA Report\nVERDICT: FAIL\n")
        h.cf(self.cwd, "end", "--status", "failed")
        qa = self.receipt()["qa"]
        self.assertEqual(qa["verdict"], "FAIL")
        self.assertIn("docs/04-qa-report.md", qa["source"])

    def test_no_verdict_anywhere_is_recorded_as_not_recorded(self):
        h.cf(self.cwd, "init", "--idea", "x")
        h.cf(self.cwd, "end", "--status", "failed")
        self.assertEqual(self.receipt()["qa"],
                         {"verdict": None, "detail": None, "source": "not recorded",
                          "heal_loops": 0})

    def test_the_receipt_commits_to_the_trail_including_the_closing_entry(self):
        self.finished_pipeline()
        rec, lines = self.receipt(), self.lines()
        head_line = lines[rec["trail"]["entries"] - 1]
        self.assertEqual(common.line_hash(head_line), rec["trail"]["head"])
        self.assertEqual(json.loads(head_line)["event"], "PIPELINE_ENDED")

    def test_the_trail_commits_to_the_receipt(self):
        self.finished_pipeline()
        last = json.loads(self.lines()[-1])
        self.assertEqual(last["event"], "RECEIPT_ISSUED")
        self.assertIn("sha256=" + cf_receipt.receipt_sha(self.receipt()), last["detail"])

    def test_a_governed_session_gets_a_receipt_of_its_scope(self):
        h.cf(self.cwd, "govern", "--intent", "rate limit", "--scope", "src/api")
        h.gate(self.cwd, self.path("src/db/x.py"))                     # BLOCKED
        r = h.cf(self.cwd, "govern-end")
        self.assertIn("receipt:", r.stdout)
        rec = self.receipt()
        self.assertEqual(rec["kind"], "session")
        self.assertEqual(rec["scope"], {"unrestricted": False, "paths": ["src/api"],
                                        "grants_used": 0})
        self.assertNotIn("spec", rec)
        self.assertEqual(rec["gate"]["BLOCKED"], 1)
        self.assertEqual(self.verify().returncode, 0)

    def test_an_unrestricted_session_says_so(self):
        h.cf(self.cwd, "govern", "--intent", "explore")
        h.cf(self.cwd, "govern-end")
        self.assertTrue(self.receipt()["scope"]["unrestricted"])
        self.assertIn("unrestricted", self.verify().stdout)

    def test_the_receipt_file_is_lf_and_stable(self):
        self.finished_pipeline()
        with open(self.receipt_file, "rb") as f:
            data = f.read()
        self.assertNotIn(b"\r", data)
        self.assertEqual(data, cf_receipt.render(json.loads(data.decode("utf-8"))))

    def test_reissuing_supersedes_and_both_are_recorded(self):
        self.finished_pipeline()
        first = self.receipt()
        h.cf(self.cwd, "receipt")
        self.assertNotEqual(first["trail"]["head"], self.receipt()["trail"]["head"])
        self.assertEqual(self.verify().returncode, 0)
        issued = [ln for ln in self.lines() if b'"RECEIPT_ISSUED"' in ln]
        self.assertEqual(len(issued), 2)

    # --- tampering ----------------------------------------------------------

    def test_an_edited_receipt_is_caught(self):
        self.finished_pipeline()
        rec = self.receipt()
        rec["tasks"][0]["allowed_files"].append("src/everything.py")
        with open(self.receipt_file, "w", encoding="utf-8") as f:
            json.dump(rec, f)
        v = self.verify()
        self.assertEqual(v.returncode, 1)
        self.assertIn("receipt was edited", v.stderr)

    def test_a_reformatted_receipt_still_checks(self):
        """What is bound is what it says, not how it was laid out."""
        self.finished_pipeline()
        rec = self.receipt()
        with open(self.receipt_file, "w", encoding="utf-8", newline="\r\n") as f:
            json.dump(rec, f, indent=4)
        self.assertEqual(self.verify().returncode, 0)

    def test_a_trail_cut_back_below_the_receipt_is_caught(self):
        """The gap step 1 left open: a chain cannot see its own end cut off.
        A receipt holding the head can."""
        self.finished_pipeline()
        keep = self.receipt()["trail"]["entries"] - 3
        self.write_lines(self.lines()[:keep])
        self.assertEqual(h.cf(self.cwd, "verify-trail", check=False).returncode, 0,
                         "the chain alone passes - which is the point")
        v = self.verify()
        self.assertEqual(v.returncode, 1)
        self.assertIn("removed from the end", v.stderr)

    def test_a_dropped_issue_entry_is_caught(self):
        self.finished_pipeline()
        self.write_lines(self.lines()[:-1])        # cut RECEIPT_ISSUED only
        v = self.verify()
        self.assertEqual(v.returncode, 1)
        self.assertIn("never issued", v.stderr)

    def test_an_edited_trail_entry_is_caught(self):
        self.finished_pipeline()
        lines = self.lines()
        i = next(n for n, ln in enumerate(lines) if b'"BLOCKED"' in ln)
        lines[i] = lines[i].replace(b"BLOCKED", b"ALLOWED")
        self.write_lines(lines)
        self.assertEqual(self.verify().returncode, 1)

    def test_a_spec_changed_after_the_run_is_caught(self):
        self.finished_pipeline()
        h.write_spec(self.cwd, h.TAMPERED_SPEC)
        v = self.verify()
        self.assertEqual(v.returncode, 1)
        self.assertIn("no longer matches the approved sha256", v.stderr)

    def test_a_consistent_regeneration_is_the_stated_limit(self):
        """Rewrite history, then issue a fresh receipt over it: everything
        agrees. Only a receipt held elsewhere - or a signature - catches this,
        and verify-receipt says as much on every pass."""
        self.finished_pipeline()
        lines = self.lines()
        i = next(n for n, ln in enumerate(lines) if b'"BLOCKED"' in ln)
        del lines[i:]
        self.write_lines(lines)
        h.cf(self.cwd, "receipt")
        v = self.verify()
        self.assertEqual(v.returncode, 0)
        self.assertIn("Not a signature", v.stdout)

    def test_a_receipt_held_elsewhere_catches_that_regeneration(self):
        self.finished_pipeline()
        held = os.path.join(self.cwd, "held-receipt.json")
        with open(self.receipt_file, "rb") as src, open(held, "wb") as dst:
            dst.write(src.read())
        lines = self.lines()
        i = next(n for n, ln in enumerate(lines) if b'"BLOCKED"' in ln)
        del lines[i:]
        self.write_lines(lines)
        h.cf(self.cwd, "receipt")
        v = self.verify("--file", held)
        self.assertEqual(v.returncode, 1)

    # --- edges --------------------------------------------------------------

    def test_no_receipt_is_not_a_pass(self):
        h.cf(self.cwd, "init", "--idea", "x")
        v = self.verify()
        self.assertEqual(v.returncode, 1)
        self.assertIn("no receipt", v.stderr)

    def test_reset_archives_the_receipt_beside_its_trail_and_it_still_checks(self):
        self.finished_pipeline()
        h.cf(self.cwd, "reset")
        archive = os.path.join(self.cwd, ".crunchflow", "archive")
        names = os.listdir(archive)
        receipt = [n for n in names if n.endswith("-receipt.json")]
        trail = [n for n in names if n.endswith("-audit.jsonl")]
        self.assertEqual(len(receipt), 1)
        self.assertEqual(receipt[0][:-len("-receipt.json")], trail[0][:-len("-audit.jsonl")])
        self.assertFalse(os.path.exists(self.receipt_file))
        v = self.verify("--file", os.path.join(archive, receipt[0]),
                        "--trail", os.path.join(archive, trail[0]))
        self.assertEqual(v.returncode, 0, v.stderr)

    def test_an_archived_receipt_is_not_listed_as_a_run(self):
        """`state-<stamp>-receipt.json` matches `state-*.json`; the storyboard's
        archive list must not show it as a second, empty run."""
        import cf_events
        self.finished_pipeline()
        h.cf(self.cwd, "reset")
        runs = cf_events.archives(self.cwd)
        self.assertEqual(len(runs), 1, runs)
        self.assertTrue(runs[0]["audit"])

    def test_verify_receipt_writes_nothing(self):
        self.finished_pipeline()
        state_dir = os.path.join(self.cwd, ".crunchflow")
        before = {n: os.path.getmtime(os.path.join(state_dir, n)) for n in os.listdir(state_dir)}
        self.verify()
        after = {n: os.path.getmtime(os.path.join(state_dir, n)) for n in os.listdir(state_dir)}
        self.assertEqual(before, after)

    def test_agents_cannot_write_the_receipt(self):
        """Rule 0 covers it, through the file tools and the shell."""
        self.finished_pipeline()
        self.assertEqual(h.decision(h.gate(self.cwd, self.receipt_file)), "deny")
        self.assertEqual(h.decision(h.bash_gate(
            self.cwd, "echo {} > .crunchflow/receipt.json")), "deny")


if __name__ == "__main__":
    unittest.main()
