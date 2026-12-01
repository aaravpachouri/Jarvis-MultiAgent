"""Round 7: registry persistence, routing, capability matching and exclusion parsing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.bootstrap import create_runtime, discover_manifests, AGENTS_ROOT
from core.capability_match import best_capability_for_agent, rank_agent_capabilities
from core.contracts import AgentNotFoundError, AgentSpec, DuplicateAgentError
from core.policy import explicitly_excluded_agent_ids, missing_approvals, required_approvals
from core.registry import AgentRegistry
from core.router import CapabilityRouter, _stem
from tests.r7_helpers import req, spec


@pytest.fixture(scope="module")
def real_registry():
    reg = AgentRegistry()
    for _folder, s in discover_manifests(AGENTS_ROOT):
        reg.register(s)
    return reg


@pytest.fixture(scope="module")
def router(real_registry):
    return CapabilityRouter(real_registry)


def top(router, prompt, **kw):
    m = router.route(prompt, **kw)
    return m[0].agent_id if m else None


# ---- registry --------------------------------------------------------------

def test_registry_persists_and_reloads_identically(tmp_path):
    path = tmp_path / "reg" / "agents.json"
    reg = AgentRegistry(path)
    reg.register(spec("persist.a", caps=("c1",), tags=("T",), requires_approval_for=("external_send",)))
    reloaded = AgentRegistry(path)
    got = reloaded.get("PERSIST.A")
    assert got.tags == ("t",) and got.requires_approval_for == ("external_send",) and len(reloaded) == 1


def test_registry_rolls_back_when_persistence_fails(tmp_path):
    blocker = tmp_path / "f"
    blocker.write_text("x")
    reg = AgentRegistry(blocker / "agents.json")
    with pytest.raises(Exception):
        reg.register(spec("lost.a"))
    assert len(reg) == 0


def test_registry_replace_rollback_restores_previous_spec(tmp_path, monkeypatch):
    reg = AgentRegistry(tmp_path / "r.json")
    reg.register(spec("keep.a", description="original"))
    monkeypatch.setattr(reg, "_persist_locked", lambda: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        reg.register(spec("keep.a", description="changed"), replace=True)
    assert reg.get("keep.a").description == "original"


def test_corrupt_registry_file_is_reported_not_silently_emptied(tmp_path):
    path = tmp_path / "r.json"
    path.write_text("{not json")
    with pytest.raises(ValueError, match="Could not load agent registry"):
        AgentRegistry(path)
    path.write_text(json.dumps({"not": "a list"}))
    with pytest.raises(ValueError):
        AgentRegistry(path)


def test_registry_file_with_duplicate_ids_is_rejected(tmp_path):
    path = tmp_path / "r.json"
    one = spec("same.id").to_dict()
    path.write_text(json.dumps([one, one]))
    with pytest.raises(ValueError, match="Duplicate"):
        AgentRegistry(path)


def test_unregister_unknown_and_get_unknown_raise_agent_not_found():
    reg = AgentRegistry()
    with pytest.raises(AgentNotFoundError):
        reg.unregister("nobody")
    with pytest.raises(AgentNotFoundError):
        reg.get("nobody")
    reg.register(spec("a.one"))
    with pytest.raises(DuplicateAgentError):
        reg.register(spec("a.one"))


def test_registry_list_is_sorted_by_name_case_insensitively():
    reg = AgentRegistry()
    for aid, name in (("z.z", "zed"), ("a.a", "Beta"), ("m.m", "alpha")):
        reg.register(spec(aid, name=name))
    assert [a.name for a in reg.list()] == ["alpha", "Beta", "zed"]


def test_find_by_capabilities_ranks_by_overlap_in_any_mode():
    reg = AgentRegistry()
    reg.register(spec("one.hit", caps=("a",)))
    reg.register(spec("two.hit", caps=("a", "b")))
    reg.register(spec("off", caps=("z",), enabled=False))
    ids = [s.agent_id for s in reg.find_by_capabilities(["a", "b"], match_all=False)]
    assert ids == ["two.hit", "one.hit"]
    assert reg.find_by_capabilities("a", limit=0) == []
    assert reg.supports("two.hit", " B ")


# ---- bootstrap -------------------------------------------------------------

def test_every_manifest_is_valid_unique_and_runtime_boots(tmp_path):
    manifests = discover_manifests(AGENTS_ROOT)
    ids = [s.agent_id for _, s in manifests]
    assert len(ids) == len(set(ids)) >= 10
    rt = create_runtime(registry_path=tmp_path / "reg.json")
    assert rt.executable_agent_ids() <= set(ids)
    assert "memory.notes" in rt.executable_agent_ids() and "planning.planner" in rt.executable_agent_ids()


def test_stale_persisted_registry_cannot_weaken_manifest_approvals(tmp_path):
    reg_path = tmp_path / "reg.json"
    forge = next(s for _, s in discover_manifests(AGENTS_ROOT) if s.agent_id == "coding.forge")
    stale = {**forge.to_dict(), "requires_approval_for": []}
    reg_path.write_text(json.dumps([stale]))
    rt = create_runtime(registry_path=reg_path)
    assert set(rt.registry.get("coding.forge").requires_approval_for) == set(forge.requires_approval_for)
    assert "production_write" in rt.registry.get("coding.forge").requires_approval_for


def test_manifest_discovery_rejects_duplicate_agent_ids(tmp_path):
    for folder in ("one", "two"):
        d = tmp_path / folder
        d.mkdir()
        (d / "manifest.json").write_text(json.dumps({
            "agent_id": "dup.id", "name": "D", "role": "r", "description": "d", "capabilities": ["c"]}))
    with pytest.raises(ValueError, match="Duplicate agent ID"):
        discover_manifests(tmp_path)


# ---- router ----------------------------------------------------------------

def test_stemmer_collapses_common_inflections_but_leaves_short_words():
    assert _stem("planning") == _stem("plans") == _stem("plan") == "plan"
    assert _stem("is") == "is" and _stem("bus") == "bus"


def test_router_empty_and_blank_prompts_route_nowhere(router):
    assert router.route("") == [] and router.route("   ") == [] and router.route(None) == []
    assert router.route("plan my week", limit=0) == []


def test_router_picks_planner_for_study_plan_and_memory_for_reminder(router):
    assert top(router, "Make me a 6 day study plan for my SAT on December 5") == "planning.planner"
    assert top(router, "Remind me to submit the recommendation form tomorrow") == "memory.notes"


def test_router_prefers_multiword_phrases_over_single_keywords(router):
    # "draft an email" (3 points) should beat any single stray keyword
    assert top(router, "draft an email to my counsellor about the plan") == "documentation.scribe"


def test_router_sends_stack_trace_to_forge_and_deploy_to_launch(router):
    assert top(router, "I get a KeyError stack trace when I run my script") == "coding.forge"
    assert top(router, "deploy this to vercel and run a health check") == "deployment.launch"


def test_router_market_questions_go_to_quant_not_scout(router):
    assert top(router, "what are the top gainers and losers on nifty today") == "trading.quant"


def test_router_exclude_removes_candidates_and_executable_breaks_ties(router):
    prompt = "research the impact of sleep on SAT scores"
    first = top(router, prompt)
    assert first == "research.athena"
    assert top(router, prompt, exclude=("research.athena",)) != "research.athena"
    reg = AgentRegistry()
    reg.register(spec("tie.a", name="Alpha", caps=("zzz",)))
    reg.register(spec("tie.b", name="Beta", caps=("zzz",)))
    r = CapabilityRouter(reg)
    assert [m.agent_id for m in r.route("zzz", minimum_score=0.5)] == ["tie.a", "tie.b"]
    assert [m.agent_id for m in r.route("zzz", minimum_score=0.5, executable_ids={"tie.b"})] == ["tie.b", "tie.a"]


def test_router_minimum_score_filters_weak_matches(router):
    weak = router.route("banana", minimum_score=1.0)
    assert weak == []
    assert router.route("plan", minimum_score=100.0) == []


def test_router_hyphen_slash_and_case_do_not_change_the_route(router):
    a = top(router, "STEP-BY-STEP guide please")
    b = top(router, "step by step guide please")
    assert a == b == "planning.planner"


def test_router_results_are_limited_and_sorted_by_score(router):
    matches = router.route("research and plan and deploy and write an email about stocks", limit=3)
    assert len(matches) <= 3
    assert [m.score for m in matches] == sorted((m.score for m in matches), reverse=True)


def test_router_matched_terms_are_reported_and_unique(router):
    m = router.route("make a plan and a plan and a plan")[0]
    assert len(m.matched_terms) == len(set(m.matched_terms))


def test_router_ignores_disabled_agents():
    reg = AgentRegistry()
    reg.register(spec("off.a", caps=("magicword",), enabled=False))
    assert CapabilityRouter(reg).route("magicword") == []


def test_router_top_agent_handles_empty_list():
    assert CapabilityRouter.top_agent([]) is None


# ---- capability matcher ----------------------------------------------------

AGENTS = [
    {"agent_id": "code.fixer", "name": "Fixer", "role": "debugger", "description": "debugs failing python tests",
     "capabilities": ["code.debug", "code.write"], "routing_keywords": ["bug"],
     "functions": [{"capability": "code.debug", "description": "Debug failing tests"},
                   {"capability": "code.write", "description": "Write new modules"}]},
    {"agent_id": "doc.writer", "name": "Writer", "role": "documentation", "description": "writes docs and reports",
     "capabilities": ["documentation.write"], "routing_keywords": ["readme"]},
]


def test_capability_match_picks_the_agent_whose_manifest_covers_the_step():
    ranked = rank_agent_capabilities("Debug the failing tests in the parser", AGENTS)
    assert ranked and ranked[0][1] == "code.fixer" and ranked[0][2] == "code.debug"


def test_capability_match_returns_nothing_for_unrelated_or_empty_text():
    assert rank_agent_capabilities("", AGENTS) == []
    assert rank_agent_capabilities("bake sourdough bread", AGENTS) == []


def test_best_capability_prefers_leading_action_verb():
    assert best_capability_for_agent("Write the new parser module", AGENTS[0]) == "code.write"
    assert best_capability_for_agent("Debug the parser crash", AGENTS[0]) == "code.debug"
    assert best_capability_for_agent("paint a mural", AGENTS[0]) == ""


def test_capability_match_ignores_malformed_agent_entries():
    junk = [{"agent_id": "", "capabilities": ["a"]}, {"agent_id": "x", "capabilities": "notalist"}, {"capabilities": []}]
    assert rank_agent_capabilities("write a readme", junk + AGENTS)[0][1] == "doc.writer"


# ---- policy ----------------------------------------------------------------

AGENT_SET = [
    spec("coding.forge", name="Forge"), spec("planning.planner", name="Planner"),
    spec("documentation.scribe", name="Scribe", metadata={"aliases": ["the writer"]}),
    spec("trading.quant", name="Quant"),
]


def excluded(prompt, inherited=None):
    return set(explicitly_excluded_agent_ids(prompt, AGENT_SET, inherited))


def test_exclusion_parses_lists_of_agents_after_one_verb():
    assert excluded("Draft it. Do not invoke Forge, Quant or the writer.") == {"coding.forge", "trading.quant", "documentation.scribe"}


def test_exclusion_without_clause_and_plain_mentions():
    assert excluded("Plan this without Quant") == {"trading.quant"}
    assert excluded("Ask Forge to fix it") == set()


def test_exclusion_only_reads_the_clause_it_belongs_to():
    assert excluded("Never use Planner. Forge is fine to use.") == {"planning.planner"}


def test_exclusion_inherited_ids_survive_and_prompt_lists_are_accepted():
    assert excluded(["hello", "don't send to Scribe"], inherited=["coding.forge"]) == {"coding.forge", "documentation.scribe"}


def test_exclusion_matches_whole_words_only():
    assert excluded("do not use Forgery tools") == set()


def test_required_approvals_combine_capability_and_declared_action():
    s = spec("pay.agent", caps=("paid_resource_create", "anything"), requires_approval_for=("custom.act",))
    r = req("x", capabilities=("paid_resource_create",), context={"requested_actions": ["custom.act", "live_order", "unknown"]})
    assert required_approvals(s, r) == ("custom.act", "live_order", "paid_resource_create")
    assert missing_approvals(s, r) == ("custom.act", "live_order", "paid_resource_create")
    ok = req("x", capabilities=("paid_resource_create",),
             context={"requested_actions": ["custom.act", "live_order"], "approved_actions": ("custom.act", "live_order", "paid_resource_create")})
    assert missing_approvals(s, ok) == ()
