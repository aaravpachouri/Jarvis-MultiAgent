"""Round 5: more everyday prompts route to a specialist; reminders save as notes."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.memory_agent.agent import MemoryNotesAgent
from core.bootstrap import create_runtime
from core.router import CapabilityRouter

ROOT = Path(__file__).resolve().parents[1]

ROUTES = [
    ("Translate this paragraph into French", "documentation.scribe"),
    ("Clean up this essay", "documentation.scribe"),
    ("Remind me to submit the form tomorrow", "memory.notes"),
    ("Jot down that the lab report is due Monday", "memory.notes"),
    ("What is the difference between TCP and UDP?", "research.athena"),
    ("Compare Python and Java", "research.athena"),
    ("Explain how photosynthesis works", "research.athena"),
    ("Who won the IPL last year?", "search.scout"),
    ("Find the best budget phone", "search.scout"),
    ("Help me prepare for my interview next Friday", "planning.planner"),
    ("Make a study schedule for my physics exam", "planning.planner"),
]
SMALL_TALK = ["hello", "thanks!", "How are you?", "What can you do?", "good morning"]


@pytest.fixture(scope="module")
def router():
    return CapabilityRouter(create_runtime(project_root=ROOT).registry)


@pytest.mark.parametrize(("prompt", "expected"), ROUTES)
def test_round5_prompts_route(router, prompt, expected):
    matches = router.route(prompt, limit=1)
    assert matches and matches[0].agent_id == expected


@pytest.mark.parametrize("prompt", SMALL_TALK)
def test_small_talk_still_unrouted(router, prompt):
    assert router.route(prompt, limit=1) == []


def test_market_prompts_still_go_to_quant(router):
    matches = router.route("What's the latest on Tesla stock", limit=1)
    assert matches[0].agent_id == "trading.quant"


async def _ask(agent, prompt):
    return await agent(SimpleNamespace(prompt=prompt, context={}), None)


async def test_reminder_is_saved_and_recalled(tmp_path):
    agent = MemoryNotesAgent(tmp_path / "n.json")
    await _ask(agent, "Remind me to submit the form tomorrow")
    listing = await _ask(agent, "Show my notes")
    assert "submit the form tomorrow" in str(listing)
    found = await _ask(agent, "What did I note about the form?")
    assert "submit the form" in str(found)


async def test_reminder_with_secret_is_refused(tmp_path):
    agent = MemoryNotesAgent(tmp_path / "n.json")
    await _ask(agent, "Remind me that my password is hunter2")
    assert "hunter2" not in str(await _ask(agent, "Show my notes"))
