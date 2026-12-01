"""Round 9: the research -> plan -> report chain keeps the deadline and constraints from the request."""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_round8_research_chain import _chain, _empty, _ok, _run  # noqa: E402

from agents.planner_agent.agent import PlannerAgent  # noqa: E402
from core import presentation as pr  # noqa: E402

TODAY = date(2026, 12, 1)


def _prompt(extra: str) -> str:
    return f"Research spaced repetition {extra}, then create a study plan, and finally write a report."


def _plan_ctx(seen):
    assert len(seen["planner"]) == 1
    return seen["planner"][0].context


@pytest.mark.parametrize("text,expected", [
    ("my SAT on December 5", date(2026, 12, 5)),
    ("my SAT on December 5, 2026", date(2026, 12, 5)),
    ("exam on 5 Dec", date(2026, 12, 5)),
    ("exam on 5th of December 2027", date(2027, 12, 5)),
    ("due 2026-12-09", date(2026, 12, 9)),
    ("by Dec. 31", date(2026, 12, 31)),
    ("by Jan 3", date(2027, 1, 3)),
    ("by Nov 30", date(2027, 11, 30)),
    ("on Sept 9th", date(2027, 9, 9)),
    ("no date at all", None),
    ("on Feb 30", None),
    ("it is a may day for me", None),
])
def test_extract_deadline(text, expected):
    assert pr.extract_deadline(text, TODAY) == expected


def test_extract_deadline_agrees_with_planner_on_common_phrases():
    for text in ("SAT on December 5", "by 5 Dec", "by Jan 3", "2026-12-05"):
        assert pr.extract_deadline(text, TODAY) == PlannerAgent._infer_deadline(text, TODAY)


def test_constraints_deadline_and_hours():
    c = pr.chain_constraints("Plan my SAT on December 5, 2 hours a day, focus on math word problems.", TODAY)
    assert c["deadline"] == "2026-12-05" and c["start_date"] == "2026-12-01"
    assert "Deadline: 2026-12-05 (Sat 5 Dec)" in c["constraints"]
    assert "Time available: 2 hours per day" in c["constraints"]
    assert any(x.startswith("Focus on math word problems") for x in c["constraints"])
    assert c["notes"] == []


def test_constraints_n_day_plan_without_date():
    c = pr.chain_constraints("Make a 6-day plan", TODAY)
    assert c["days"] == 6 and c["deadline"] == "2026-12-06" and c["start_date"] == "2026-12-01"
    assert c["notes"] and "6-day plan runs from today" in c["notes"][0]


def test_constraints_explicit_date_beats_length():
    c = pr.chain_constraints("6-day plan for my SAT on December 5", TODAY)
    assert c["deadline"] == "2026-12-05"
    assert not c["notes"]


def test_constraints_hours_per_day_is_not_a_day_count():
    c = pr.chain_constraints("study 3 hours a day for the exam", TODAY)
    assert c["days"] == 0 and c["deadline"] == ""
    assert c["constraints"] == ["Time available: 3 hours per day"]


def test_constraints_nothing_to_carry():
    c = pr.chain_constraints("Research spaced repetition, then plan, then report", TODAY)
    assert c == {"deadline": "", "start_date": "", "days": 0, "constraints": [], "notes": []}


def test_constraints_past_deadline_is_dropped_with_note():
    c = pr.chain_constraints("exam on 2026-11-20", TODAY)
    assert c["deadline"] == "" and c["start_date"] == ""
    assert "already passed" in c["notes"][0]


def test_constraints_empty_and_none():
    assert pr.chain_constraints("", TODAY)["deadline"] == ""
    assert pr.chain_constraints(None, TODAY)["constraints"] == []


def test_chain_passes_deadline_to_planner():
    deadline = (date.today() + timedelta(days=4)).isoformat()
    rt, seen = _chain(_ok(3))
    result = _run(rt, _prompt(f"for my exam on {deadline}"))
    ctx = _plan_ctx(seen)
    assert ctx["deadline"] == deadline
    assert ctx["start_date"] == date.today().isoformat()
    assert ctx["sequential"] is True
    assert any(deadline in c for c in ctx["constraints"])
    assert deadline in str(result.output)


def test_chain_plan_is_grouped_by_day_up_to_the_deadline():
    deadline = date.today() + timedelta(days=4)
    rt, _ = _chain(_ok(3))
    text = str(_run(rt, _prompt(f"for my exam on {deadline.isoformat()}")).output)
    plan = text.split("## Plan")[1].split("## Report draft")[0]
    assert f"Deadline: {deadline.isoformat()}" in plan
    days = [line for line in plan.splitlines() if line.startswith("By ")]
    assert len(days) >= 3 and len(set(days)) == len(days)
    assert days[-1] == f"By {pr.friendly_date(deadline.isoformat())}"
    assert plan.count("[ ]") == 6


