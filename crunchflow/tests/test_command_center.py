"""The Command Center — cf_events.py (model) and cf_center.py (renderer).

A dashboard that visualises governance is worth exactly as much as its honesty.
Two properties matter more than any pixel, and most of these tests are about
them:

  * **It reads and never writes.** It is not part of the governance layer and
    must never become a route around it. The server serves two routes and
    nothing else — not state.json, not the audit trail, not a file by path.
  * **It shows only what was measured.** CrunchFlow's headline claim is that
    nothing on its dashboard is a figure a model reported about itself. An
    invented architect confidence score would break that, so the arena reports
    what is unmeasured instead of filling it in.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

EVENTS = os.path.join(h.ROOT, "scripts", "cf_events.py")
CENTER = os.path.join(h.ROOT, "scripts", "cf_center.py")
INDEX = os.path.join(h.ROOT, "scripts", "cf_index.py")

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_events  # noqa: E402

SPEC = """# Spec: item store
SPEC SCORE: 9/10

## Acceptance criteria
- AC-1.1: POST /items returns 201 and an id.
- AC-1.2: POST /items with a missing name returns 400.

## Non-goals
- No auth.

## How to run
- Boot: `python src/app.py`
- Tests: `python -m unittest discover -s tests`
"""
BRIEF = ("# Brief\n\n## Functional requirements\n"
         "1. **FR-1:** POST /items stores an item.\n\n## Non-goals\n- No auth.\n")
TASKS = ("# Tasks\n\n## T1: Record an item\n- **Covers:** FR-1\n"
         "- **Description:** store it.\n- **Test criteria:** AC-1.1, AC-1.2\n"
         "- **Allowed files:** `src/app.py`, `tests/test_app.py`\n")


class CommandCenterTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        h.cf(self.cwd, "init", "--idea", "item store")

    def run_pipeline(self):
        """A real run through the real state machine, with real gate denials."""
        h.write_doc(self.cwd, "docs/01-brief.md", BRIEF)
        h.cf(self.cwd, "set-stage", "analyst")
        h.gate(self.cwd, "src/app.py")                     # denied: no approved spec
        h.cf(self.cwd, "set-stage", "architects")
        h.write_doc(self.cwd, "docs/design-speed.md", "# Design\n")
        h.write_doc(self.cwd, "docs/design-simplicity.md", "# Design\n")
        h.cf(self.cwd, "set-stage", "judge")
        h.write_doc(self.cwd, "docs/02-spec.md", SPEC)
        h.cf(self.cwd, "log", "architect", "DESIGNS_SAVED",
             "--detail", "docs/design-speed.md, docs/design-simplicity.md")
        h.cf(self.cwd, "set-stage", "awaiting_approval")
        h.cf(self.cwd, "spec-score", "9")
        h.cf(self.cwd, "approve")
        h.write_doc(self.cwd, "docs/03-tasks.md", TASKS)
        h.write_doc(self.cwd, "src/app.py", "def create(b):\n    return 201\n")
        h.write_doc(self.cwd, "tests/test_app.py", "def test_a():\n    pass\n")
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "Record",
             "--files", "src/app.py,tests/test_app.py")
        h.gate(self.cwd, "src/app.py")                     # allowed: in scope
        h.gate(self.cwd, "src/secrets.py")                 # denied: out of scope
        h.cf(self.cwd, "complete-task")
        subprocess.run([sys.executable, INDEX, "build"], cwd=self.cwd,
                       capture_output=True)

    def model(self):
        return cf_events.model(self.cwd)

    # --- the event model ----------------------------------------------------

    def test_the_audit_trail_becomes_an_ordered_event_stream(self):
        self.run_pipeline()
        events = self.model()["events"]
        self.assertTrue(events)
        self.assertEqual([e["seq"] for e in events],
                         list(range(1, len(events) + 1)))
        for event in events:
            self.assertIn(event["severity"],
                          ("info", "ok", "warn", "deny", "critical"))
            self.assertIn(event["kind"], ("meta", "stage", "governance", "task",
                                          "spec", "qa", "usage", "session", "human"))

    def test_every_event_knows_which_stage_it_happened_in(self):
        """An event belongs to the stage in effect when it occurred, so a
        denial reads as part of the stage that attempted it."""
        self.run_pipeline()
        denials = [e for e in self.model()["events"] if e["event"] == "BLOCKED"]
        self.assertEqual(denials[0]["stage"], "analyst")
        self.assertEqual(denials[-1]["stage"], "developer")

    def test_a_denial_is_parsed_into_actor_action_target_and_reason(self):
        """The Governance Intercept panel needs structure, not a prose line."""
        self.run_pipeline()
        denial = [e for e in self.model()["governance"]["events"]
                  if e["event"] == "BLOCKED"][-1]
        self.assertEqual(denial["title"], "GOVERNANCE INTERCEPT")
        self.assertEqual(denial["severity"], "deny")
        self.assertEqual(denial["actor"], "hook")
        self.assertEqual(denial["tool"], "Write")
        self.assertEqual(denial["target"], "src/secrets.py")
        self.assertTrue(denial["reason"])

    def test_governance_counts_match_the_trail(self):
        self.run_pipeline()
        gov = self.model()["governance"]
        trail = [e["event"] for e in h.audit_entries(self.cwd)]
        self.assertEqual(gov["denied"], trail.count("BLOCKED"))
        self.assertEqual(gov["allowed"], trail.count("ALLOWED"))
        self.assertGreaterEqual(gov["denied"], 2)

    def test_the_war_room_reflects_real_transitions(self):
        self.run_pipeline()
        graph = self.model()["graph"]
        by_id = dict((n["id"], n) for n in graph["nodes"])
        self.assertEqual(by_id["developer"]["status"], "active")
        self.assertEqual(by_id["analyst"]["status"], "done")
        self.assertEqual(by_id["release"]["status"], "waiting")
        self.assertTrue(by_id["analyst"]["entered"])

    def test_the_architect_lane_names_the_lenses_that_ran(self):
        self.run_pipeline()
        lenses = [a["lens"] for a in self.model()["graph"]["architects"]]
        self.assertEqual(sorted(lenses), ["simplicity", "speed"])

    def test_the_digital_twin_comes_from_the_context_index(self):
        self.run_pipeline()
        twin = self.model()["twin"]
        self.assertTrue(twin["available"])
        self.assertEqual(twin["code_files"], 1)
        self.assertEqual(twin["test_files"], 1)
        self.assertEqual(twin["criteria"], 2)
        self.assertEqual(twin["coverage"], 100.0)

    def test_an_empty_project_degrades_instead_of_crashing(self):
        model = self.model()
        self.assertEqual(model["governance"]["denied"], 0)
        self.assertFalse(model["twin"]["available"])
        self.assertFalse(model["resources"]["measured"])

    def test_since_returns_only_the_delta(self):
        """Live polling asks for what it has not seen, not for everything."""
        self.run_pipeline()
        total = len(self.model()["events"])
        delta = cf_events.model(self.cwd, since=total - 3)["events"]
        self.assertEqual(len(delta), 3)
        self.assertTrue(all(e["seq"] > total - 3 for e in delta))

    # --- honesty ------------------------------------------------------------

    def test_the_arena_reports_what_is_unmeasured_rather_than_inventing_it(self):
        """The one claim this dashboard exists to support is that its numbers
        are measured. A confidence bar nobody recorded would break it."""
        self.run_pipeline()
        arena = self.model()["arena"]
        self.assertIn("confidence", arena["unmeasured"])
        self.assertNotIn("confidence", json.dumps(arena["lenses"]))
        for key in ("confidence", "progress", "score_a", "rating"):
            self.assertNotIn(key, arena["lenses"][0] if arena["lenses"] else {})

    def test_resources_are_reported_per_model_because_that_is_what_is_recorded(self):
        self.run_pipeline()
        resources = self.model()["resources"]
        self.assertIn("models", resources)
        self.assertNotIn("by_agent", resources)

    def test_unmeasured_timings_say_so_rather_than_showing_zero(self):
        model = self.model()
        self.assertFalse(model["timeline"]["turns_measured"])

    # --- the renderer -------------------------------------------------------

    def render(self):
        result = subprocess.run([sys.executable, CENTER], cwd=self.cwd,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(self.cwd, "command-center.html"),
                  encoding="utf-8") as f:
            return f.read()

    def test_the_page_is_self_contained(self):
        """No CDN, no fonts, no network: it opens from file:// and is a
        complete artefact of the run."""
        self.run_pipeline()
        html = self.render()
        self.assertNotIn("cdn", html.lower())
        self.assertNotIn("<script src=", html)
        self.assertNotIn("https://", html)
        self.assertIn("<title>CrunchFlow Command Center</title>", html)

    def test_the_embedded_model_is_valid_json(self):
        self.run_pipeline()
        html = self.render()
        raw = re.search(r'<script id="model" type="application/json">(.*?)</script>',
                        html, re.S).group(1)
        data = json.loads(raw.replace("<\\/", "</"))
        self.assertEqual(data["schema"], cf_events.SCHEMA)
        self.assertTrue(data["events"])
        self.assertEqual(data["governance"]["denied"],
                         self.model()["governance"]["denied"])

    def test_the_static_page_is_not_in_live_mode(self):
        self.run_pipeline()
        self.assertIn("const LIVE = false", self.render())

    def test_rendering_writes_only_the_html(self):
        """The dashboard is a reader. It must not touch state, the trail, or
        any pipeline document."""
        self.run_pipeline()
        before = h.read_state(self.cwd)
        trail = h.audit_entries(self.cwd)
        docs = os.path.join(self.cwd, "docs")
        snapshot = {}
        for name in sorted(os.listdir(docs)):
            with open(os.path.join(docs, name), "rb") as f:
                snapshot[name] = f.read()
        self.render()
        self.assertEqual(before, h.read_state(self.cwd))
        self.assertEqual(len(trail), len(h.audit_entries(self.cwd)))
        for name, body in snapshot.items():
            with open(os.path.join(docs, name), "rb") as f:
                self.assertEqual(body, f.read(), name)

    def test_console_output_survives_a_windows_codepage(self):
        """A dashboard that crashes on its own banner is a poor advertisement
        for governance — and cp1252 cannot encode an arrow."""
        for path in (CENTER, EVENTS):
            with open(path, encoding="utf-8") as f:
                for number, line in enumerate(f, 1):
                    if "print(" not in line and "sys.stdout.write" not in line:
                        continue
                    try:
                        line.encode("cp1252")
                    except UnicodeEncodeError as exc:
                        self.fail("%s line %d is not console-safe: %s"
                                  % (os.path.basename(path), number, exc))

    def test_the_summary_runs_clean(self):
        self.run_pipeline()
        result = subprocess.run([sys.executable, EVENTS], cwd=self.cwd,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("governance", result.stdout)
        self.assertIn("DENIED", result.stdout)


class ServerSafetyTest(unittest.TestCase):
    """The live server is read-only and serves two routes. Nothing else."""

    def test_it_binds_loopback_only(self):
        with open(CENTER, encoding="utf-8") as f:
            source = f.read()
        self.assertIn('("127.0.0.1", port)', source)
        self.assertNotIn('("0.0.0.0"', source)
        self.assertNotIn('("", port)', source)

    def test_it_is_not_a_static_file_server(self):
        """SimpleHTTPRequestHandler would hand out .crunchflow/ by path."""
        with open(CENTER, encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("SimpleHTTPRequestHandler", source)
        self.assertIn("BaseHTTPRequestHandler", source)
        self.assertIn("send_error(404)", source)

    def test_it_defines_no_write_verbs(self):
        with open(CENTER, encoding="utf-8") as f:
            source = f.read()
        for verb in ("do_POST", "do_PUT", "do_DELETE", "do_PATCH"):
            self.assertNotIn(verb, source)

    def test_neither_script_opens_anything_for_writing(self):
        """cf_events is a pure reader; cf_center writes only its own HTML."""
        with open(EVENTS, encoding="utf-8") as f:
            self.assertNotIn('"w"', f.read())
        with open(CENTER, encoding="utf-8") as f:
            writes = re.findall(r'open\([^)]*"w"', f.read())
        self.assertEqual(len(writes), 1, "cf_center should write only the page")


if __name__ == "__main__":
    unittest.main()
