"""mutate.py — sabotage/restore round-trip and its guard rails."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import mutate

SOURCE = (
    "def clamp(value, low, high):\n"
    "    if value <= low and True:\n"
    "        return low\n"
    "    if value >= high:\n"
    "        return high\n"
    "    return value + 0\n"
)


class MutateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        os.makedirs(os.path.join(self.cwd, "src"))
        self.target = os.path.join(self.cwd, "src", "app.py")
        with open(self.target, "w", encoding="utf-8") as f:
            f.write(SOURCE)

    def tearDown(self):
        self._tmp.cleanup()

    def read_target(self):
        with open(self.target, encoding="utf-8") as f:
            return f.read()

    def test_sabotage_changes_exactly_one_line_and_records_it(self):
        r = mutate(self.cwd, "sabotage", "--seed", "7")
        self.assertIn("MUTATION APPLIED", r.stdout)
        record_path = os.path.join(self.cwd, ".crunchflow", "mutation.json")
        self.assertTrue(os.path.exists(record_path))
        with open(record_path, encoding="utf-8") as f:
            record = json.load(f)
        mutated = self.read_target()
        self.assertNotEqual(mutated, SOURCE)
        diff = [i for i, (a, b) in enumerate(
            zip(SOURCE.splitlines(), mutated.splitlines())) if a != b]
        self.assertEqual(len(diff), 1)
        self.assertEqual(diff[0] + 1, record["line"])

    def test_second_sabotage_refused_while_mutation_live(self):
        mutate(self.cwd, "sabotage", "--seed", "7")
        r = mutate(self.cwd, "sabotage", "--seed", "8", check=False)
        self.assertNotEqual(r.returncode, 0)

    def test_restore_puts_original_back(self):
        mutate(self.cwd, "sabotage", "--seed", "7")
        mutate(self.cwd, "restore")
        self.assertEqual(self.read_target(), SOURCE)
        self.assertFalse(os.path.exists(
            os.path.join(self.cwd, ".crunchflow", "mutation.json")))

    def test_restore_without_mutation_errors(self):
        r = mutate(self.cwd, "restore", check=False)
        self.assertNotEqual(r.returncode, 0)

    def test_status_reports_clean_and_live(self):
        r = mutate(self.cwd, "status")
        self.assertIn("clean", r.stdout)
        mutate(self.cwd, "sabotage", "--seed", "7")
        r = mutate(self.cwd, "status")
        self.assertIn("mutation", r.stdout)

    def test_no_source_files_errors(self):
        empty = os.path.join(self.cwd, "empty")
        os.makedirs(empty)
        r = mutate(self.cwd, "sabotage", "--dir", "empty", check=False)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
