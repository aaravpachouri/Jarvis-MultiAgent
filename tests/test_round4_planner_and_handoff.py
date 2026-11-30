"""Round 4: Planner schedule/critical path/next action and clearer handoff errors."""
from __future__ import annotations

import asyncio

import pytest

from agents.planner_agent.agent import PlannerAgent
from core.bootstrap import create_runtime
from core.contracts import TaskRequest


class Ctx:
    async def delegate(self, **kwargs):
        raise AssertionError("no delegation")


def _plan(prompt, **context):
    task = TaskRequest(prompt=prompt, target_agent_id="planning.planner", context=context)
    return asyncio.run(PlannerAgent()(task, Ctx()))


def test_plan_has_next_action_critical_path_and_effort():
    plan = _plan("Prepare for the SAT in a 4-week study plan")
    assert plan["next_action"]["id"] == 1
    assert plan["critical_path"] == [s["id"] for s in plan["steps"]]
    assert all(s["effort"] in {"small", "medium", "large"} for s in plan["steps"])
    assert all(s["on_critical_path"] for s in plan["steps"])


def test_independent_tasks_have_short_critical_path():
    plan = _plan("Do chores", tasks=["Wash car", "Buy milk", "Call mom"])
    assert len(plan["critical_path"]) == 1


def test_dates_assigned_only_with_start_and_deadline():
    plan = _plan("Prepare for the SAT in a 4-week study plan", start_date="2026-11-30", deadline="2026-12-28")
    dues = [s["due_by"] for s in plan["steps"]]
    assert dues == sorted(dues)
    assert dues[-1] == "2026-12-28"
    assert "due_by" not in _plan("Prepare for the SAT in a 4-week study plan", deadline="2026-12-28")["steps"][0]


def test_bad_or_reversed_dates_invent_nothing():
    assert "due_by" not in _plan("Plan a 3-week sprint", start_date="soon", deadline="later")["steps"][0]
    assert "due_by" not in _plan("Plan a 3-week sprint", start_date="2026-12-28", deadline="2026-11-30")["steps"][0]


def test_no_capable_agent_error_lists_available_capabilities():
    runtime = create_runtime()
    request = TaskRequest(prompt="x", capabilities=("teleportation",))
    with pytest.raises(Exception) as exc:
        asyncio.run(runtime.run_task(request))
    message = str(exc.value)
    assert "teleportation" in message
    assert "Available capabilities:" in message


from datetime import date

from agents.voice_agent.agent import VoiceAgent


def test_deadline_is_read_from_request_text():
    infer = PlannerAgent._infer_deadline
    today = date(2026, 11, 29)
    assert infer("Make a plan for my SAT on December 5", today) == date(2026, 12, 5)
    assert infer("finish by 5th Dec please", today) == date(2026, 12, 5)
    assert infer("due 2027-01-09", today) == date(2027, 1, 9)
    assert infer("exam on Sept 3", today) == date(2027, 9, 3)  # next occurrence
    assert infer("Plan my week", today) is None
    assert infer("on Feb 31", today) is None


def test_prompt_deadline_gives_dated_steps_and_no_missing_deadline_note():
    plan = _plan("Make a 4-week plan to prepare for my exam on December 5")
    assert plan["deadline"] is not None
    assert plan["steps"][-1].get("due_by") == plan["deadline"]
    assert not any("No deadline" in a for a in plan["assumptions"])


def test_rendered_plan_shows_start_here_effort_and_due_dates():
    plan = _plan("Prepare for the SAT in a 4-week study plan", start_date="2026-11-30", deadline="2026-12-28")
    text = VoiceAgent._render_output(plan)
    assert text.splitlines()[2].startswith("Start here:")
    assert "Deadline: 2026-12-28" in text
    assert "By Mon 28 Dec" in text and "(short)" in text or "(medium)" in text
