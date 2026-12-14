"""The Storyboard server — cf_events.py (model) and cf_center.py (renderer).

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
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

EVENTS = os.path.join(h.ROOT, "scripts", "cf_events.py")
CENTER = os.path.join(h.ROOT, "scripts", "cf_center.py")
INDEX = os.path.join(h.ROOT, "scripts", "cf_index.py")

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_center  # noqa: E402
import cf_common  # noqa: E402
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
        h.bash_gate(self.cwd, "true")       # the planner's next call: checkpointed in its stage
        h.cf(self.cwd, "set-stage", "developer")
        h.cf(self.cwd, "start-task", "--id", "T1", "--title", "Record",
             "--files", "src/app.py,tests/test_app.py")
        # written where the developer writes them: the integrity check (IMP-16)
        # undoes code that appears in a stage that may not write it
        h.write_doc(self.cwd, "src/app.py", "def create(b):\n    return 201\n")
        h.write_doc(self.cwd, "tests/test_app.py", "def test_a():\n    pass\n")
        h.gate(self.cwd, "src/app.py")                     # allowed: in scope
        h.gate(self.cwd, "src/secrets.py")                 # denied: out of scope
        h.cf(self.cwd, "complete-task", "--unproven", "fixture: no code runs here")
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
        with open(os.path.join(self.cwd, "storyboard.html"),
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
        self.assertIn("<title>CrunchFlow Storyboard</title>", html)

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

    def test_binding_the_server_never_waits_on_reverse_dns(self):
        """http.server's own server_bind calls socket.getfqdn() on the bind
        address, and TCPServer runs it BEFORE listen(). On a host whose
        resolver is slow to reverse 127.0.0.1 the port therefore stays shut
        for as long as the lookup takes, and the server looks like it never
        came up. We never use the name - and a tool that fetches no fonts and
        no CDN should not be doing DNS at startup either.
        """
        from http.server import BaseHTTPRequestHandler
        looked_up = []
        original = socket.getfqdn
        socket.getfqdn = lambda *args: (looked_up.append(args), original(*args))[1]
        self.addCleanup(setattr, socket, "getfqdn", original)

        server = cf_center.make_server(("127.0.0.1", free_port()),
                                       BaseHTTPRequestHandler)
        self.addCleanup(server.server_close)
        self.assertEqual(looked_up, [], "binding did a reverse-DNS lookup")

    def test_it_defines_no_write_verbs(self):
        with open(CENTER, encoding="utf-8") as f:
            source = f.read()
        for verb in ("do_POST", "do_PUT", "do_DELETE", "do_PATCH"):
            self.assertNotIn(verb, source)

    def test_neither_script_opens_anything_for_writing(self):
        """cf_events is a pure reader.

        cf_center writes exactly two things: its own HTML page, and the pidfile
        recording the server it spawned - which exists so the server it starts
        has an off switch. Neither is project state, and neither goes near
        state.json or the audit trail.
        """
        with open(EVENTS, encoding="utf-8") as f:
            self.assertNotIn('"w"', f.read())
        with open(CENTER, encoding="utf-8") as f:
            # Per line, not per balanced paren: open(pid_path(base), "w") is a
            # write, and a pattern that stops at the first ) cannot see it.
            writes = re.findall(r'open\(.*?"w"', f.read())
        self.assertEqual(len(writes), 2,
                         "cf_center should write only its page and its pidfile")


def free_port():
    """A port nothing is listening on, released before we hand it back."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def listening(port, timeout=10.0):
    """Wait for the server to accept a connection. False if it never does."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        probe = socket.socket()
        probe.settimeout(0.25)
        try:
            probe.connect(("127.0.0.1", port))
            return True
        except OSError:
            time.sleep(0.05)
        finally:
            probe.close()
    return False


class AutostartConfigTest(unittest.TestCase):
    """`command_center` in .crunchflow/config.json.

    Installing the plugin must never silently open a listening socket, so the
    default is off and a human turns it on per project. The parser is as
    tolerant as the rest of load_config: a malformed value is ignored, never
    fatal, because a typo in a dashboard setting must not brick a pipeline.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        os.makedirs(os.path.join(self.cwd, ".crunchflow"))

    def write_config(self, block):
        with open(os.path.join(self.cwd, ".crunchflow", "config.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"command_center": block}, f)

    def settings(self):
        return cf_common.load_config(self.cwd)["command_center"]

    def test_autostart_is_off_until_a_human_switches_it_on(self):
        self.assertEqual(self.settings(),
                         {"autostart": False, "port": 7717,
                          "open_browser": True})

    def test_a_project_can_switch_it_on_and_move_the_port(self):
        self.write_config({"autostart": True, "port": 8123})
        self.assertEqual(self.settings(),
                         {"autostart": True, "port": 8123,
                          "open_browser": True})

    def test_a_non_boolean_autostart_does_not_count_as_consent(self):
        """A string is not a human saying yes, and 1 is not either."""
        for value in ("yes", 1, "true", None, []):
            self.write_config({"autostart": value})
            self.assertIs(self.settings()["autostart"], False, repr(value))

    def test_an_unusable_port_falls_back_to_the_default(self):
        for value in (80, 0, 99999, "7717", -1, None):
            self.write_config({"autostart": True, "port": value})
            self.assertEqual(self.settings()["port"], 7717, repr(value))

    def test_the_config_display_says_whether_the_dashboard_is_on(self):
        """You should be able to check whether a socket will open, not assume."""
        self.assertIn("autostart off", h.cf(self.cwd, "config").stdout)
        self.write_config({"autostart": True, "port": 8123})
        shown = h.cf(self.cwd, "config").stdout
        self.assertIn("autostart on", shown)
        self.assertIn("8123", shown)

    def test_changing_the_governed_layout_leaves_the_dashboard_alone(self):
        """cf_state config rewrites the whole file from the defaults. The
        dashboard setting is not part of the governed layout, so an unrelated
        --preset must not silently switch off a server someone turned on."""
        self.write_config({"autostart": True, "port": 8123})
        h.cf(self.cwd, "config", "--preset", "java")
        config = cf_common.load_config(self.cwd)
        self.assertEqual(config["command_center"],
                         {"autostart": True, "port": 8123,
                          "open_browser": True})
        self.assertIn("src/main/java", config["code_roots"])

    def test_a_command_center_block_that_is_not_an_object_is_ignored(self):
        self.write_config("on")
        self.assertEqual(self.settings(),
                         {"autostart": False, "port": 7717,
                          "open_browser": True})


class AutostartTest(unittest.TestCase):
    """cf_center.py --autostart - what the SessionStart hook runs.

    Every path through it must exit 0. It is wired to session start, so a
    failure here would greet a human with an error before they have typed
    anything, and a dashboard is never worth that.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        self.port = free_port()

    def center(self, *args, cwd=None):
        return subprocess.run([sys.executable, CENTER] + list(args),
                              cwd=cwd or self.cwd, capture_output=True, text=True)

    def enable(self, port=None):
        h.cf(self.cwd, "init", "--idea", "item store")
        path = os.path.join(self.cwd, ".crunchflow", "config.json")
        try:
            with open(path, encoding="utf-8") as f:
                config = json.load(f)
        except (OSError, ValueError):
            config = {}
        config["command_center"] = {"autostart": True, "port": port or self.port}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(config, f)

    def start(self):
        self.addCleanup(self.center, "--stop")
        result = self.center("--autostart")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def assert_came_up(self):
        """Fail with the child's own words, not just "it did not come up".

        --autostart sends the child's output to DEVNULL by design, so when the
        server dies there is nothing left to read and a CI log says only that
        a port stayed shut. Re-running it in the foreground costs one
        subprocess on a path that has already failed, and turns that into a
        traceback - or, if it stays up, into proof that the spawn is at fault
        rather than the server.
        """
        if listening(self.port):
            return
        try:
            probe = subprocess.run(
                [sys.executable, CENTER, "--serve", "--port", str(self.port)],
                cwd=self.cwd, capture_output=True, text=True, timeout=15)
            detail = probe.stderr.strip() or probe.stdout.strip() or "(silent)"
        except subprocess.TimeoutExpired:
            detail = "but it stays up in the foreground - the spawn is at fault"
        self.fail("no server on port %d: %s" % (self.port, detail))

    def pidfile(self):
        return os.path.join(self.cwd, ".crunchflow", "command-center.pid")

    # -- the cases where it must do nothing at all ---------------------------

    def test_it_does_nothing_outside_a_crunchflow_project(self):
        result = self.center("--autostart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_it_does_nothing_while_autostart_is_off(self):
        h.cf(self.cwd, "init", "--idea", "item store")
        result = self.center("--autostart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(self.pidfile()))
        self.assertFalse(listening(self.port, timeout=1.0))

    def test_a_malformed_config_cannot_fail_a_session_start(self):
        h.cf(self.cwd, "init", "--idea", "item store")
        with open(os.path.join(self.cwd, ".crunchflow", "config.json"), "w",
                  encoding="utf-8") as f:
            f.write("{ not json at all")
        self.assertEqual(self.center("--autostart").returncode, 0)

    def test_it_stands_aside_when_something_already_holds_the_port(self):
        """A stranger on the port is not ours to evict, nor to crash on."""
        squatter = socket.socket()
        squatter.bind(("127.0.0.1", self.port))
        squatter.listen(1)
        self.addCleanup(squatter.close)
        self.enable()
        result = self.center("--autostart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_stop_is_harmless_when_nothing_is_running(self):
        h.cf(self.cwd, "init", "--idea", "item store")
        self.assertEqual(self.center("--stop").returncode, 0)

    # -- the case where it actually serves -----------------------------------

    def test_it_serves_the_live_event_model_and_stop_shuts_it_down(self):
        self.enable()
        self.start()
        self.assert_came_up()
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/api/model" % self.port, timeout=5) as response:
            model = json.loads(response.read().decode("utf-8"))
        self.assertEqual(model["schema"], cf_events.SCHEMA)
        self.assertIn("governance", model)

        self.assertEqual(self.center("--stop").returncode, 0)
        self.assertFalse(listening(self.port, timeout=5.0), "server outlived --stop")
        self.assertFalse(os.path.exists(self.pidfile()))

    def test_a_second_session_shares_the_server_the_first_one_started(self):
        self.enable()
        self.start()
        self.assert_came_up()
        with open(self.pidfile(), encoding="utf-8") as f:
            first = f.read().strip()

        result = self.center("--autostart")
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(self.pidfile(), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), first, "a second server was started")

    def test_serving_a_run_never_touches_state_or_the_audit_trail(self):
        """The reader claim, proved by bytes rather than by reading the source."""
        self.enable()
        state = os.path.join(self.cwd, ".crunchflow", "state.json")
        audit = os.path.join(self.cwd, ".crunchflow", "audit.jsonl")
        before = {}
        for path in (state, audit):
            if os.path.exists(path):
                with open(path, "rb") as f:
                    before[path] = f.read()

        self.start()
        self.assert_came_up()
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/" % self.port, timeout=5) as response:
            self.assertIn(b"CrunchFlow Storyboard", response.read())
        self.center("--stop")

        for path, body in before.items():
            with open(path, "rb") as f:
                self.assertEqual(f.read(), body, "%s was modified" % path)


class LaunchTest(unittest.TestCase):
    """cf_center.py --launch - what a CrunchFlow command runs when a run begins.

    Unlike --autostart this needs no config opt-in, because it never fires on
    its own: a human typed the command that started the run. What it must never
    do is cost anybody that run, so every path through it still exits 0.

    The browser itself is stubbed throughout. A test suite that opened real
    tabs would be unrunnable on CI and intolerable locally.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        self.port = free_port()
        h.cf(self.cwd, "init", "--idea", "item store")
        self.set_port(self.port)

    def set_port(self, port, **extra):
        path = os.path.join(self.cwd, ".crunchflow", "config.json")
        try:
            with open(path, encoding="utf-8") as f:
                config = json.load(f)
        except (OSError, ValueError):
            config = {}
        config["command_center"] = dict({"port": port}, **extra)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(config, f)

    def stub_browser(self):
        """Record what would have been opened, open nothing."""
        opened = []
        original = cf_center.open_browser
        cf_center.open_browser = lambda port: (opened.append(port), True)[1]
        self.addCleanup(setattr, cf_center, "open_browser", original)
        return opened

    def test_it_starts_a_server_and_opens_the_page_at_it(self):
        opened = self.stub_browser()
        self.addCleanup(cf_center.stop, self.cwd)
        self.assertEqual(cf_center.launch(self.cwd), 0)
        self.assertTrue(listening(self.port), "no server after --launch")
        self.assertEqual(opened, [self.port])

    def test_it_reuses_a_running_server_rather_than_starting_a_rival(self):
        """Phase 1 opens it; /crunch-approve must not start a second one."""
        opened = self.stub_browser()
        self.addCleanup(cf_center.stop, self.cwd)
        cf_center.launch(self.cwd)
        self.assertTrue(listening(self.port))
        pid = os.path.join(self.cwd, ".crunchflow", "command-center.pid")
        with open(pid, encoding="utf-8") as f:
            first = f.read().strip()

        self.assertEqual(cf_center.launch(self.cwd), 0)
        with open(pid, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), first, "a rival server was started")
        # Nothing was watching (the opener is stubbed, so no tab ever loaded
        # the page): the human closed it, so the next command opens it again.
        self.assertEqual(opened, [self.port, self.port])

    def test_an_open_tab_is_reused_not_duplicated(self):
        """/crunch opens the storyboard; /crunch-approve must not open a second
        tab while the first is still showing the run."""
        import socket
        opened = self.stub_browser()
        self.addCleanup(cf_center.stop, self.cwd)
        cf_center.launch(self.cwd)
        self.assertEqual(opened, [self.port])

        tab = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        tab.sendall(b"GET /api/stream HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        tab.recv(64)                                   # the stream is open
        try:
            self.assertEqual(cf_center.viewer_count(self.port), 1)
            cf_center.launch(self.cwd)
            self.assertEqual(opened, [self.port], "a second tab was opened")
        finally:
            tab.close()

        self.assertEqual(cf_center.viewer_count(self.port), 0,
                         "a closed tab still counts as watching")
        cf_center.launch(self.cwd)
        self.assertEqual(opened, [self.port, self.port],
                         "the tab was closed, so the next command must open one")

    def test_a_server_for_another_project_is_not_reused(self):
        """todo-e2e run: a new project's /crunch found the port held by the
        previous project's server, said 'already open', and showed the old
        trail. A server is only reusable by the project it serves."""
        opened = self.stub_browser()
        self.addCleanup(cf_center.stop, self.cwd)
        cf_center.launch(self.cwd)
        self.assertEqual(cf_center.server_info(self.port)["project"],
                         os.path.realpath(self.cwd))

        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        h.cf(other.name, "init", "--idea", "another thing")
        config = os.path.join(other.name, ".crunchflow", "config.json")
        with open(config, "w", encoding="utf-8") as f:
            json.dump({"command_center": {"port": self.port}}, f)
        self.addCleanup(cf_center.stop, other.name)

        self.assertEqual(cf_center.launch(other.name), 0)
        self.assertEqual(len(opened), 2, opened)
        second = opened[1]
        self.assertNotEqual(second, self.port, "the other project's server was reused")
        self.assertEqual(cf_center.server_info(second)["project"],
                         os.path.realpath(other.name))
        self.assertEqual(cf_center.server_info(self.port)["project"],
                         os.path.realpath(self.cwd), "the first server was disturbed")

    def test_a_server_that_cannot_count_viewers_still_gets_a_tab(self):
        """An older server (no /api/viewers) or no answer: open one, as before."""
        self.assertIsNone(cf_center.viewer_count(free_port(), timeout=1))

    def test_open_browser_false_serves_without_opening_anything(self):
        self.set_port(self.port, open_browser=False)
        opened = self.stub_browser()
        self.addCleanup(cf_center.stop, self.cwd)
        self.assertEqual(cf_center.launch(self.cwd), 0)
        self.assertTrue(listening(self.port), "opting out of the tab killed the server")
        self.assertEqual(opened, [], "open_browser: false still opened a browser")

    def test_a_machine_with_no_browser_still_gets_its_run(self):
        """Headless CI, a broken BROWSER env - the run proceeds regardless."""
        original = cf_center.open_browser
        cf_center.open_browser = lambda _port: False
        self.addCleanup(setattr, cf_center, "open_browser", original)
        self.addCleanup(cf_center.stop, self.cwd)
        self.assertEqual(cf_center.launch(self.cwd), 0)
        self.assertTrue(listening(self.port), "no browser cost us the server")

    def test_the_real_opener_swallows_everything(self):
        """open_browser is the one place a stray exception could kill a run."""
        import webbrowser
        original = webbrowser.open
        webbrowser.open = lambda *_a, **_k: (_ for _ in ()).throw(OSError("nope"))
        self.addCleanup(setattr, webbrowser, "open", original)
        self.assertFalse(cf_center.open_browser(self.port))

    def test_a_squatted_port_is_not_evicted_and_does_not_raise(self):
        squatter = socket.socket()
        squatter.bind(("127.0.0.1", self.port))
        squatter.listen(1)
        self.addCleanup(squatter.close)
        opened = self.stub_browser()
        self.assertEqual(cf_center.launch(self.cwd), 0)
        self.assertFalse(os.path.exists(
            os.path.join(self.cwd, ".crunchflow", "command-center.pid")))
        # Something IS listening there, so pointing a browser at it is right.
        self.assertEqual(opened, [self.port])

    def test_wait_for_port_gives_up_rather_than_hanging(self):
        start = time.time()
        self.assertFalse(cf_center.wait_for_port(free_port(), timeout=0.5))
        self.assertLess(time.time() - start, 5.0, "wait_for_port overran its timeout")

    def test_autostart_still_opens_no_browser(self):
        """Session start must not steal focus. Only --launch opens a tab."""
        opened = self.stub_browser()
        self.set_port(self.port, autostart=True)
        self.addCleanup(cf_center.stop, self.cwd)
        self.assertEqual(cf_center.autostart(self.cwd), 0)
        self.assertTrue(listening(self.port))
        self.assertEqual(opened, [], "--autostart opened a browser")


class LiveRefreshTest(unittest.TestCase):
    def test_the_page_polls_once_a_second(self):
        with open(CENTER, encoding="utf-8") as f:
            source = f.read()
        self.assertIn("setInterval(poll, 1000)", source)

    def test_it_still_asks_only_for_what_it_has_not_seen(self):
        """A one-second refresh must stay a delta, not a refetch."""
        with open(CENTER, encoding="utf-8") as f:
            source = f.read()
        self.assertIn("api/model?since=", source)


if __name__ == "__main__":
    unittest.main()
