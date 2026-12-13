"""The plugin manifests and hook wiring — the claims a broken release breaks.

The gate can be perfect and still never run. Nothing in the suite used to
check that it is actually wired to the tools it governs, or that the fallback
which makes it fail closed is present. These are cheap assertions about the
JSON that ships.
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(ROOT)

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import cf_common  # noqa: E402  (sys.path must be set before this import)


def load(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return json.load(f)


def text_of(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.hooks = load(ROOT, "hooks", "hooks.json")["hooks"]

    def test_gate_governs_the_write_tools_and_bash(self):
        matchers = [entry.get("matcher") for entry in self.hooks["PreToolUse"]]
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"):
            self.assertTrue(any(tool in (m or "") for m in matchers),
                            "%s is not governed by the gate" % tool)

    def test_the_powershell_tool_reaches_the_gate_too(self):
        """IMP-1: on Windows the main session also has a PowerShell tool. With
        only Bash wired, `python cf_state.py approve` - or a direct write to
        .crunchflow/state.json - through PowerShell never met the gate."""
        matchers = [entry.get("matcher") or "" for entry in self.hooks["PreToolUse"]]
        self.assertTrue(any("PowerShell" in m.split("|") for m in matchers))

    def test_every_pretooluse_hook_runs_the_gate(self):
        for entry in self.hooks["PreToolUse"]:
            for hook in entry["hooks"]:
                self.assertIn("hooks/gate.py", hook["command"], entry.get("matcher"))

    def test_pretooluse_fails_closed_when_no_interpreter_resolves(self):
        """python || python3 || py -3 can all fail. A non-zero exit would be a
        non-blocking error and the write would proceed ungoverned, so the
        chain ends in exit 2 - Claude Code's 'block this tool call'."""
        for entry in self.hooks["PreToolUse"]:
            for hook in entry["hooks"]:
                self.assertTrue(hook["command"].rstrip().endswith("|| exit 2"),
                                "%s can fail open" % entry.get("matcher"))

    def test_the_stop_hook_can_never_block_or_nag(self):
        for entry in self.hooks["Stop"]:
            for hook in entry["hooks"]:
                self.assertTrue(hook["command"].rstrip().endswith("|| exit 0"))
                self.assertIn("usage --from-hook", hook["command"])

    def test_the_session_start_hook_can_never_block_a_session(self):
        """It runs before a human has typed anything. Every path exits 0: a
        dashboard that fails to start is a non-event, and a dashboard that
        greets someone with a stack trace is worse than no dashboard."""
        for entry in self.hooks["SessionStart"]:
            for hook in entry["hooks"]:
                self.assertTrue(hook["command"].rstrip().endswith("|| exit 0"),
                                "SessionStart can block a session")

    def test_the_session_start_hook_only_ever_autostarts_the_command_center(self):
        """Not --serve: that blocks forever and would hang session start."""
        commands = [hook["command"] for entry in self.hooks["SessionStart"]
                    for hook in entry["hooks"]]
        self.assertTrue(commands, "nothing is wired to SessionStart")
        for command in commands:
            self.assertIn("scripts/cf_center.py", command)
            self.assertIn("--autostart", command)
            self.assertNotIn("--serve", command)

    def test_every_hook_tries_all_three_interpreter_spellings(self):
        """python, python3, py -3 - because exactly one of them exists on a
        given machine and the hook must not care which."""
        for event in ("PreToolUse", "Stop", "SessionStart"):
            for entry in self.hooks[event]:
                for hook in entry["hooks"]:
                    for launcher in ("python ", "python3 ", "py -3 "):
                        self.assertIn(launcher, hook["command"], event)

    def test_plugin_and_marketplace_manifests_are_valid(self):
        plugin = load(ROOT, ".claude-plugin", "plugin.json")
        self.assertEqual(plugin["name"], "crunchflow")
        market = load(REPO, ".claude-plugin", "marketplace.json")
        names = [p["name"] for p in market["plugins"]]
        self.assertIn("crunchflow", names)

    def test_agents_that_must_not_write_code_have_no_write_path(self):
        """The governance story depends on tool lists as much as on the hook:
        an Analyst with Bash is an Analyst that can write src/."""
        expected = {
            "analyst.md": False, "architect.md": False, "judge.md": False,
            "planner.md": False, "developer.md": True, "qa.md": True,
            "release.md": True, "redteam.md": True,
        }
        for name, may_shell in expected.items():
            path = os.path.join(ROOT, "agents", name)
            with open(path, encoding="utf-8") as f:
                line = next(ln for ln in f if ln.startswith("tools:"))
            self.assertEqual("Bash" in line, may_shell,
                             "%s Bash access changed: %s" % (name, line.strip()))

    def test_every_shipped_command_has_frontmatter(self):
        """A command with no description does not appear in the /-menu."""
        expected = {"crunch.md", "crunch-approve.md", "crunch-status.md",
                    "govern.md", "govern-end.md", "crunch-redteam.md"}
        found = set(os.listdir(os.path.join(ROOT, "commands")))
        self.assertEqual(expected, found)
        for name in sorted(found):
            with open(os.path.join(ROOT, "commands", name), encoding="utf-8") as f:
                text = f.read()
            self.assertTrue(text.startswith("---"), name)
            self.assertIn("description:", text.split("---")[1], name)


