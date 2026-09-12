"""The Storyboard - cf_ui.py (design system), cf_events.py (derivation).

The storyboard makes one claim: an idea moved through a governed organisation
and came out as software. Every number on it has to be one somebody measured,
so most of these tests are about provenance rather than pixels.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h  # noqa: E402

sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
import cf_events  # noqa: E402
import cf_ui  # noqa: E402

EXAMPLE = os.path.abspath(os.path.join(h.ROOT, "..", "examples", "expense-tracker"))

# Four state colours and no brand accent: a colour that means nothing on a
# governance page is a lie about importance. Read them as heat - denied, then
# waiting on you, then done, then running.
PALETTE = {
    "--bg": "#0E0F12", "--surface": "#16181D", "--surface-2": "#1E2128",
    "--border": "#2B2F38", "--live": "#5BC2EA", "--ok": "#3FB950",
    "--warn": "#E3A008", "--danger": "#F0533D", "--text": "#E9E7E4",
    "--muted": "#93918D",
}

BRIEF = """# Brief: Expense Tracker API

## Functional requirements
1. **FR-1:** `POST /expenses` stores an expense and returns it with an id.
2. **FR-2:** `POST /expenses` rejects a non-positive amount with HTTP 400.
3. **FR-3:** `POST /expenses` rejects an unknown category with HTTP 400.
4. **FR-4:** `GET /expenses` lists stored expenses, newest first.

## Non-goals
- No authentication.
- No currency conversion.
- No web UI.
"""

SPEC_WITH_MERGE = """# Spec: Expense Tracker API
SPEC SCORE: 9/10
Base design: simplicity - merged with: Scalability's data model

