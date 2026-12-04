"""Tests for the learned routing advisor, eval harness and unrouted fallback."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import learned_router
from core.bootstrap import create_runtime
from core.contracts import TaskRequest
from core.router import CapabilityRouter

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def registry():
    return create_runtime(project_root=ROOT).registry


def test_weights_load_and_cover_agents():
    model = learned_router.load_default()
    assert model is not None
    assert {"planning.planner", "none"} <= set(model.classes)


@pytest.mark.parametrize("prompt", ["hello", "thanks!", "how are you", "good night", "tell me a joke", "what can you do"])
def test_small_talk_stays_unrouted(registry, prompt):
    assert CapabilityRouter(registry).route(prompt, limit=1) == []


def test_learned_never_overrides_keyword_match(registry):
    prompt = "Make me a study schedule for physics"
    with_model = CapabilityRouter(registry).route(prompt, limit=1)
    rules_only = CapabilityRouter(registry, learned=None).route(prompt, limit=1)
    assert with_model[0].agent_id == rules_only[0].agent_id
    assert not any(t.startswith("learned:") for t in with_model[0].matched_terms)


def test_learned_fills_gap_and_is_marked(registry):
    prompt = "Arrange my study sessions across the next fortnight"
    assert CapabilityRouter(registry, learned=None).route(prompt, limit=1) == []
    match = CapabilityRouter(registry).route(prompt, limit=1)
    assert match and match[0].agent_id == "planning.planner"
    assert match[0].matched_terms[0].startswith("learned:")


def test_learned_never_routes_to_quant_or_front_door(registry):
    model = learned_router.load_default()
    for prompt in ["Show me the price of Wipro shares", "How is the crypto market today", "Backtest an RSI strategy"]:
        advice = model.advise(prompt)
        assert advice is None or advice[0] not in learned_router.NEVER_ROUTE


def test_minimum_score_disables_learned_fallback(registry):
    assert CapabilityRouter(registry).route("Help me divide my time between maths, English and coding", minimum_score=5.0) == []


def test_missing_weights_means_no_advice(tmp_path, monkeypatch):
    monkeypatch.setattr(learned_router, "WEIGHTS_PATH", tmp_path / "nope.json")
    learned_router.load_default.cache_clear()
    try:
        assert learned_router.load_default() is None
    finally:
        monkeypatch.undo()
        learned_router.load_default.cache_clear()


async def test_front_door_degrades_gracefully_when_model_is_down():
    runtime = create_runtime(project_root=ROOT)
    for prompt in ["I'm so tired", "asdf qwerty zzz"]:
        result = await runtime.run_task(TaskRequest(prompt=prompt, target_agent_id="voice.jarvis", requested_by="user"))
        assert result.succeeded
        assert "did not do anything" in result.output


async def test_front_door_uses_learned_advisor_when_model_is_down():
    runtime = create_runtime(project_root=ROOT)
    result = await runtime.run_task(TaskRequest(
        prompt="Arrange my study sessions across the next fortnight",
        target_agent_id="voice.jarvis", requested_by="user"))
    assert result.succeeded
    assert "Planner" in result.output


def test_first_run_file_is_frozen_for_blind_sets():
    frozen = json.loads((ROOT / "evaluation" / "first_run.json").read_text(encoding="utf-8"))
    assert frozen["routing_blind_01"]["first_run_accuracy"] == 0.5842
    assert frozen["routing_blind_02"]["first_run_accuracy"] == 0.4848
    assert frozen["behavior:memory_intents_01"]["first_run_accuracy"] == 0.5345


def test_labelled_sets_use_known_agent_ids(registry):
    from evaluation.routing_eval import SETS_DIR, load_set

    known = {spec.agent_id for spec in registry.list()} | {"none"}
    for path in SETS_DIR.glob("routing_*.txt"):
        for label, prompt in load_set(path):
            assert label in known and prompt


async def test_memory_behaviour_suites_stay_high():
    from evaluation.behavior_eval import memory_01, memory_02

    assert (await memory_01())["accuracy"] >= 0.95
    assert (await memory_02())["accuracy"] >= 0.95


def test_memory_delete_requires_single_match(tmp_path):
    import asyncio
    from agents.memory_agent.agent import MemoryNotesAgent

    async def run():
        agent = MemoryNotesAgent(tmp_path / "n.json")
        for text in ["Remember that dentist is Friday", "Remember that dentist bill is 500"]:
            await agent(SimpleNamespace(prompt=text, context={}), None)
        out = await agent(SimpleNamespace(prompt="Delete the note about the dentist", context={}), None)
        assert out["deleted"] is False  # ambiguous: nothing deleted
        assert len(agent._read_all()) == 2

    asyncio.run(run())