class ContextDisciplineTest(unittest.TestCase):
    """The prompts have to actually USE the bounded tools, or nothing is saved.

    An optimisation that ships as an unused capability is worse than none: the
    code grows, the prompt still loads the whole trail, and the next reader
    believes the problem was solved.
    """

    def test_status_asks_for_a_bounded_projection(self):
        status = text_of("commands", "crunch-status.md")
        self.assertIn("show --projection status", status)

    def test_no_command_tells_an_agent_to_dump_the_whole_state(self):
        """A bare `show` in a prompt is up to 500 audit entries in a context."""
        for name in sorted(os.listdir(os.path.join(ROOT, "commands"))):
            for line in text_of("commands", name).splitlines():
                if "cf_state.py\" show" not in line and "CF show" not in line:
                    continue
                self.assertTrue(
                    "--projection" in line or "--key" in line or "Bare" in line,
                    "%s asks for an unbounded state dump: %s" % (name, line.strip()))

    def test_the_orchestrator_runs_the_spec_linter(self):
        """Six SPEC SCORE points are measured, and the Judge has no shell to
        measure them with - so the orchestrator has to run cf_lint itself."""
        self.assertIn("cf_lint.py", text_of("commands", "crunch.md"))
        self.assertIn("tools:", text_of("agents", "judge.md"))
        judge_tools = next(ln for ln in text_of("agents", "judge.md").splitlines()
                           if ln.startswith("tools:"))
        self.assertNotIn("Bash", judge_tools,
                         "the Judge must not gain a shell to grade its own spec")

    def test_documented_budgets_match_the_enforced_ones(self):
        """A prompt that promises 80 lines while the gate enforces 60 sends an
        agent back round a loop it was never told how to get out of."""
        budgets = cf_common.ARTIFACT_BUDGETS
        for parts, limit in (
            (("agents", "analyst.md"), budgets["brief"]["lines"]),
            (("agents", "architect.md"), budgets["designs"]["lines"]),
            (("agents", "qa.md"), budgets["qa_report"]["lines"]),
            # The spec budget is stated by the agent that must respect it, not
            # by the skill — the skill deliberately restates no rule it does
            # not own, so pointing this assertion at it would re-create the
            # duplication it was written to prevent.
            (("agents", "judge.md"), budgets["spec"]["lines"]),
        ):
            self.assertIn("%d lines" % limit, text_of(*parts),
                          "%s does not state its enforced budget" % "/".join(parts))
        self.assertIn("%d-task ceiling" % budgets["tasks"]["tasks"],
                      text_of("agents", "planner.md"))

    def test_the_executing_agents_are_told_they_get_a_briefing(self):
        for name in ("developer.md", "qa.md"):
            text = text_of("agents", name)
            self.assertIn("BRIEFING", text, name)
            self.assertIn("Do not go looking", text, name)

    def test_no_executing_agent_is_told_to_rediscover_what_it_is_handed(self):
        """The failure mode that would REVERSE this optimisation: a prompt that
        still says 'read the spec' while the briefing already quotes the ACs
        makes the agent do both, and Phase C then costs more than it saved."""
        developer = text_of("agents", "developer.md")
        self.assertNotIn("**Read first:** the spec", developer)
        for text, name in ((developer, "developer.md"),
                           (text_of("agents", "qa.md"), "qa.md")):
            for line in text.splitlines():
                if "py -3" not in line:
                    continue
                self.assertIn("No ", line,
                              "%s still instructs launcher discovery: %s"
                              % (name, line.strip()))

    def test_the_orchestrator_assembles_both_briefings(self):
        approve = text_of("commands", "crunch-approve.md")
        self.assertIn("cf_brief.py", approve)
        self.assertIn("BRIEF developer --task", approve)
        self.assertIn("BRIEF qa", approve)

    def test_the_briefing_assembler_ships(self):
        self.assertTrue(os.path.exists(
            os.path.join(ROOT, "scripts", "cf_brief.py")))

    def test_commands_and_executing_agents_spell_every_command_out(self):
        """Every real run lost a turn to `$PY ...` or `python "$S/x.py"`: the gate
        refuses a program it cannot read, and the shorthand invited it."""
        for parts in (("commands", "crunch.md"), ("commands", "crunch-approve.md"),
                      ("agents", "developer.md"), ("agents", "qa.md"),
                      ("agents", "release.md")):
            with self.subTest("/".join(parts)):
                self.assertIn("never through a shell variable", text_of(*parts))

    def test_the_developer_is_told_to_make_output_utf8(self):
        """3 of 4 real runs crashed on non-ASCII output on a cp1252 console."""
        self.assertIn('reconfigure(encoding="utf-8")', text_of("agents", "developer.md"))

    def test_the_orchestrator_measures_qa_before_release(self):
        """IMP-3: a PASS is measured by the plugin before it is believed."""
        text = text_of("commands", "crunch-approve.md")
        self.assertIn("scripts/cf_verify.py", text)
        self.assertIn("`VERIFY run`", text)
        self.assertIn("QA's PASS does not stand", text)

    def test_developer_and_qa_are_told_to_name_tests_after_criteria(self):
        """IMP-4: traceability reads test names, so the agents must write them."""
        for name in ("developer.md", "qa.md"):
            with self.subTest(name):
                text = text_of("agents", name)
                self.assertIn("Name each test after the criterion it checks", text)
                self.assertIn("test_ac_3_1_", text)
                self.assertIn("traceability: strict", text)

    def test_qa_is_told_its_recorded_acs_are_checked(self):
        self.assertIn("compared with the ones your tests name", text_of("agents", "qa.md"))

    def test_release_reports_traceability_warnings(self):
        self.assertIn("WARN:", text_of("agents", "release.md"))

    def test_nfrs_are_written_measured_and_retried_on_a_lint_failure(self):
        """IMP-7: the Analyst may declare NFR-n, the Judge writes AC-Nn.m with
        a method, and the orchestrator sends an NFR FAIL back to the Judge."""
        self.assertIn("NFR-1", text_of("agents", "analyst.md"))
        self.assertIn("Measured by: benchmark | automated scan | manual",
                      text_of("agents", "judge.md"))
        crunch = text_of("commands", "crunch.md")
        self.assertIn("or `NFR` is FAIL", crunch)
        self.assertIn("an `NFR` FAIL if there is one", crunch)

    def test_the_orchestrator_is_told_the_gate_checks_who_writes(self):
        """IMP-12: spawning a general-purpose agent for the developer's work is
        refused, so the orchestrator must know to use the plugin's agents."""
        text = text_of("commands", "crunch-approve.md")
        self.assertIn("The gate knows who is calling", text)
        self.assertIn("never a general-purpose agent", text)

    def test_security_is_written_by_the_judge_and_audits_are_reported(self):
        """IMP-11: the Judge writes the section and may name audits; a SECURITY
        FAIL goes back to the Judge; an AUDIT FAIL goes to the human."""
        judge = text_of("agents", "judge.md")
        self.assertIn("## Security & privacy", judge)
        self.assertIn("- Audit: <cmd>", judge)
        self.assertIn("or `SECURITY` is FAIL", text_of("commands", "crunch.md"))
        self.assertIn("an `AUDIT <key>: FAIL` is not a developer task",
                      text_of("commands", "crunch-approve.md"))

    def test_qa_measures_its_mutation_spot_check(self):
        qa = text_of("agents", "qa.md")
        self.assertIn('"<mutate.py path>" check', qa)
        self.assertNotIn("<run the full suite>", qa)

    def test_qa_is_told_to_record_what_it_authored(self):
        """Without the record, every heal loop re-authors from scratch and the
        differential mode never engages."""
        qa = text_of("agents", "qa.md")
        self.assertIn("qa-record", qa)
        self.assertIn("differential", qa)

    def test_qa_is_never_told_it_may_skip_grading_the_developer(self):
        """Differential QA trims authoring it already did. The full suite, the
        mutation spot-check and the smoke test run every loop."""
        qa = text_of("agents", "qa.md")
        self.assertIn("Every loop, in full", qa)
        self.assertIn("never skipped", qa)
        self.assertIn("Every loop — a heal loop changed the code", qa)

    def test_every_artifact_with_a_budget_is_enforced_at_a_stage(self):
        """A budget nothing checks is a comment. Each one must sit on the
        precondition of the stage that consumes that document."""
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import cf_state
        enforced = {key for key, _ in cf_state.PRECONDITION_ARTIFACTS.values()}
        self.assertEqual(set(cf_common.ARTIFACT_BUDGETS), enforced)