## Acceptance criteria
- AC-1.1: POST /expenses returns 201 and an id.
- AC-2.1: POST /expenses with a negative amount returns 400.
- AC-3.1: POST /expenses with an unknown category returns 400.
"""


class DesignSystemTest(unittest.TestCase):
    """One palette, defined once, in the agreed values."""

    def test_every_token_is_defined_with_the_agreed_value(self):
        compact = cf_ui.TOKENS.replace(" ", "")
        for name, value in PALETTE.items():
            self.assertIn("%s:%s" % (name, value), compact,
                          "%s must be %s" % (name, value))

    def test_page_css_is_tokens_plus_base(self):
        css = cf_ui.page_css()
        self.assertIn(cf_ui.TOKENS, css)
        self.assertIn(cf_ui.BASE_CSS, css)

    def test_no_network_reference_anywhere_in_the_css(self):
        """Zero network calls is a governance property, not a preference."""
        for bad in ("http://", "https://", "@import", "//fonts."):
            self.assertNotIn(bad, cf_ui.page_css(),
                             "the page must fetch nothing: found %s" % bad)

    def test_reduced_motion_is_honoured(self):
        self.assertIn("prefers-reduced-motion", cf_ui.BASE_CSS)

    def test_numerals_are_tabular(self):
        """Live counters must not reflow as they tick."""
        self.assertIn("tabular-nums", cf_ui.BASE_CSS)


class ArtifactParserTest(unittest.TestCase):
    """The cards read the documents the agents wrote. Nothing is guessed."""

    def setUp(self):
        self.cwd = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.cwd, "docs"))
        self.addCleanup(shutil.rmtree, self.cwd, True)

    def write(self, rel, text):
        with open(os.path.join(self.cwd, *rel.split("/")), "w",
                  encoding="utf-8") as f:
            f.write(text)

    def test_no_brief_means_not_measured_not_zero(self):
        """An absent document is None. Zero would be a claim nobody made."""
        stats = cf_events.brief_stats(self.cwd)
        self.assertIsNone(stats["requirements"])
        self.assertIsNone(stats["edge_requirements"])
        self.assertIsNone(stats["non_goals"])

    def test_brief_requirements_and_edges_are_counted(self):
        self.write("docs/01-brief.md", BRIEF)
        stats = cf_events.brief_stats(self.cwd)
        self.assertEqual(4, stats["requirements"])
        # FR-2 and FR-3 reject with a 400; FR-1 and FR-4 are happy paths.
        self.assertEqual(2, stats["edge_requirements"])
        self.assertEqual(3, stats["non_goals"])

    def test_spec_criteria_and_edges_are_counted(self):
        self.write("docs/02-spec.md", SPEC_WITH_MERGE)
        stats = cf_events.spec_stats(self.cwd)
        self.assertEqual(3, stats["criteria"])
        self.assertEqual(2, stats["edge_criteria"])

    def test_merge_decision_is_the_judges_own_sentence(self):
        self.write("docs/02-spec.md", SPEC_WITH_MERGE)
        decision = cf_events.merge_decision(self.cwd)
        self.assertEqual("simplicity", decision["winner"])
        self.assertEqual("Scalability's data model", decision["merged"])

    def test_merge_decision_survives_an_em_dash(self):
        self.write("docs/02-spec.md",
                   "Base design: speed — merged with: nothing\n")
        self.assertEqual("speed", cf_events.merge_decision(self.cwd)["winner"])

    def test_no_spec_means_no_winner(self):
        decision = cf_events.merge_decision(self.cwd)
        self.assertIsNone(decision["winner"])
        self.assertIsNone(decision["merged"])

    def test_designs_report_what_is_on_disk(self):
        self.write("docs/design-speed.md", "one\ntwo\nthree\n")
        found = {d["lens"]: d for d in cf_events.designs(self.cwd)}
        self.assertEqual(["scalability", "simplicity", "speed"], sorted(found))
        self.assertTrue(found["speed"]["saved"])
        self.assertEqual(3, found["speed"]["lines"])
        self.assertFalse(found["simplicity"]["saved"])
        self.assertIsNone(found["simplicity"]["lines"])


class MomentsTest(unittest.TestCase):
    """The worked example's 8 denials and 1 grant are 4 beats of one story."""

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")

    def test_the_example_yields_exactly_four_moments(self):
        found = cf_events.moments(EXAMPLE)
        self.assertEqual(4, len(found),
                         "grouping by stage must collapse 9 entries into 4 beats")

    def test_moments_carry_their_stage_and_counts(self):
        by_stage = {m["stage"]: m for m in cf_events.moments(EXAMPLE)}
        self.assertEqual(2, by_stage["awaiting_approval"]["denied"])
        self.assertEqual(1, by_stage["planner"]["denied"])
        self.assertEqual(1, by_stage["developer"]["denied"])
        self.assertEqual(1, by_stage["developer"]["granted"])
        self.assertEqual(4, by_stage["qa"]["denied"])

    def test_qa_moment_lists_every_target_including_the_shell_attempts(self):
        qa = [m for m in cf_events.moments(EXAMPLE) if m["stage"] == "qa"][0]
        tools = " ".join(e["tool"] or "" for e in qa["entries"])
        self.assertIn("Bash", tools, "the shell attempts must not be lost")
        self.assertEqual(4, len(qa["entries"]))

    def test_every_moment_entry_names_the_file_the_gate_acted_on(self):
        """A denial that cannot say what it protected is not a story beat.

        The spec-freeze denial reads "Write docs/02-spec.md frozen (...)", a
        shape the shared tool/target expression does not match - so moments
        fall back to the first token after the tool name.
        """
        for moment in cf_events.moments(EXAMPLE):
            for entry in moment["entries"]:
                self.assertIsNotNone(
                    entry["target"],
                    "no target for %r" % (entry["detail"],))

    def test_the_frozen_spec_denial_names_the_spec(self):
        planner = [m for m in cf_events.moments(EXAMPLE)
                   if m["stage"] == "planner"][0]
        self.assertEqual("docs/02-spec.md", planner["entries"][0]["target"])

    def test_allowed_writes_are_not_moments(self):
        for moment in cf_events.moments(EXAMPLE):
            for entry in moment["entries"]:
                self.assertNotEqual("ALLOWED", entry["event"],
                                    "an allowed write is not a story beat")

    def test_upto_truncates_the_story(self):
        """Replay asks for the moments as of event N and gets exactly those."""
        early = cf_events.moments(EXAMPLE, upto=12)
        self.assertTrue(all(m["seq"] <= 12 for m in early))
        self.assertLess(len(early), len(cf_events.moments(EXAMPLE)))


