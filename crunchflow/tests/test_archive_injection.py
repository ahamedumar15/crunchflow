"""Archived runs, read through the live readers.

`cf_state.py reset` files a finished run away as `state-<stamp>.json` beside
`state-<stamp>-audit.jsonl`. Every reader in cf_events resolves its inputs
through `common.state_path()`, which always ends `.crunchflow/state.json`, so no
value of `cwd` can reach those names: the readers were parameterised but the
archive was not addressable.

The fix is additive - a trailing `data=(state, entries)` on every reader - so
these tests come in two halves. The first half is the promise that nothing
moved: the disk path with no `data` must produce exactly what it produced
before. The second is the new behaviour, and its governing rule, which is that
an injected run must never read the live project for anything it was not handed.
That rule matters more than it sounds: a derivation that quietly fell back to
`docs/` would report THIS project's requirement count as an archived run's, and
a wrong number is worse than a missing one.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_events  # noqa: E402

EXAMPLE = os.path.abspath(os.path.join(h.ROOT, "..", "examples", "expense-tracker"))

# Readers that derive only from state and the trail. These must agree exactly
# whether the pair came off disk or was handed in.
PURE_READERS = ("events", "graph", "governance", "timeline", "resources",
                "moments")

# Readers that also open something the archive does not carry - the documents
# and the context index. These must report nothing rather than the live copy.
DISK_READERS = ("brief_stats", "spec_stats", "merge_decision", "twin")


def fixture_pair():
    """The worked example, loaded the ordinary way."""
    return cf_events.load(EXAMPLE)


class BackwardCompatibilityTest(unittest.TestCase):
    """Nothing moved. Every reader called the old way answers the old way."""

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")

    def test_every_reader_still_takes_a_bare_cwd(self):
        """The signature change is additive: one positional argument still works."""
        for name in PURE_READERS + DISK_READERS + ("storyboard", "arena",
                                                   "designs", "model"):
            reader = getattr(cf_events, name)
            self.assertIsNotNone(reader(EXAMPLE),
                                 "%s must still accept a bare cwd" % name)

    def test_every_reader_still_takes_no_argument_at_all(self):
        """The default-to-cwd path is what the pages and the CLI use."""
        here = os.getcwd()
        os.chdir(EXAMPLE)
        try:
            for name in PURE_READERS + ("arena", "storyboard"):
                self.assertIsNotNone(getattr(cf_events, name)())
        finally:
            os.chdir(here)

    def test_omitting_data_is_byte_for_byte_the_old_answer(self):
        """`data=None` is not a mode. It is the absence of one."""
        for name in PURE_READERS + DISK_READERS:
            reader = getattr(cf_events, name)
            self.assertEqual(json.dumps(reader(EXAMPLE), sort_keys=True),
                             json.dumps(reader(EXAMPLE, data=None), sort_keys=True),
                             "%s changed when data was passed as None" % name)

    def test_the_model_is_unchanged_on_the_disk_path(self):
        first = cf_events.model(EXAMPLE)
        second = cf_events.model(EXAMPLE, data=None)
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))

    def test_keyword_callers_are_undisturbed(self):
        """cf_center calls model(base, since=...) and frames(base)."""
        self.assertEqual(cf_events.model(EXAMPLE, since=0)["schema"],
                         cf_events.SCHEMA)
        self.assertTrue(cf_events.frames(EXAMPLE))


class InjectionEquivalenceTest(unittest.TestCase):
    """Handing a reader the pair it would have loaded changes nothing."""

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")
        self.pair = fixture_pair()

    def test_pure_readers_agree_with_the_disk_path(self):
        for name in PURE_READERS:
            reader = getattr(cf_events, name)
            self.assertEqual(
                json.dumps(reader(EXAMPLE), sort_keys=True),
                json.dumps(reader(EXAMPLE, data=self.pair), sort_keys=True),
                "%s disagreed with itself over the same run" % name)

    def test_load_returns_what_it_was_given(self):
        state, entries = cf_events.load(EXAMPLE, data=self.pair)
        self.assertEqual(state["idea"], self.pair[0]["idea"])
        self.assertEqual(len(entries), len(self.pair[1]))

    def test_load_never_looks_at_cwd_when_data_is_given(self):
        """The point of the whole exercise: the path is not consulted."""
        nowhere = os.path.join(tempfile.gettempdir(), "crunchflow-no-such-dir")
        self.assertFalse(os.path.exists(nowhere))
        state, entries = cf_events.load(nowhere, data=self.pair)
        self.assertEqual(state["idea"], "expense tracker API")
        self.assertTrue(entries)

    def test_a_whole_model_derives_from_a_path_that_does_not_exist(self):
        nowhere = os.path.join(tempfile.gettempdir(), "crunchflow-no-such-dir")
        model = cf_events.model(nowhere, data=self.pair)
        self.assertEqual(model["run"]["idea"], "expense tracker API")
        self.assertEqual(model["governance"]["denied"],
                         cf_events.governance(EXAMPLE)["denied"])
        self.assertTrue(model["storyboard"]["stages"])

    def test_replay_frames_survive_injection(self):
        """Replay must not become a second implementation of the story."""
        nowhere = os.path.join(tempfile.gettempdir(), "crunchflow-no-such-dir")
        frames = cf_events.frames(nowhere, data=self.pair)
        self.assertTrue(frames)
        self.assertEqual([f["seq"] for f in frames],
                         list(range(1, len(frames) + 1)))
        # The last frame is the board, which is what the live view shows.
        board = cf_events.storyboard(nowhere, data=self.pair)
        self.assertEqual(json.dumps(frames[-1]["board"], sort_keys=True),
                         json.dumps(board, sort_keys=True))

    def test_a_frame_still_cannot_show_the_future(self):
        nowhere = os.path.join(tempfile.gettempdir(), "crunchflow-no-such-dir")
        early = cf_events.storyboard(nowhere, upto=1, data=self.pair)
        self.assertEqual(early["growth"]["denials"], 0,
                         "a denial appeared before the trail announced it")


class NoLiveFallbackTest(unittest.TestCase):
    """An injected run must not borrow the live project's disk.

    This is the rule that makes injection safe rather than merely convenient.
    The readers below all open something the archive does not carry, and every
    one of them has a live project sitting right there to read by mistake.
    """

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")
        self.pair = fixture_pair()

    def test_documents_are_not_read_for_an_injected_run(self):
        """EXAMPLE has a real brief and spec on disk. They are another run's."""
        self.assertIsNotNone(cf_events.brief_stats(EXAMPLE)["requirements"],
                             "fixture should have a readable brief")
        self.assertIsNone(
            cf_events.brief_stats(EXAMPLE, data=self.pair)["requirements"])
        self.assertIsNone(cf_events.spec_stats(EXAMPLE, data=self.pair)["criteria"])
        self.assertIsNone(
            cf_events.merge_decision(EXAMPLE, data=self.pair)["winner"])

    def test_designs_are_reported_unsaved_rather_than_borrowed(self):
        live = cf_events.designs(EXAMPLE)
        self.assertTrue(any(row["saved"] for row in live),
                        "fixture should have design documents")
        for row in cf_events.designs(EXAMPLE, data=self.pair):
            self.assertFalse(row["saved"])
            self.assertIsNone(row["lines"])

    def test_the_context_index_is_not_read_for_an_injected_run(self):
        """Everything the index supplied goes to zero; nothing is borrowed."""
        live = cf_events.twin(EXAMPLE)
        self.assertTrue(live["requirements"], "fixture should have an index")
        injected = cf_events.twin(EXAMPLE, data=self.pair)
        for field in ("requirements", "criteria", "criteria_covered",
                      "code_files", "test_files", "symbols"):
            self.assertEqual(injected[field], 0,
                             "%s was read from the live index" % field)
        self.assertEqual(injected["affinity"], {})
        self.assertIsNone(injected["coverage"])

    def test_the_task_list_still_comes_from_the_injected_state(self):
        """twin falls back to state['tasks'] - and that is the run's own list.

        Worth asserting rather than assuming: the fallback is the one path in
        twin that still returns real data under injection, and it is right that
        it does. The tasks came in with the state, not off the live disk.
        """
        state, _entries = self.pair
        injected = cf_events.twin(EXAMPLE, data=self.pair)
        self.assertEqual(injected["tasks"], len(state["tasks"]))
        self.assertTrue(injected["available"])

    def test_the_config_comes_from_the_injected_state(self):
        """A run is shown the layout it was held to, not today's."""
        state, entries = self.pair
        carried = dict(state)
        carried["config"] = dict(state.get("config") or {},
                                 docs_root="archived-docs")
        board = cf_events.storyboard(EXAMPLE, data=(carried, entries))
        self.assertTrue(board["stages"])
        rows = cf_events.designs(EXAMPLE, data=(carried, entries))
        self.assertTrue(all(row["path"].startswith("archived-docs/")
                            for row in rows),
                        "designs used the live docs_root, not the run's own")