class DispatcherDisciplineTest(unittest.TestCase):
    """The orchestrator dispatches; it does not deliberate.

    Its context is the longest-lived in a run — every line it accumulates is
    re-sent on every remaining turn. So the prompts have to keep it parsing
    structured replies rather than reading artifacts and forming impressions,
    and the schemas in the agent prompts have to stay in step with the parser
    that reads them.
    """

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import cf_handoff
        self.handoff = cf_handoff
        self.crunch = text_of("commands", "crunch.md")
        self.approve = text_of("commands", "crunch-approve.md")

    def test_every_agent_declares_the_schema_its_reply_is_parsed_against(self):
        """A prompt that promises one shape while the parser expects another
        fails every reply, and the orchestrator re-spawns forever."""
        for role in self.handoff.ROLES:
            text = text_of("agents", "%s.md" % role)
            for name, required, _kind, _doc in self.handoff.SCHEMAS[role]["fields"]:
                if required:
                    self.assertIn("%s:" % name, text,
                                  "%s.md does not declare %s" % (role, name))

    def test_every_role_is_parsed_by_one_of_the_two_commands(self):
        """The pipeline's roles by the two pipeline commands; the red team,
        which runs outside any pipeline, by its own command."""
        both = self.crunch + self.approve + text_of("commands", "crunch-redteam.md")
        for role in self.handoff.ROLES:
            self.assertIn("HANDOFF parse %s" % role, both,
                          "no command parses the %s handoff" % role)

    def test_both_commands_define_the_handoff_parser(self):
        for text, name in ((self.crunch, "crunch.md"),
                           (self.approve, "crunch-approve.md")):
            self.assertIn("cf_handoff.py", text, name)

    def test_the_approval_gate_is_declared_a_context_boundary(self):
        self.assertIn("context boundary", self.crunch)
        self.assertIn("needs nothing from this conversation", self.crunch)

    def test_phase_two_starts_from_state_not_from_phase_one(self):
        """crunch-approve is a separate invocation; it must not depend on a
        conversation it cannot see, nor ask the human to recap one."""
        self.assertIn("Start clean", self.approve)
        self.assertIn("show --projection orchestrator", self.approve)
        self.assertIn("Do not ask the user to recap Phase 1", self.approve)

    def test_phase_two_does_not_reread_the_phase_one_artifacts(self):
        """The brief and the designs were inputs to the spec, and the spec is
        what a human approved. Re-reading them is context for nothing."""
        for artifact in ("docs/01-brief.md", "docs/design-"):
            for line in self.approve.splitlines():
                if artifact not in line:
                    continue
                self.assertIn("not", line.lower(),
                              "crunch-approve reads %s: %s"
                              % (artifact, line.strip()))

    def test_the_dispatcher_is_told_not_to_read_the_designs_itself(self):
        self.assertIn("Do not read the designs", self.crunch)

    def test_both_commands_state_the_dispatcher_rule(self):
        for text, name in ((self.crunch, "crunch.md"),
                           (self.approve, "crunch-approve.md")):
            self.assertIn("you do not deliberate", text, name)

    def test_the_escape_field_survives_the_bounding(self):
        """Bounding a reply must not be able to silence an agent raising an
        alarm — so the roles that can hit one keep an unbounded field, and the
        dispatcher is told to surface it."""
        for role in ("developer", "qa"):
            names = [n for n, _r, _k, _d in self.handoff.SCHEMAS[role]["fields"]]
            self.assertIn(self.handoff.ESCAPE_FIELD, names, role)
        self.assertIn("CONCERNS", self.approve)
        self.assertIn("Never suppress a `CONCERNS` field", self.approve)

    def test_architects_are_briefed_with_a_requirement_slice(self):
        self.assertIn("BRIEF architect --lens", self.crunch)

    def test_architects_are_told_to_write_a_delta_not_a_restatement(self):
        architect = text_of("agents", "architect.md")
        self.assertIn("delta over the brief", architect)
        self.assertIn("reference requirements by id", architect.lower())

    def test_the_planner_is_given_a_file_affinity_objective(self):
        planner = text_of("agents", "planner.md")
        self.assertIn("File affinity", planner)
        self.assertIn("identical allowed-files list", planner)

    def test_affinity_never_outranks_tdd_granularity(self):
        """A coarse task is a worse problem than a duplicated read — the
        prompt has to say which way the tie breaks, or it will be optimised."""
        planner = text_of("agents", "planner.md")
        self.assertIn("Affinity never beats granularity", planner)
        self.assertIn("single TDD cycle", planner)
        self.assertIn("Dependency order first", planner)

    def test_traceability_is_generated_not_written_by_the_agent(self):
        release = text_of("agents", "release.md")
        self.assertIn("cf_trace.py", release)
        self.assertIn("--write", release)
        self.assertIn("You narrate; you do not derive", release)

    def test_release_is_told_not_to_fill_in_an_unresolved_row(self):
        """The one artifact whose purpose is to be trustworthy must not be
        completed by inference."""
        release = text_of("agents", "release.md")
        self.assertIn("must not \"help\"", release)
        self.assertIn("unresolved row is a finding", release)

    def test_release_no_longer_reads_the_pipeline_documents(self):
        release = text_of("agents", "release.md")
        self.assertIn("Do not read the pipeline documents", release)
        self.assertNotIn("Read the four pipeline documents", release)

    def test_the_orchestrator_hands_release_the_trace_script(self):
        self.assertIn("cf_trace.py", self.approve)

    def test_no_skill_restates_a_rubric_that_lives_somewhere_else(self):
        """A rubric copied into two files is two rubrics as soon as one is
        edited — and these two had already drifted: task-decomposition knew
        nothing about the enforced 7-task cap or file affinity.

        The skills load nondeterministically (nothing references them), so they
        are the copy that goes stale unnoticed. They explain the reasoning; the
        prompt and the linter hold the rules.
        """
        spec_skill = text_of("skills", "spec-writing", "SKILL.md")
        task_skill = text_of("skills", "task-decomposition", "SKILL.md")

        # The linter's measured checks must not be enumerated as a scoring list.
        self.assertNotIn("## The ten checks", spec_skill)
        for marker in ("1. Every requirement", "2. Every acceptance criterion",
                       "3. Every requirement has at least one"):
            self.assertNotIn(marker, spec_skill,
                             "spec-writing restates the linter's rubric")

        # planner.md owns the rules of the cut.
        for marker in ("## Rules of the cut", "## Rules of the allowed-files list"):
            self.assertNotIn(marker, task_skill,
                             "task-decomposition restates the Planner's rules")

        for text, name in ((spec_skill, "spec-writing"),
                           (task_skill, "task-decomposition")):
            self.assertIn("Where the rules live", text, name)
            self.assertIn("not restated here", text, name)

    def test_the_judge_does_not_restate_the_measured_checks(self):
        """IMP-13: cf_lint.py is the one home of the six measured checks. The
        Judge's prompt used to define each of them as well - two rubrics the
        moment either is edited. It may name them by number; it may not
        carry their definitions."""
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import cf_lint
        judge = text_of("agents", "judge.md")
        measured = {"FR/AC coverage", "Edge-case AC per FR", "Edge case per FR",
                    "Boot command", "Test command", "Non-goals restated",
                    "Spec within budget"}
        for name in sorted(measured):
            self.assertNotIn("**%s**" % name, judge, "judge.md defines measured check: " + name)
        judged = {n for n, _ in cf_lint.JUDGED_CHECKS}
        measured_numbers = set(range(1, 11)) - judged
        for number in sorted(measured_numbers):
            self.assertNotIn("\n%d. **" % number, judge,
                             "judge.md defines measured check %d" % number)
        self.assertIn("cf_lint.py", judge)

    def test_the_judge_owns_exactly_the_judged_checks(self):
        """The four judged checks stay in judge.md, numbered as the linter
        reports them, so the two halves of the score still add up to ten."""
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import cf_lint
        judge = text_of("agents", "judge.md")
        for number, _ in cf_lint.JUDGED_CHECKS:
            self.assertIn("\n%d. " % number, judge, "judged check %d missing" % number)
        measured = ", ".join(str(n) for n in sorted(
            set(range(1, 11)) - {n for n, _ in cf_lint.JUDGED_CHECKS}))
        self.assertIn("checks " + measured.replace(", 10", " and 10"), judge)

    def test_the_dispatcher_is_told_approval_is_the_humans_prompt(self):
        """IMP-1: `CF approve` now raises Claude Code's permission prompt. A
        dispatcher not told so would read a declined prompt as an error to
        work round - exactly the routes the gate denies."""
        approve = text_of("commands", "crunch-approve.md")
        self.assertIn("permission prompt", approve)
        self.assertIn("never retry it another way", approve)
        for name in ("crunch.md", "crunch-approve.md"):
            self.assertIn("Never use it to get round a refusal", text_of("commands", name))

    def test_the_skills_point_at_the_files_that_actually_run(self):
        self.assertIn("cf_lint.py", text_of("skills", "spec-writing", "SKILL.md"))
        self.assertIn("judge.md", text_of("skills", "spec-writing", "SKILL.md"))
        self.assertIn("planner.md",
                      text_of("skills", "task-decomposition", "SKILL.md"))

    def test_no_command_asks_for_an_unbounded_state_dump(self):
        for text, name in ((self.crunch, "crunch.md"),
                           (self.approve, "crunch-approve.md")):
            for line in text.splitlines():
                if "CF show" not in line:
                    continue
                self.assertTrue(
                    "--projection" in line or "--key" in line or "Bare" in line,
                    "%s asks for an unbounded dump: %s" % (name, line.strip()))


if __name__ == "__main__":
    unittest.main()
