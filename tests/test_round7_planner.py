"""Round 7: Planner scenarios (deadlines, dependencies, scheduling, assignment)."""
from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from agents.planner_agent.agent import PlannerAgent
from core import presentation as pr


def plan(prompt, **ctx):
    return asyncio.run(PlannerAgent()(SimpleNamespace(prompt=prompt, context=ctx), None))


TODAY = date(2026, 12, 1)
infer = PlannerAgent._infer_deadline


# ---- deadline inference ----------------------------------------------------

def test_deadline_month_day_and_day_month_formats_agree():
    assert infer("exam on December 5", TODAY) == infer("exam by 5th of Dec", TODAY) == date(2026, 12, 5)


def test_deadline_in_the_past_rolls_to_next_year():
    assert infer("submit by Nov 20", TODAY) == date(2027, 11, 20)


def test_deadline_today_does_not_roll_forward():
    assert infer("finish on 1 Dec", TODAY) == date(2026, 12, 1)


def test_iso_deadline_wins_and_impossible_dates_give_none():
    assert infer("deadline 2027-02-03 or Dec 9", TODAY) == date(2027, 2, 3)
    assert infer("deadline 2027-02-30", TODAY) is None
    assert infer("on Feb 30", TODAY) is None


def test_september_abbreviations_and_ordinals():
    assert infer("by Sept 3rd", TODAY) == date(2027, 9, 3)
    assert infer("by sep 3", TODAY) == date(2027, 9, 3)


def test_no_date_in_text_means_no_deadline():
    assert infer("make me a plan to learn guitar", TODAY) is None


def test_leap_day_only_valid_in_leap_year():
    assert infer("party on Feb 29", date(2027, 1, 1)) is None
    assert infer("party on Feb 29", date(2028, 1, 1)) == date(2028, 2, 29)


# ---- step extraction & dependencies ---------------------------------------

def test_numbered_list_in_prompt_becomes_steps_without_dependencies():
    out = plan("Plan this:\n1. Draft essay\n2. Get feedback\n3. Submit")
    assert [s["title"] for s in out["steps"]] == ["Draft essay", "Get feedback", "Submit"]
    assert all(s["depends_on"] == [] for s in out["steps"])
    assert out["plan_basis"] == "steps_extracted_from_request"


def test_then_chain_creates_sequential_dependencies_and_critical_path():
    out = plan("collect transcripts then fill the form then pay the fee")
    assert [s["depends_on"] for s in out["steps"]] == [[], [1], [2]]
    assert out["critical_path"] == [1, 2, 3] and out["parallel_groups"] == [[1], [2], [3]]
    assert out["next_action"]["id"] == 1


def test_semicolon_steps_without_sequence_words_stay_parallel():
    out = plan("book the venue; order food; send invites")
    assert out["parallel_groups"] == [[1, 2, 3]] and out["critical_path"] in ([1], [2], [3])


def test_explicit_tasks_beat_prompt_text_and_milestones_beat_default():
    out = plan("do a lot of then things then", tasks=["A", "B"])
    assert out["plan_basis"] == "user_supplied_tasks" and len(out["steps"]) == 2
    out2 = plan("launch the club", milestones=["Kickoff", "Demo day"])
    assert out2["plan_basis"] == "user_supplied_milestones"


def test_timeboxed_goal_makes_one_phase_per_week_plus_baseline_and_review():
    out = plan("a 4-week SAT study plan")
    titles = [s["title"] for s in out["steps"]]
    assert len(titles) == 6 and titles[0].startswith("Baseline") and titles[-1].startswith("Final review")
    assert "Week 4: full-length practice" in titles[4]
    assert out["plan_basis"] == "timeboxed_goal_decomposition" and out["critical_path"] == [1, 2, 3, 4, 5, 6]


def test_timebox_outside_2_to_12_is_not_expanded():
    assert plan("a 1-week sprint")["plan_basis"] == "goal_decomposition"
    assert plan("a 30 day challenge")["plan_basis"] == "goal_decomposition"
    assert len(plan("a 12-month roadmap")["steps"]) == 14


def test_multi_agent_testing_goal_uses_the_specialist_test_plan():
    out = plan("test the multi-agent network and verify quality")
    assert len(out["steps"]) == 7 and "executable" in out["steps"][1]["title"]


def test_default_plan_has_six_steps_and_goal_in_first_title():
    out = plan("Learn to swim")
    assert len(out["steps"]) == 6 and "Learn to swim" in out["steps"][0]["title"]


def test_blank_prompt_and_bad_context_type_raise():
    with pytest.raises(ValueError):
        plan("  ")
    with pytest.raises(TypeError):
        asyncio.run(PlannerAgent()(SimpleNamespace(prompt="x", context=["not", "a", "mapping"]), None))


# ---- schedule --------------------------------------------------------------

def test_schedule_spreads_layers_between_start_and_deadline():
    out = plan("collect then draft then submit", start_date="2026-12-01", deadline="2026-12-10")
    assert [s["due_by"] for s in out["steps"]] == ["2026-12-04", "2026-12-07", "2026-12-10"]


def test_schedule_absent_when_deadline_precedes_start_or_is_not_iso():
    assert "due_by" not in plan("a then b", start_date="2026-12-10", deadline="2026-12-01")["steps"][0]
    assert "due_by" not in plan("a then b", start_date="2026-12-01", deadline="next Friday")["steps"][0]


def test_parallel_layers_share_a_due_date():
    out = plan("one; two; three", start_date="2026-12-01", deadline="2026-12-05")
    assert {s["due_by"] for s in out["steps"]} == {"2026-12-05"}