class ArchiveLayoutTest(unittest.TestCase):
    """The archive is read exactly as `reset` already writes it."""

    def setUp(self):
        self.cwd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cwd, True)
        self.archive = os.path.join(self.cwd, ".crunchflow", "archive")
        os.makedirs(self.archive)

    def file(self, stamp, state, entries=None):
        """One archived run, in the layout cf_state.py reset produces."""
        base = os.path.join(self.archive, "state-%s" % stamp)
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump(state, f)
        if entries is not None:
            with open(base + "-audit.jsonl", "w", encoding="utf-8") as f:
                for entry in entries:
                    f.write(json.dumps(entry) + "\n")
        return base + ".json"

    def test_archives_lists_newest_first(self):
        self.file("20260101-120000", {"idea": "older"}, [])
        self.file("20260301-090000", {"idea": "newer"}, [])
        found = cf_events.archives(self.cwd)
        self.assertEqual([row["stamp"] for row in found],
                         ["20260301-090000", "20260101-120000"])

    def test_archives_is_empty_rather_than_an_error_when_nothing_is_filed(self):
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(cf_events.archives(empty), [])

    def test_a_run_filed_without_its_trail_is_reported_as_such(self):
        """reset makes three separate replaces; a crash between them leaves this."""
        self.file("20260101-120000", {"idea": "half-filed"})
        row = cf_events.archives(self.cwd)[0]
        self.assertFalse(row["audit"])

    def test_the_collision_suffix_reset_uses_is_still_listed(self):
        self.file("20260101-120000", {"idea": "first"}, [])
        self.file("20260101-120000-1", {"idea": "second"}, [])
        self.assertEqual(len(cf_events.archives(self.cwd)), 2)

    def test_archived_loads_the_pair_from_the_sibling_trail(self):
        path = self.file("20260101-120000", {"idea": "recorded", "stage": "done"},
                         [{"ts": "2026-01-01T12:00:00", "actor": "orchestrator",
                           "event": "PIPELINE_STARTED", "detail": "full mode"},
                          {"ts": "2026-01-01T12:00:01", "actor": "hook",
                           "event": "BLOCKED", "detail": "Write src/app.py"}])
        state, entries = cf_events.archived(path)
        self.assertEqual(state["idea"], "recorded")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[1]["event"], "BLOCKED")

    def test_a_torn_line_loses_one_event_and_never_the_trail(self):
        base = os.path.join(self.archive, "state-20260101-120000")
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump({"idea": "recorded"}, f)
        with open(base + "-audit.jsonl", "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": "t", "event": "PIPELINE_STARTED"}) + "\n")
            f.write("{not json\n")
            f.write(json.dumps({"ts": "t", "event": "BLOCKED"}) + "\n")
        _state, entries = cf_events.archived(base + ".json")
        self.assertEqual([e["event"] for e in entries],
                         ["PIPELINE_STARTED", "BLOCKED"])

    def test_a_missing_trail_falls_back_to_the_state_window(self):
        """state.json keeps the last 500 entries for display. Better than none."""
        path = self.file("20260101-120000",
                         {"idea": "half-filed",
                          "audit": [{"ts": "t", "actor": "hook",
                                     "event": "BLOCKED", "detail": "d"}]})
        _state, entries = cf_events.archived(path)
        self.assertEqual(len(entries), 1)

    def test_an_unreadable_state_file_is_an_empty_run_not_a_crash(self):
        path = os.path.join(self.archive, "state-20260101-120000.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{ not json at all")
        state, entries = cf_events.archived(path)
        self.assertEqual(state, {})
        self.assertEqual(entries, [])


