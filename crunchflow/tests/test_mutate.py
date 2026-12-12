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

    # -- only code is mutated, never text ------------------------------------
    # todo-app run: three heal loops died on mutants no test could fairly
    # catch - `True` inside a docstring, `and` inside an error message, `<`
    # inside an HTML string. A mutant must change what the program DOES.

    def write(self, rel, text):
        path = os.path.join(self.cwd, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def only(self, rel, text):
        os.remove(self.target)
        return self.write(rel, text)

    def test_text_in_strings_docstrings_and_comments_is_never_mutated(self):
        self.only("src/app.py",
                  'def delete(x):\n'
                  '    """Returns True if a row was deleted and False or None."""\n'
                  '    msg = "title is required and must be a string"\n'
                  "    page = '<body><h1>a >= b</h1></body>'\n"
                  '    note = f"{x} - due == today"  # a and b or c\n'
                  '    raw = """\n'
                  '    x <= y and z\n'
                  '    """\n'
                  '    return msg, page, note, raw\n')
        r = mutate(self.cwd, "sabotage", "--seed", "1", check=False)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("no mutable line", r.stderr)

    def test_code_beside_a_string_is_mutated_and_the_string_left_alone(self):
        line = '    return "a and b <= c" if value <= 1 else "x or y"\n'
        self.only("src/app.py", "def f(value):\n" + line)
        for seed in range(12):
            mutate(self.cwd, "sabotage", "--seed", str(seed))
            mutated = self.record()["mutated"]
            self.assertIn('"a and b <= c"', mutated, seed)
            self.assertIn('"x or y"', mutated, seed)
            self.assertNotEqual(mutated, line.rstrip("\n"), seed)
            mutate(self.cwd, "restore")

    def test_an_fstring_expression_is_code(self):
        self.only("src/app.py", 'def f(n):\n    return f"left: {n - 1} - done"\n')
        mutate(self.cwd, "sabotage", "--seed", "3")
        self.assertEqual(self.record()["mutated"], '    return f"left: {n + 1} - done"')

    def test_js_strings_templates_and_comments_are_never_mutated(self):
        self.only("src/app.js",
                  "const a = 'x && y';\n"
                  'const b = "p || q";\n'
                  "const c = `t <= u`;\n"
                  "// true or false\n"
                  "/* a == b\n"
                  "   c != d */\n")
        r = mutate(self.cwd, "sabotage", "--seed", "1", check=False)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("no mutable line", r.stderr)

    def test_js_code_beside_a_string_is_mutated(self):
        self.only("src/app.js", "const ok = n >= 2 && s === 'a || b'; // x == y\n")
        for seed in range(8):
            mutate(self.cwd, "sabotage", "--seed", str(seed))
            mutated = self.record()["mutated"]
            self.assertIn("'a || b'; // x == y", mutated, seed)
            mutate(self.cwd, "restore")

    def test_the_main_guard_is_never_mutated(self):
        """todo-e2e run: `__name__ == "__main__"` flipped to `!=` started the
        server on import, and the suite hung instead of failing. A spot-check
        that hangs proves nothing about the suite."""
        self.only("src/app.py", 'def f(n):\n    return n\n\n\nif __name__ == "__main__":\n'
                                '    f(1)\n')
        r = mutate(self.cwd, "sabotage", "--seed", "1", check=False)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("no mutable line", r.stderr)

    # -- --files that are not code -------------------------------------------

    def test_named_files_that_are_not_code_are_reported_not_ignored(self):
        self.write("tests/test_app.py", "def test_x():\n    assert 1 == 1\n")
        r = mutate(self.cwd, "sabotage", "--seed", "7", "--files", "tests/test_app.py")
        self.assertIn("not code", r.stdout)
        scope = self.record()["scope"]
        self.assertIn("tests/test_app.py", scope)
        self.assertIn("not code", scope)
        self.assertEqual(self.record()["file"], "src/app.py")


if __name__ == "__main__":
    unittest.main()
