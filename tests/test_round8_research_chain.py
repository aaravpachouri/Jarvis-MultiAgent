"""Round 8: the research -> plan -> report chain is short and readable, and never invents from nothing."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agents.documentation_agent.agent import DocumentationAgent
from agents.planner_agent.agent import PlannerAgent
from agents.voice_agent.agent import VoiceAgent
from core import presentation as pr
from core.bootstrap import create_runtime
from core.contracts import AgentSpec, TaskRequest, TaskStatus
from core.event_bus import EventBus
from core.registry import AgentRegistry
from core.runtime import AgentRuntime

PROMPT = "Research spaced repetition for exams, then create a study plan, and finally write a report."
ROOT = Path(__file__).resolve().parents[1]


def _spec(agent_id, name, role, caps):
    return AgentSpec(agent_id=agent_id, name=name, role=role, description=f"round 8 {name}",
                     capabilities=caps, timeout_seconds=10, max_concurrency=2)


def _sources(n):
    return [{"title": f"Source {i}", "url": f"https://example.org/s{i}",
             "snippet": f"Finding {i} is solid. Extra detail {i} that should stay out of the summary.",
             "page_content": ""} for i in range(1, n + 1)]


def _chain(athena_output, *, athena_raises=False, planner_raises=False, scribe_raises=False):
    seen = {"athena": 0, "planner": [], "scribe": []}
    rt = AgentRuntime(registry=AgentRegistry(), bus=EventBus(), max_delegation_depth=6)
    planner, scribe = PlannerAgent(), DocumentationAgent()

    async def athena(task, ctx):
        seen["athena"] += 1
        if athena_raises:
            raise RuntimeError("athena down")
        return athena_output

    async def plan(task, ctx):
        seen["planner"].append(task)
        if planner_raises:
            raise RuntimeError("planner down")
        return await planner(task, ctx)

    async def write(task, ctx):
        seen["scribe"].append(task)
        if scribe_raises:
            raise RuntimeError("scribe down")
        return await scribe(task, ctx)

    rt.register_agent(_spec("voice.jarvis", "JARVIS", "coordinator", ("conversation.handle", "task.coordinate")), VoiceAgent())
    rt.register_agent(_spec("research.athena", "Athena", "research", ("research.deep",)), athena)
    rt.register_agent(_spec("planning.planner", "Planner", "planning", ("planning.breakdown",)), plan)
    rt.register_agent(_spec("documentation.scribe", "Scribe", "documentation", ("documentation.write",)), write)
    return rt, seen


def _run(rt, prompt=PROMPT):
    req = TaskRequest(prompt=prompt, capabilities=("conversation.handle",), target_agent_id="voice.jarvis", requested_by="user")
    return asyncio.run(rt.run_task(req))


def _ok(n=2, level="search_snippets_not_independently_verified", **extra):
    return {"summary": "Athena research brief: x\n\nDump line 1\nDump line 2", "sources": _sources(n),
            "evidence_level": level, **extra}


def _empty(**extra):
    out = {"summary": "Athena research attempt: x\n\nStatus: INSUFFICIENT EVIDENCE\nNo usable source URLs were returned by Scout.\n\n"
                      "Queries attempted:\n- q one\n- q two\n\nSearch failures / limitations:\n- q one: rate limited",
           "queries": ["q one", "q two"], "failures": ["q one: rate limited"], "sources": [],
           "evidence_level": "no_retrieved_evidence", "research_status": "insufficient_evidence"}
    out.update(extra)
    return out


def _head(text):
    return text.split("--- Technical details ---")[0]


# ---- topic extraction -------------------------------------------------------

@pytest.mark.parametrize("prompt,topic", [
    (PROMPT, "spaced repetition for exams"),
    ("Please research secure local notes storage, then make a plan and write a report", "secure local notes storage"),
    ("Investigate how vaccines work. Then create a roadmap. Finally write a brief.", "how vaccines work"),
    ("Analyze solar panel payback and then build a checklist and finally draft a proposal", "solar panel payback"),
    ("compare Postgres and SQLite; next create a plan; finally write a report", "Postgres and SQLite"),
    ("Could you research  GPU   pricing\nthen plan then report", "GPU pricing"),
])
def test_chain_topic_strips_verbs_and_later_stages(prompt, topic):
    assert pr.chain_topic(prompt) == topic


def test_chain_topic_falls_back_and_is_bounded():
    assert pr.chain_topic("") == "your topic"
    assert pr.chain_topic("then do things") == "then do things"[:120]
    assert len(pr.chain_topic("research " + "a" * 500)) == 120


# ---- readable answer --------------------------------------------------------

def test_readable_answer_leads_with_findings_plan_report_then_details():
    rt, _ = _chain(_ok(3))
    out = str(_run(rt).output)
    assert out.startswith("Research, plan and report: spaced repetition for exams")
    positions = [out.index(m) for m in ("What I found:", "How far to trust this:", "## Plan", "## Report draft", "--- Technical details ---")]
    assert positions == sorted(positions)


def test_technical_details_hold_the_audit_trail_last():
    rt, _ = _chain(_ok())
    out = str(_run(rt).output)
    tech = out.split("--- Technical details ---")[1]
    assert "Athena -> Planner -> Scribe" in tech and "Parent task:" in tech and "Child tasks:" in tech
    assert "Dump line 1" in tech and "Audit note" in tech
    head = _head(out)
    for leak in ("Parent task:", "Child tasks:", "Stage status:", "Dump line", "Audit note"):
        assert leak not in head


def test_answer_is_much_shorter_than_the_old_dump():
    big = _ok(2)
    big["summary"] = "Athena research brief: x\n" + "\n".join(f"Provenance line {i}: " + "x" * 60 for i in range(80))
    rt, _ = _chain(big)
    out = str(_run(rt).output)
    assert len(_head(out)) < 2500


def test_only_top_three_sources_shown_and_rest_counted():
    rt, _ = _chain(_ok(6))
    head = _head(str(_run(rt).output))
    assert "Source 3" in head and "Source 4" not in head
    assert "3 more sources" in head


def test_snippet_is_cut_to_first_sentence():
    rt, _ = _chain(_ok(1))
    head = _head(str(_run(rt).output))
    assert "Finding 1 is solid." in head and "Extra detail 1" not in head


def test_trust_line_says_snippets_were_not_opened():
    rt, _ = _chain(_ok(2))
    assert "not pages Jarvis opened" in _head(str(_run(rt).output))


def test_trust_line_changes_when_provider_extracted_content():
    srcs = _sources(2)
    srcs[0]["page_content"] = "Full extracted page text"
    rt, _ = _chain({"summary": "s", "sources": srcs, "evidence_level": "extracted"})
    head = _head(str(_run(rt).output))
    assert "came from the search provider" in head and "not pages Jarvis opened" not in head


def test_partial_failures_are_mentioned():
    prov = [{"query": "a", "status": "complete"}, {"query": "b", "status": "failed"}, {"query": "c", "status": "partial"}]
    rt, _ = _chain(_ok(2, query_provenance=prov))
    assert "2 of the searches failed" in _head(str(_run(rt).output))


def test_no_failure_line_when_all_searches_worked():
    prov = [{"query": "a", "status": "complete"}]
    rt, _ = _chain(_ok(2, query_provenance=prov))
    assert "searches failed" not in str(_run(rt).output)


# ---- plan built from sources, not from the research dump ---------------------

def test_plan_steps_come_from_sources_and_are_not_dump_lines():
    rt, seen = _chain(_ok(2))
    out = str(_run(rt).output)
    plan = out.split("## Plan")[1].split("## Report draft")[0]
    assert "Read: Source 1" in plan and "Read: Source 2" in plan
    assert "Dump line" not in plan and "Scope and limitations" not in plan
    assert "Your plan: spaced repetition for exams" in plan


def test_planner_gets_a_short_prompt_with_goal_and_tasks_in_context():
    rt, seen = _chain(_ok(3))
    _run(rt)
    task = seen["planner"][0]
    assert "Dump line" not in task.prompt and "\n" not in task.prompt
    assert task.context["goal"] == "spaced repetition for exams"
    assert len(task.context["tasks"]) == 6
    assert "Dump line 1" in task.context["research_findings"]  # findings still handed over in context


def test_planner_prompt_never_splits_on_then():
    rt, seen = _chain(_ok(1))
    _run(rt)
    assert " then " not in seen["planner"][0].prompt.lower()


def test_five_steps_when_one_source_and_six_when_three():
    for n, steps in ((1, 4), (2, 5), (3, 6), (9, 6)):
        rt, _ = _chain(_ok(n))
        out = str(_run(rt).output)
        assert f"{steps} steps, in order." in out, n


def test_source_titles_with_blank_names_fall_back_to_url():
    rt, seen = _chain({"summary": "s", "sources": [{"title": "", "url": "https://example.org/a", "snippet": ""}],
                       "evidence_level": "x"})
    out = str(_run(rt).output)
    assert "Read: https://example.org/a" in out


def test_scribe_summary_is_clean_not_a_dump():
    rt, seen = _chain(_ok(2))
    out = str(_run(rt).output)
    scribe_ctx = seen["scribe"][0].context
    assert scribe_ctx["project_summary"].startswith("Research on spaced repetition for exams: 2 sources")
    assert "Dump line" not in scribe_ctx["project_summary"]
    assert any("Planner output:" in item for item in scribe_ctx["source_material"])
    assert scribe_ctx["source_material"][0].startswith("Athena research brief")


def test_report_draft_footer_is_plain():
    rt, _ = _chain(_ok(2))
    out = str(_run(rt).output)
    report = out.split("## Report draft")[1].split("--- Technical details ---")[0]
    assert "Nothing was sent or saved" in report and "Draft only" not in report


def test_plan_is_still_labelled_not_executed():
    rt, _ = _chain(_ok(2))
    assert "nothing has been run" in str(_run(rt).output)


# ---- the no-evidence path ----------------------------------------------------

def test_no_evidence_says_so_plainly():
    rt, _ = _chain(_empty())
    out = str(_run(rt).output)
    assert "No sources were found" in out
    assert "did not make a plan or a report" in out


def test_no_evidence_never_runs_planner_or_scribe():
    rt, seen = _chain(_empty())
    _run(rt)
    assert seen["athena"] == 1 and seen["planner"] == [] and seen["scribe"] == []


def test_no_evidence_does_not_turn_queries_into_steps_or_bullets():
    rt, _ = _chain(_empty())
    out = str(_run(rt).output)
    head = _head(out)
    assert "[ ]" not in out and "## Plan" not in out and "## Report draft" not in out
    assert "q one" not in head and "q two" not in head
    assert "Key Points" not in out


def test_no_evidence_queries_only_in_technical_details():
    rt, _ = _chain(_empty())
    tech = str(_run(rt).output).split("--- Technical details ---")[1]
    assert "Searches tried: q one; q two" in tech and "rate limited" in tech


def test_no_evidence_is_a_successful_honest_task_not_a_crash():
    rt, _ = _chain(_empty())
    assert _run(rt).status is TaskStatus.SUCCEEDED


@pytest.mark.parametrize("variant", [
    {"evidence_level": "unspecified", "research_status": "insufficient_evidence"},
    {"evidence_level": "no_retrieved_evidence", "research_status": ""},
    {"evidence_level": "unspecified", "research_status": ""},  # only the text says so
])
def test_no_evidence_detected_from_any_signal(variant):
    rt, seen = _chain(_empty(**variant))
    out = str(_run(rt).output)
    assert "No sources were found" in out and seen["planner"] == []


def test_no_evidence_as_plain_string_output():
    rt, seen = _chain("Athena research attempt: x\n\nStatus: INSUFFICIENT EVIDENCE\n- q one")
    out = str(_run(rt).output)
    assert "No sources were found" in out and seen["planner"] == []


def test_no_evidence_with_missing_optional_fields():
    rt, seen = _chain({"summary": "Status: INSUFFICIENT EVIDENCE", "sources": []})
    out = str(_run(rt).output)
    assert "No sources were found" in out and "Searches tried" not in out


def test_context_only_research_still_plans():
    rt, seen = _chain({"summary": "Based on the notes you supplied: do X.", "sources": [],
                       "evidence_level": "user_supplied_context_only"})
    out = str(_run(rt).output)
    assert "No sources were found" not in out and len(seen["planner"]) == 1
    assert "## Plan" in out


def test_sources_present_beat_an_insufficient_label():
    rt, seen = _chain(_ok(2, research_status="insufficient_evidence"))
    out = str(_run(rt).output)
    assert len(seen["planner"]) == 1 and "No sources were found" not in out


def test_empty_summary_still_stops_with_old_message():
    rt, seen = _chain({"summary": "", "sources": []})
    assert "returned no usable research output" in str(_run(rt).output)
    assert seen["planner"] == []


# ---- failures stay honest ------------------------------------------------------

def test_athena_failure_stops_the_chain():
    rt, seen = _chain(None, athena_raises=True)
    out = str(_run(rt).output)
    assert "stopped at Athena research" in out and seen["planner"] == []


def test_planner_failure_stops_before_scribe():
    rt, seen = _chain(_ok(2), planner_raises=True)
    out = str(_run(rt).output)
    assert "stopped at Planner" in out and seen["scribe"] == []


def test_scribe_failure_is_reported():
    rt, seen = _chain(_ok(2), scribe_raises=True)
    assert "stopped at Scribe report" in str(_run(rt).output)


# ---- presentation helpers directly ---------------------------------------------

def test_format_no_evidence_handles_empty_inputs():
    text = pr.format_no_evidence("topic", [], [], "tech")
    assert "Searches tried" not in text and "Search failures" not in text and text.endswith("tech")


def test_format_no_evidence_truncates_huge_failure_lists():
    text = pr.format_no_evidence("t", ["q"], ["f" * 200] * 20, "x")
    assert len(text) < 2000


def test_format_chain_accepts_a_plain_text_plan():
    text = pr.format_chain("t", _sources(1), "1. do it", "Body\n\n---\nDraft only: x", "tech")
    assert "1. do it" in text and "Nothing was sent" in text


def test_format_chain_ignores_non_dict_sources():
    text = pr.format_chain("t", ["junk", None, *_sources(1)], {"steps": []}, "r", "tech")
    assert "Source 1" in text and "junk" not in text


def test_research_summary_singular_and_plural():
    assert "1 source found" in pr.research_summary("t", _sources(1))
    assert "3 sources found" in pr.research_summary("t", _sources(3))
    assert "Top sources" not in pr.research_summary("t", [])


# ---- real agents, stubbed search, offline ---------------------------------------

def _real_runtime(tmp_path, scout):
    rt = create_runtime(project_root=ROOT, registry_path=tmp_path / "registry.json")
    rt.register_agent(rt.registry.get("search.scout"), scout, replace=True)
    return rt


def test_real_athena_with_search_down_says_no_sources(tmp_path):
    async def scout(task, ctx):
        return {"results": [], "provider": "none", "retrieval_status": "failed", "error": "rate limited"}
    rt = _real_runtime(tmp_path, scout)
    out = str(_run(rt).output)
    assert "No sources were found" in out
    assert "[ ]" not in out and "## Plan" not in out
    assert "spaced repetition for exams official primary source" not in _head(out)


def test_real_athena_with_results_gives_short_readable_chain(tmp_path):
    async def scout(task, ctx):
        return {"results": [{"title": "Spacing effect review", "url": "https://example.org/spacing",
                             "snippet": "Spacing beats cramming. More.", "domain": "example.org"}],
                "provider": "stub", "retrieval_status": "complete"}
    rt = _real_runtime(tmp_path, scout)
    out = str(_run(rt).output)
    head = _head(out)
    assert "Spacing effect review" in head and "Read: Spacing effect review" in head
    assert "Scope and limitations" not in head and "Provenance" not in head
    assert "Athena -> Planner -> Scribe" in out


def test_real_chain_with_scout_crash_does_not_invent(tmp_path):
    async def scout(task, ctx):
        raise RuntimeError("boom")
    rt = _real_runtime(tmp_path, scout)
    out = str(_run(rt).output)
    assert "No sources were found" in out and "[ ]" not in out


def test_real_chain_two_prompts_in_a_row_stay_independent(tmp_path):
    state = {"n": 0}

    async def scout(task, ctx):
        state["n"] += 1
        if state["n"] <= 3:
            return {"results": [], "provider": "none", "retrieval_status": "failed", "error": "down"}
        return {"results": [{"title": "Later source", "url": "https://example.org/later", "snippet": "Ok."}],
                "provider": "stub", "retrieval_status": "complete"}
    rt = _real_runtime(tmp_path, scout)
    first = str(_run(rt).output)
    second = str(_run(rt).output)
    assert "No sources were found" in first
    assert "Later source" in second and "No sources were found" not in second