def test_same_day_start_and_deadline_puts_everything_on_that_day():
    out = plan("x then y", start_date="2026-12-05", deadline="2026-12-05")
    assert {s["due_by"] for s in out["steps"]} == {"2026-12-05"}


def test_inferred_deadline_records_assumption_and_sets_start_today():
    out = plan("get ready for the debate on 2099-01-10")
    assert out["deadline"] == "2099-01-10" and any("read from the request" in a for a in out["assumptions"])
    assert all("due_by" in s for s in out["steps"])


def test_context_deadline_overrides_text_date():
    out = plan("exam on Dec 5", deadline="2030-01-01")
    assert out["deadline"] == "2030-01-01" and not any("read from the request" in a for a in out["assumptions"])


def test_planning_block_in_context_is_merged_but_top_level_wins():
    out = plan("plan it", planning={"goal": "Nested goal", "constraints": ["a"]}, goal="Top goal")
    assert out["goal"] == "Top goal" and out["constraints"] == ["a"]


# ---- risks / assumptions / effort -----------------------------------------

def test_risks_reflect_deadline_constraints_and_missing_resources():
    out = plan("ship it", deadline="2027-01-01", constraints=["no budget"])
    joined = " ".join(out["risks"])
    assert "deadline" in joined and "constraints" in joined and "Ownership" in joined
    full = plan("ship it", available_resources=["me"], success_criteria=["works"])
    assert not any("Ownership" in r for r in full["risks"]) and full["assumptions"] == [
        "No deadline was supplied; schedule is based on dependencies and available capacity."]


def test_effort_sizes_by_keyword():
    e = PlannerAgent._effort_for
    assert e("Implement login") == "large" and e("Define scope") == "small" and e("Call the school") == "medium"
    assert e("Full-length practice test") == "large"


def test_acceptance_and_verification_wording_follow_step_type():
    out = plan("research colleges then write the report then test the demo")
    s = out["steps"]
    assert "source" in s[0]["acceptance_criteria"][0].lower()
    assert "document" in s[1]["acceptance_criteria"][0].lower() or "covers" in s[1]["acceptance_criteria"][0]
    assert "exit status" in s[2]["acceptance_criteria"][0]


def test_as_lines_normalises_strings_sets_and_blanks():
    f = PlannerAgent._as_lines
    assert f(None) == [] and f("  x ") == ["x"] and f(["a", " ", "b"]) == ["a", "b"] and f(5) == ["5"]


# ---- specialist assignment -------------------------------------------------

CATALOG = [
    {"agent_id": "coding.forge", "name": "Forge", "role": "engineer", "description": "writes and debugs code",
     "capabilities": ["code.write", "code.debug"], "routing_keywords": ["bug", "implement"],
     "functions": [{"capability": "code.debug", "description": "Debug failing code"},
                   {"capability": "code.write", "description": "Implement features"}]},
    {"agent_id": "documentation.scribe", "name": "Scribe", "role": "writer", "description": "writes documentation",
     "capabilities": ["documentation.write"], "routing_keywords": ["readme"]},
]


def test_steps_are_assigned_only_when_catalog_supplied():
    without = plan("implement the parser then write the readme")
    assert all("agent_id" not in s for s in without["steps"])
    with_cat = plan("implement the parser then write the readme", available_executable_agents=CATALOG)
    assert with_cat["steps"][0]["agent_id"] == "coding.forge"
    assert with_cat["steps"][1]["agent_id"] == "documentation.scribe"


def test_non_list_catalog_or_junk_entries_are_ignored():
    assert "agent_id" not in plan("implement the parser", available_executable_agents="forge")["steps"][0]
    assert "agent_id" not in plan("implement the parser then x", available_executable_agents=["junk", 3])["steps"][0]


def test_ambiguous_near_tie_between_two_agents_is_left_unassigned():
    twin = [{"agent_id": "a.one", "name": "One", "role": "r", "description": "handles widgets", "capabilities": ["widget.make"]},
            {"agent_id": "b.two", "name": "Two", "role": "r", "description": "handles widgets", "capabilities": ["widget.make"]}]
    assert PlannerAgent._assign_specialist("make widget", twin) is None


# ---- structural invariants & rendering ------------------------------------

def test_critical_path_picks_longest_chain_in_a_branching_graph():
    steps = [{"id": 1, "depends_on": []}, {"id": 2, "depends_on": [1]}, {"id": 3, "depends_on": [2]},
             {"id": 4, "depends_on": [1]}, {"id": 5, "depends_on": []}]
    assert PlannerAgent._critical_path(steps) == [1, 2, 3]
    assert PlannerAgent._critical_path([]) == []


def test_cyclic_graph_is_refused_instead_of_looping():
    with pytest.raises(ValueError, match="cyclic"):
        PlannerAgent._parallel_groups([{"id": 1, "depends_on": [2]}, {"id": 2, "depends_on": [1]}])


def test_every_plan_step_has_the_full_contract_of_fields():
    out = plan("research then draft then review", deadline="2027-03-01", start_date="2027-02-01")
    required = {"id", "title", "action", "depends_on", "deliverable", "acceptance_criteria", "verification", "status",
                "effort", "on_critical_path", "due_by"}
    assert all(required <= set(s) for s in out["steps"])
    assert len(out["checklist"]) == len(out["steps"]) and out["execution_status"] == "plan_only_not_executed"


def test_rendered_plan_shows_days_in_order_and_never_the_internal_boilerplate():
    out = plan("a 5-day SAT study plan", start_date="2026-12-01", deadline="2026-12-05")
    text = pr.format_plan(out)
    days = [l for l in text.splitlines() if l.startswith("By ")]
    assert days == sorted(set(days), key=days.index) and days[0].startswith("By ") and "Depends on" not in text
    assert text.count("[ ]") == len(out["steps"]) and "plan only" in text