class ArchivedRunReadsEndToEndTest(unittest.TestCase):
    """The goal, stated as a test: a filed run renders without being moved."""

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")
        self.cwd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cwd, True)
        archive = os.path.join(self.cwd, ".crunchflow", "archive")
        os.makedirs(archive)
        # Copy the worked example in under the names `reset` would have given it.
        state, entries = fixture_pair()
        base = os.path.join(archive, "state-20260912-111132")
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump(state, f)
        with open(base + "-audit.jsonl", "w", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")

    def test_a_filed_run_produces_the_same_governance_figures(self):
        row = cf_events.archives(self.cwd)[0]
        model = cf_events.model(self.cwd, data=cf_events.archived(row["state_path"]))
        live = cf_events.governance(EXAMPLE)
        self.assertEqual(model["governance"]["denied"], live["denied"])
        self.assertEqual(model["governance"]["allowed"], live["allowed"])
        self.assertEqual(model["governance"]["gate_errors"], live["gate_errors"])

    def test_a_filed_run_produces_the_same_stage_profile(self):
        row = cf_events.archives(self.cwd)[0]
        pair = cf_events.archived(row["state_path"])
        self.assertEqual(
            json.dumps(cf_events.timeline(self.cwd, data=pair), sort_keys=True),
            json.dumps(cf_events.timeline(EXAMPLE), sort_keys=True))

    def test_a_filed_run_produces_the_same_spec_lint(self):
        row = cf_events.archives(self.cwd)[0]
        pair = cf_events.archived(row["state_path"])
        archived_arena = cf_events.arena(self.cwd, data=pair)
        live_arena = cf_events.arena(EXAMPLE)
        self.assertEqual(archived_arena["failed_checks"],
                         live_arena["failed_checks"])
        self.assertEqual(archived_arena["measured_score"],
                         live_arena["measured_score"])

    def test_the_filed_run_is_read_without_the_archive_being_touched(self):
        """No migration, no rewrite: the bytes on disk are identical after."""
        row = cf_events.archives(self.cwd)[0]
        before = {}
        for path in (row["state_path"], row["audit_path"]):
            with open(path, "rb") as f:
                before[path] = f.read()
        cf_events.model(self.cwd, data=cf_events.archived(row["state_path"]))
        for path, blob in before.items():
            with open(path, "rb") as f:
                self.assertEqual(f.read(), blob, "%s was modified" % path)

    def test_the_live_project_is_not_disturbed_by_reading_an_archive(self):
        row = cf_events.archives(self.cwd)[0]
        cf_events.model(self.cwd, data=cf_events.archived(row["state_path"]))
        self.assertFalse(os.path.exists(os.path.join(self.cwd, ".crunchflow",
                                                     "state.json")))


if __name__ == "__main__":
    unittest.main()
