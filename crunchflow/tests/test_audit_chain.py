"""The audit trail's hash chain - append-only made checkable.

"Append-only" used to be a convention: nothing stopped an edit to
audit.jsonl, and nothing would notice one. Every entry now carries `prev`, the
sha256 of the exact bytes of the line before it, so an entry that is edited,
inserted or deleted breaks the link of the entry after it, and `verify-trail`
names the line.

Two writers produce the chain: cf_state.py (through cf_common) and the gate,
which keeps its own copy of the appender on purpose. These tests hold both to
one format by interleaving them, and hold the lock to its job by racing
writers. What a chain cannot catch - entries cut off the end - is pinned down
too, so that the limit stays stated rather than forgotten.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_common as common  # noqa: E402

TRAIL = os.path.join(".crunchflow", "audit.jsonl")


class AuditChainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.trail = os.path.join(self.cwd, TRAIL)

    # --- helpers ------------------------------------------------------------

    def run_mixed(self):
        """A short run with entries from both writers, interleaved."""
        h.cf(self.cwd, "init", "--idea", "x")
        h.gate(self.cwd, os.path.join(self.cwd, "src", "app.py"))   # BLOCKED
        h.cf(self.cwd, "set-stage", "analyst")
        h.bash_gate(self.cwd, "echo hi > src/app.py")               # BLOCKED
        h.cf(self.cwd, "log", "tester", "NOTE", "--detail", "between gate calls")
        h.gate(self.cwd, os.path.join(self.cwd, "README.md"))

    def lines(self):
        with open(self.trail, "rb") as f:
            return [ln for ln in f.read().split(b"\n") if ln.strip()]

    def write_lines(self, lines):
        with open(self.trail, "wb") as f:
            f.write(b"".join(ln + b"\n" for ln in lines))

    def verify(self, *args):
        return h.cf(self.cwd, "verify-trail", *args, check=False)

    # --- the chain ----------------------------------------------------------

    def test_both_writers_produce_one_unbroken_chain(self):
        self.run_mixed()
        actors = {json.loads(ln)["actor"] for ln in self.lines()}
        self.assertIn("hook", actors, "the gate's own appender must be in the chain")
        self.assertGreater(len(actors), 1, "and so must cf_state's")
        r = self.verify()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("intact", r.stdout)

    def test_every_entry_links_to_the_exact_bytes_before_it(self):
        self.run_mixed()
        lines = self.lines()
        self.assertEqual(json.loads(lines[0])["prev"], common.GENESIS)
        for before, after in zip(lines, lines[1:]):
            self.assertEqual(json.loads(after)["prev"], common.line_hash(before))

    def test_the_head_printed_is_the_hash_of_the_last_entry(self):
        self.run_mixed()
        r = self.verify()
        self.assertIn(common.line_hash(self.lines()[-1]), r.stdout)

    # --- tampering ----------------------------------------------------------

    def test_an_edited_entry_is_named_by_the_line_after_it(self):
        self.run_mixed()
        lines = self.lines()
        lines[1] = lines[1].replace(b"BLOCKED", b"ALLOWED")
        self.write_lines(lines)
        r = self.verify()
        self.assertEqual(r.returncode, 1)
        self.assertIn("BROKEN", r.stderr)
        self.assertIn("line 3", r.stderr)

    def test_a_deleted_entry_breaks_the_chain(self):
        self.run_mixed()
        lines = self.lines()
        del lines[1]
        self.write_lines(lines)
        self.assertEqual(self.verify().returncode, 1)

    def test_an_inserted_unchained_entry_is_reported(self):
        self.run_mixed()
        lines = self.lines()
        forged = json.dumps({"ts": "2026-01-01T00:00:00", "actor": "human",
                             "event": "APPROVED", "detail": "forged"}).encode()
        lines.insert(2, forged)
        self.write_lines(lines)
        r = self.verify()
        self.assertEqual(r.returncode, 1)
        self.assertIn("unchained entry after the chain began", r.stderr)

    def test_a_reordered_trail_breaks_the_chain(self):
        self.run_mixed()
        lines = self.lines()
        lines[1], lines[2] = lines[2], lines[1]
        self.write_lines(lines)
        self.assertEqual(self.verify().returncode, 1)

    def test_truncating_the_end_is_the_stated_limit(self):
        """A chain has no later link to break when the tail is cut. Pinned so
        the limit stays documented rather than assumed away: the head moves,
        which is what an externally recorded head will catch."""
        self.run_mixed()
        full_head = common.line_hash(self.lines()[-1])
        self.write_lines(self.lines()[:-2])
        r = self.verify()
        self.assertEqual(r.returncode, 0)
        self.assertNotIn(full_head, r.stdout)
        self.assertIn("not entries cut off the end", r.stdout)

    # --- legacy and damaged trails -----------------------------------------

    def test_a_pre_chain_trail_is_counted_as_not_covered_then_chained_onto(self):
        os.makedirs(os.path.dirname(self.trail))
        legacy = [json.dumps({"ts": "2026-01-01T00:00:0%d" % i, "actor": "hook",
                              "event": "ALLOWED", "detail": "old %d" % i}).encode()
                  for i in range(3)]
        self.write_lines(legacy)
        h.cf(self.cwd, "init", "--idea", "x")
        first_chained = json.loads(self.lines()[3])
        self.assertEqual(first_chained["prev"], common.line_hash(legacy[-1]))
        r = self.verify()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("3 earlier entries predate chaining and are NOT covered", r.stdout)

    def test_a_torn_last_line_stays_its_own_line_and_the_chain_continues(self):
        h.cf(self.cwd, "init", "--idea", "x")
        with open(self.trail, "ab") as f:
            f.write(b'{"ts": "2026-01-01T00:00:00", "actor": "ho')   # no newline
        h.cf(self.cwd, "log", "tester", "AFTER_TEAR")
        lines = self.lines()
        self.assertEqual(lines[-2], b'{"ts": "2026-01-01T00:00:00", "actor": "ho',
                         "the tear was merged into the next entry")
        self.assertEqual(json.loads(lines[-1])["event"], "AFTER_TEAR")
        self.assertEqual(json.loads(lines[-1])["prev"], common.line_hash(lines[-2]))
        r = common.verify_chain(self.trail)
        self.assertEqual([why for _, why in r["breaks"]],
                         ["not a complete JSON entry (torn or edited)"])

    def test_entries_are_written_with_lf_on_every_platform(self):
        """os.open is text mode on Windows by default; the trail must not be."""
        self.run_mixed()
        with open(self.trail, "rb") as f:
            self.assertNotIn(b"\r", f.read())

    def test_a_crlf_converted_trail_still_verifies(self):
        """git autocrlf, or a trail written by an older Windows appender."""
        self.run_mixed()
        self.write_lines([ln + b"\r" for ln in self.lines()])
        r = self.verify()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_no_trail_is_not_a_pass(self):
        os.makedirs(os.path.join(self.cwd, ".crunchflow"))
        r = self.verify()
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing to verify", r.stderr)

    def test_an_archived_trail_can_be_verified_by_path(self):
        self.run_mixed()
        h.cf(self.cwd, "end", "--status", "done")
        h.cf(self.cwd, "reset")
        archive = os.path.join(self.cwd, ".crunchflow", "archive")
        trail = [n for n in os.listdir(archive) if n.endswith("-audit.jsonl")][0]
        r = self.verify("--file", os.path.join(archive, trail))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_verify_trail_writes_nothing(self):
        self.run_mixed()
        before = {n: os.path.getmtime(os.path.join(self.cwd, ".crunchflow", n))
                  for n in os.listdir(os.path.join(self.cwd, ".crunchflow"))}
        self.verify()
        after = {n: os.path.getmtime(os.path.join(self.cwd, ".crunchflow", n))
                 for n in os.listdir(os.path.join(self.cwd, ".crunchflow"))}
        self.assertEqual(before, after)

    # --- concurrency --------------------------------------------------------

    def test_racing_in_process_writers_do_not_fork_the_chain(self):
        def writer(n):
            for i in range(25):
                common.append_audit({"ts": "t", "actor": "w%d" % n,
                                     "event": "E", "detail": str(i)}, cwd=self.cwd)
        threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        r = common.verify_chain(self.trail)
        self.assertEqual(r["entries"], 200)
        self.assertEqual(r["breaks"], [])
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow",
                                                     common.AUDIT_LOCK_BASENAME)))

    def test_racing_gate_processes_do_not_fork_the_chain(self):
        """Parallel subagents mean parallel hook processes."""
        h.cf(self.cwd, "init", "--idea", "x")
        payload = json.dumps({"tool_name": "Write", "cwd": self.cwd,
                              "tool_input": {"file_path": os.path.join(self.cwd, "src", "a.py")}})
        procs = [subprocess.Popen([sys.executable, h.GATE], cwd=self.cwd,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
                 for _ in range(10)]
        for p in procs:
            p.communicate(payload.encode("utf-8"))
        r = common.verify_chain(self.trail)
        self.assertEqual(r["breaks"], [])
        self.assertGreaterEqual(r["chained"], 11)

    def test_a_stale_lock_from_a_dead_writer_is_taken_over(self):
        h.cf(self.cwd, "init", "--idea", "x")
        lock = os.path.join(self.cwd, ".crunchflow", common.AUDIT_LOCK_BASENAME)
        open(lock, "w").close()
        old = os.path.getmtime(lock) - common.AUDIT_LOCK_STALE - 5
        os.utime(lock, (old, old))
        h.gate(self.cwd, os.path.join(self.cwd, "src", "app.py"))
        self.assertFalse(os.path.exists(lock))
        self.assertEqual(common.verify_chain(self.trail)["breaks"], [])

    # --- readers ------------------------------------------------------------

    def test_readers_never_show_the_chain_link(self):
        """The link is evidence for verify-trail, not content: it must not
        inflate the status projection every orchestrator turn reads."""
        self.run_mixed()
        view = json.loads(h.cf(self.cwd, "show", "--projection", "status").stdout)
        self.assertTrue(view["audit_tail"])
        self.assertFalse(any("prev" in e for e in view["audit_tail"]))
        self.assertFalse(any("prev" in e for e in common.read_audit(cwd=self.cwd)))
        state = h.read_state(self.cwd)
        self.assertFalse(any("prev" in e for e in state.get("audit") or []))


if __name__ == "__main__":
    unittest.main()