class StoryboardTest(unittest.TestCase):
    """The board is a fold over the event prefix, and only over that."""

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")
        self.board = cf_events.storyboard(EXAMPLE)

    def states(self, board):
        return {s["id"]: s["state"] for s in board["stages"]}

    def slot(self, board, stage, key):
        card = [s for s in board["stages"] if s["id"] == stage][0]
        return [x["v"] for x in card["slots"] if x["k"] == key][0]

    def test_a_finished_run_has_no_stage_still_running(self):
        for stage, state in self.states(self.board).items():
            self.assertEqual("complete", state,
                             "%s should be complete on a finished run" % stage)

    def test_the_analyst_card_counts_the_brief_the_analyst_wrote(self):
        self.assertEqual(7, self.slot(self.board, "analyst", "Requirements"))
        self.assertEqual(2, self.slot(self.board, "analyst",
                                      "Edge-case requirements"))

    def test_the_winner_comes_from_the_specs_own_sentence(self):
        self.assertEqual("Simplicity", self.slot(self.board, "architects",
                                                 "Winner"))
        winners = [row["lens"] for row in
                   [s for s in self.board["stages"]
                    if s["id"] == "architects"][0]["lenses"] if row["winner"]]
        self.assertEqual(["simplicity"], winners)

    def test_the_gate_shows_the_sha_and_the_commands_it_authorised(self):
        sha = self.slot(self.board, "awaiting_approval", "Spec sha256")
        self.assertEqual(64, len(sha))
        self.assertEqual("python src/app.py",
                         self.slot(self.board, "awaiting_approval",
                                   "Boot command"))

    def test_growth_counts_only_what_the_trail_recorded(self):
        growth = self.board["growth"]
        self.assertEqual(4, growth["tasks_done"])
        self.assertEqual(8, growth["denials"])
        self.assertEqual(7, growth["requirements"])

    # --- the honesty property -------------------------------------------

    def test_nothing_is_known_before_the_trail_says_so(self):
        """At event 1 the run has just started and nothing else is true.

        This is the property replay rests on: a frame may not consult
        state.json for a fact the prefix has not yet announced, or a viewer
        would watch the future leak into the past.
        """
        first = cf_events.storyboard(EXAMPLE, upto=1)
        self.assertIsNone(self.slot(first, "analyst", "Requirements"))
        self.assertIsNone(self.slot(first, "awaiting_approval", "Spec sha256"))
        self.assertIsNone(self.slot(first, "awaiting_approval", "Boot command"))
        self.assertIsNone(self.slot(first, "judge", "Spec score"))
        self.assertIsNone(self.slot(first, "architects", "Winner"))
        self.assertEqual(0, first["growth"]["denials"])
        self.assertEqual(0, first["growth"]["tasks_done"])

    def test_an_empty_project_renders_the_journey_with_nothing_filled_in(self):
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, True)
        board = cf_events.storyboard(empty)
        self.assertEqual(len(cf_events.STORY), len(board["stages"]))
        for card in board["stages"]:
            self.assertEqual("waiting", card["state"])
            for slot in card["slots"]:
                self.assertIsNone(slot["v"],
                                  "%s/%s invented a value" % (card["id"], slot["k"]))

    def test_the_gate_reads_blocked_while_it_waits_on_a_human(self):
        """Waiting on a person is not the same as working, and must not look it."""
        seen = set()
        for seq in range(1, len(cf_events.events(EXAMPLE)) + 1):
            board = cf_events.storyboard(EXAMPLE, upto=seq)
            seen.add(self.states(board)["awaiting_approval"])
        self.assertIn("blocked", seen)


