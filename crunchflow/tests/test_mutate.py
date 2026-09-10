"""mutate.py — sabotage/restore round-trip and its guard rails."""
import json
import os
import shutil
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


    # -- crash safety and backup naming --------------------------------------

    def record(self):
        with open(os.path.join(self.cwd, ".crunchflow", "mutation.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def test_record_is_marked_applied_once_the_file_is_written(self):
        mutate(self.cwd, "sabotage", "--seed", "7")
        self.assertTrue(self.record()["applied"])

    def test_backup_name_is_unique_per_path_not_per_basename(self):
        """Two files called app.py must not share one backup slot."""
        nested = os.path.join(self.cwd, "src", "core")
        os.makedirs(nested)
        with open(os.path.join(nested, "app.py"), "w", encoding="utf-8") as f:
            f.write(SOURCE)
        mutate(self.cwd, "sabotage", "--seed", "7")
        backup = self.record()["backup"]
        self.assertIn("src__", backup)
        self.assertTrue(os.path.exists(os.path.join(self.cwd, backup)))

    def test_a_pending_record_is_restorable(self):
        """The interrupted-sabotage case: the record exists, the write may not
        have landed. Restore must still put the pristine file back."""
        backups = os.path.join(self.cwd, ".crunchflow", "backups")
        os.makedirs(backups)
        shutil.copy2(self.target, os.path.join(backups, "src__app.py.bak"))
        with open(self.target, "w", encoding="utf-8") as f:
            f.write(SOURCE.replace("<=", ">"))       # a half-applied sabotage
        os.makedirs(os.path.join(self.cwd, ".crunchflow"), exist_ok=True)
        with open(os.path.join(self.cwd, ".crunchflow", "mutation.json"),
                  "w", encoding="utf-8") as f:
            json.dump({"file": "src/app.py", "backup": ".crunchflow/backups/src__app.py.bak",
                       "line": 2, "original": "", "mutated": "",
                       "mutation": "interrupted", "applied": False}, f)
        r = mutate(self.cwd, "status")
        self.assertIn("PENDING", r.stdout)
        r = mutate(self.cwd, "restore")
        self.assertIn("pending", r.stdout)
        self.assertEqual(self.read_target(), SOURCE)

    def test_restore_reports_a_vanished_backup(self):
        mutate(self.cwd, "sabotage", "--seed", "7")
        os.remove(os.path.join(self.cwd, self.record()["backup"]))
        r = mutate(self.cwd, "restore", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("restore by hand", r.stderr)


if __name__ == "__main__":
    unittest.main()