def test_chain_plan_dates_never_go_backwards_and_start_after_today():
    from datetime import datetime
    deadline = date.today() + timedelta(days=5)
    rt, _ = _chain(_ok(2))
    out = _run(rt, _prompt(f"for my exam on {deadline.isoformat()}"))
    assert out.succeeded
    parsed = []
    for line in str(out.output).splitlines():
        if line.startswith("By "):
            day = datetime.strptime(line[3:] + f" {deadline.year}", "%a %d %b %Y").date()
            parsed.append(day)
    assert parsed == sorted(parsed) and parsed[0] > date.today() - timedelta(days=1)
    assert parsed[-1] == deadline


def test_chain_constraints_reach_planner_and_scribe_and_answer():
    deadline = (date.today() + timedelta(days=3)).isoformat()
    rt, seen = _chain(_ok(2))
    out = str(_run(rt, f"Research spaced repetition for my SAT on {deadline}, 2 hours a day, then create a study plan, and finally write a report.").output)
    assert any("2 hours per day" in c for c in _plan_ctx(seen)["constraints"])
    limits = seen["scribe"][0].context["limitations"]
    assert any("2 hours per day" in l for l in limits) and any(deadline in l for l in limits)
    assert "Note: Time available: 2 hours per day" in out


def test_chain_n_day_request_without_date_gets_dates_and_a_note():
    rt, seen = _chain(_ok(2))
    out = str(_run(rt, _prompt("as a 4-day plan")).output)
    expected = (date.today() + timedelta(days=3)).isoformat()
    assert _plan_ctx(seen)["deadline"] == expected
    assert "Note: No date was given, so the 4-day plan runs from today" in out
    assert f"Deadline: {expected}" in out


def test_chain_without_any_constraint_still_plans_and_has_no_dates():
    rt, seen = _chain(_ok(2))
    out = str(_run(rt).output)
    ctx = _plan_ctx(seen)
    assert ctx["deadline"] == "" and ctx["start_date"] == ""
    assert "Deadline:" not in out and "\nBy " not in out
    assert "[ ] 1. Read: Source 1" in out
    assert "Note:" not in out


def test_chain_past_deadline_gives_note_and_no_dates():
    rt, _ = _chain(_ok(2))
    out = str(_run(rt, _prompt("for my exam on 2020-01-15")).output)
    assert "already passed" in out
    assert "\nBy " not in out


def test_no_evidence_path_unchanged_by_deadline():
    rt, seen = _chain(_empty())
    out = str(_run(rt, _prompt("for my exam on 2026-12-30")).output)
    assert "No sources were found" in out
    assert seen["planner"] == [] and seen["scribe"] == []
    assert "[ ]" not in out


def test_chain_deadline_does_not_change_source_steps():
    rt, seen = _chain(_ok(3))
    _run(rt, _prompt(f"for my exam on {(date.today() + timedelta(days=2)).isoformat()}"))
    tasks = _plan_ctx(seen)["tasks"]
    assert tasks[:3] == ["Read: Source 1", "Read: Source 2", "Read: Source 3"]
    assert len(tasks) == 6


def test_planner_sequential_flag_makes_one_layer_per_step():
    import asyncio
    from core.contracts import TaskRequest
    from types import SimpleNamespace
    start = date.today()
    task = SimpleNamespace(prompt="plan", context={"tasks": ["a", "b", "c"], "sequential": True,
                                                   "deadline": (start + timedelta(days=3)).isoformat(),
                                                   "start_date": start.isoformat()})
    out = asyncio.run(PlannerAgent()._build_plan(task, None))
    assert [s["depends_on"] for s in out["steps"]] == [[], [1], [2]]
    assert [s["due_by"] for s in out["steps"]] == [(start + timedelta(days=d)).isoformat() for d in (1, 2, 3)]


def test_planner_without_flag_keeps_old_behaviour():
    import asyncio
    from types import SimpleNamespace
    task = SimpleNamespace(prompt="plan", context={"tasks": ["a", "b", "c"]})
    out = asyncio.run(PlannerAgent()._build_plan(task, None))
    assert all(s["depends_on"] == [] for s in out["steps"])


def test_format_chain_shows_notes_before_plan():
    text = pr.format_chain("topic", [], "plan text", "report", "tech", 0, ["be careful"])
    assert text.index("Note: be careful") > text.index("## Plan")
    assert text.index("Note: be careful") < text.index("plan text")
    assert "Note:" not in pr.format_chain("topic", [], "plan text", "report", "tech")