class FramesTest(unittest.TestCase):
    """Replay is the frames the live view already passed through."""

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")

    def test_one_frame_per_event(self):
        self.assertEqual(len(cf_events.events(EXAMPLE)),
                         len(cf_events.frames(EXAMPLE)))

    def test_the_last_frame_is_the_live_board(self):
        """If these ever diverge, replay is telling a different story."""
        self.assertEqual(cf_events.storyboard(EXAMPLE),
                         cf_events.frames(EXAMPLE)[-1]["board"])

    def test_every_frame_equals_the_board_at_that_event(self):
        frames = cf_events.frames(EXAMPLE)
        for index in (0, 1, 8, 15, len(frames) - 1):
            self.assertEqual(cf_events.storyboard(EXAMPLE, upto=index + 1),
                             frames[index]["board"],
                             "frame %d diverges" % (index + 1))

    def test_frames_never_go_backwards(self):
        """Counters only climb; a viewer must never see work un-happen."""
        previous = None
        for frame in cf_events.frames(EXAMPLE):
            growth = frame["board"]["growth"]
            if previous:
                for key in ("tasks_done", "files", "denials"):
                    self.assertGreaterEqual(growth[key], previous[key],
                                            "%s went backwards" % key)
            previous = growth


class OneDesignSystemTest(unittest.TestCase):
    """The live storyboard and the run report are one product in two tenses.

    Shared by import, not by two authors agreeing to keep two stylesheets in
    step - and asserted here, because that agreement is exactly what decays.
    """

    def setUp(self):
        if not os.path.isdir(os.path.join(EXAMPLE, ".crunchflow")):
            self.skipTest("worked example fixture not present")
        sys.path.insert(0, os.path.join(h.ROOT, "scripts"))
        import cf_center
        import cf_common
        import dashboard
        self.live = cf_center.render(EXAMPLE)
        with open(os.path.join(EXAMPLE, ".crunchflow", "state.json"),
                  encoding="utf-8") as f:
            state = json.load(f)
        here = os.getcwd()
        os.chdir(EXAMPLE)
        try:
            self.report = dashboard.render(
                state, cf_common.read_audit(EXAMPLE, state=state))
        finally:
            os.chdir(here)

    def test_both_pages_carry_the_identical_token_block(self):
        self.assertIn(cf_ui.TOKENS, self.live)
        self.assertIn(cf_ui.TOKENS, self.report)

    def test_both_pages_draw_the_same_journey_css(self):
        self.assertIn(cf_ui.JOURNEY_CSS, self.live)
        self.assertIn(cf_ui.JOURNEY_CSS, self.report)

    def test_both_pages_agree_on_what_happened(self):
        """Same board, same states - the report is the storyboard, finished."""
        expected = [card["state"] for card
                    in cf_events.storyboard(EXAMPLE)["stages"]]
        found = re.findall(r'class="stage" data-state="(\w+)"', self.report)
        self.assertEqual(expected, found)

    def test_the_report_shows_the_same_governance_moments(self):
        self.assertEqual(len(cf_events.moments(EXAMPLE)),
                         self.report.count('class="moment"'))

    def test_neither_page_fetches_anything(self):
        for name, page in (("storyboard", self.live), ("report", self.report)):
            for bad in ("https://", "http://", "<script src=", "@import"):
                self.assertNotIn(bad, page, "%s fetches %s" % (name, bad))

    def test_neither_page_claims_a_coverage_percentage(self):
        """Line coverage is measured nowhere in CrunchFlow, so it is claimed
        nowhere either - the one number a viewer would most expect to see, and
        the one we must not invent."""
        for name, page in (("storyboard", self.live), ("report", self.report)):
            self.assertNotIn("Coverage:", page, name)
            self.assertNotIn("Mutation success", page, name)


if __name__ == "__main__":
    unittest.main()
