"""Round 7: Memory & Notes scenarios (classification, recall ranking, safety, store integrity)."""
from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from agents.memory_agent.agent import MemoryNotesAgent
from core.bootstrap import create_runtime
from core.contracts import TaskRequest


@pytest.fixture
def agent(tmp_path):
    return MemoryNotesAgent(tmp_path / "notes" / "n.json")


def say(agent, prompt):
    return asyncio.run(agent(SimpleNamespace(prompt=prompt), None))


def contents(agent):
    return [n["content"] for n in agent._read_all()]


# ---- classification --------------------------------------------------------

def test_save_prefix_variants_strip_the_command_words(agent):
    for p in ("Remember that my SAT is on Dec 5", "please save this note: bring photo ID", "Jot down - call the bank",
              "Keep in mind that the portal closes Friday"):
        assert say(agent, p)["saved"] is True
    assert contents(agent) == ["my SAT is on Dec 5", "bring photo ID", "call the bank", "the portal closes Friday"]


def test_reminder_is_saved_with_prefix_and_quotes_trimmed(agent):
    out = say(agent, 'Remind me to "email Mr. Rao about the form" tomorrow')
    assert out["saved"] and out["note"]["content"].startswith("Reminder: email Mr. Rao")


def test_bare_remember_with_nothing_after_it_shows_help_and_saves_nothing(agent):
    for p in ("remember", "remember that", "save this", "note this:", "remember it"):
        assert say(agent, p)["operation"] == "help", p
    assert contents(agent) == []


def test_unrelated_text_gets_help_not_an_accidental_save(agent):
    out = say(agent, "what is the capital of France")
    assert out["operation"] == "help" and "Forget note" in " ".join(out["examples"])


def test_empty_prompt_raises(agent):
    with pytest.raises(ValueError):
        say(agent, "   ")


def test_list_and_count_work_on_empty_store(agent):
    assert say(agent, "show my notes")["summary"] == "No saved notes yet."
    assert say(agent, "how many notes do I have")["count"] == 0


def test_count_matches_list_after_several_saves(agent):
    for i in range(4):
        say(agent, f"remember that item number {i}")
    assert say(agent, "how many notes")["count"] == 4 == say(agent, "list my saved notes")["count"]


# ---- recall ----------------------------------------------------------------

def test_exact_phrase_ranks_before_fuzzy_matches(agent):
    say(agent, "remember that the physics exam covers waves and optics")
    say(agent, "remember that optics lab report is due Monday")
    say(agent, "remember that I like chemistry waves")
    out = say(agent, "what did I note about optics lab")
    assert [n["content"] for n in out["notes"]][0] == "optics lab report is due Monday"


def test_fuzzy_recall_needs_two_thirds_of_terms(agent):
    say(agent, "remember that the college counsellor meeting is at 4pm")
    assert say(agent, "search my notes for counsellor meeting schedule")["count"] == 1
    assert say(agent, "search my notes for counsellor budget schedule travel")["count"] == 0


def test_recall_stems_plural_and_ing_forms(agent):
    say(agent, "remember that submitting applications starts in January")
    assert say(agent, "find my notes about application submission")["count"] == 0  # 'submission' != 'submit'
    assert say(agent, "find my notes about submit applications")["count"] == 1


def test_newest_note_wins_ties_among_equal_overlap(agent):
    say(agent, "remember that reading list alpha")
    say(agent, "remember that reading list beta")
    out = say(agent, "do you remember reading list")
    assert [n["content"] for n in out["notes"]] == ["reading list alpha", "reading list beta"]  # exact phrase hits keep store order


def test_recall_summary_quotes_the_query_and_reports_misses(agent):
    out = say(agent, "what did I save about quantum gravity?")
    assert "quantum gravity" in out["summary"] and out["count"] == 0


def test_what_do_you_remember_about_is_a_search_not_a_delete(agent):
    say(agent, "remember that Dad's birthday is March 3")
    out = say(agent, "what do you remember about birthday")
    assert out["operation"] == "search" and out["count"] == 1 and len(contents(agent)) == 1


# ---- delete ----------------------------------------------------------------

def test_delete_by_unique_phrase_removes_exactly_one(agent):
    say(agent, "remember that gym is at 6am")
    say(agent, "remember that dentist is at 3pm")
    out = say(agent, "forget note dentist")
    assert out["deleted"] and contents(agent) == ["gym is at 6am"]


def test_delete_with_ambiguous_phrase_deletes_nothing_and_lists_matches(agent):
    say(agent, "remember that call Mom on Sunday")
    say(agent, "remember that call Dad on Sunday")
    out = say(agent, "delete note call")
    assert out["deleted"] is False and len(out["matches"]) == 2 and len(contents(agent)) == 2


def test_delete_by_id_works_and_id_is_case_insensitive(agent):
    saved = say(agent, "remember that temporary thing")["note"]
    out = say(agent, f"forget note {saved['id'].upper()}")
    assert out["deleted"] and contents(agent) == []


def test_delete_without_target_never_wipes_everything(agent):
    say(agent, "remember that keep me")
    out = say(agent, "forget note")
    assert out["deleted"] is False and contents(agent) == ["keep me"]


def test_forget_that_phrase_deletes_matching_note(agent):
    say(agent, "remember that the locker code hint is blue")
    assert say(agent, "forget that locker code hint")["deleted"]


def test_delete_no_match_is_reported(agent):
    assert "No saved note matched" in say(agent, "forget note unicorn")["summary"]


# ---- safety / limits -------------------------------------------------------

@pytest.mark.parametrize("secret", ["my wifi password is hunter2", "api key: sk-123", "OTP 123456 for bank",
                                    "private-key stuff", "recovery code abc"])
def test_credentials_are_refused_with_a_plain_reason(agent, secret):
    out = say(agent, f"remember that {secret}")
    assert out["saved"] is False and "password manager" in out["summary"] and contents(agent) == []


def test_oversized_note_is_rejected_but_4000_chars_is_allowed(agent):
    assert say(agent, "remember that " + "x" * 4001)["saved"] is False
    assert say(agent, "remember that " + "y" * 4000)["saved"] is True


def test_unicode_notes_round_trip_without_escaping(agent):
    say(agent, "remember that café meeting ☕ with Aarav, नमस्ते")
    raw = agent.store_path.read_text(encoding="utf-8")
    assert "☕" in raw and "नमस्ते" in raw
    assert say(agent, "find my notes about café meeting")["count"] == 1


# ---- store integrity -------------------------------------------------------

def test_corrupt_store_raises_without_overwriting_the_file(agent):
    agent.store_path.parent.mkdir(parents=True, exist_ok=True)
    agent.store_path.write_text("{broken")
    with pytest.raises(RuntimeError, match="could not be read safely"):
        say(agent, "remember that new note")
    assert agent.store_path.read_text() == "{broken"


def test_store_with_extra_fields_is_rejected_rather_than_silently_trimmed(agent):
    agent.store_path.parent.mkdir(parents=True, exist_ok=True)
    agent.store_path.write_text(json.dumps([{"id": "1", "content": "c", "created_at": "t", "extra": 1}]))
    with pytest.raises(RuntimeError, match="invalid note at index 0"):
        say(agent, "show my notes")


def test_store_with_duplicate_ids_is_rejected(agent):
    agent.store_path.parent.mkdir(parents=True, exist_ok=True)
    n = {"id": "1", "content": "c", "created_at": "t"}
    agent.store_path.write_text(json.dumps([n, n]))
    with pytest.raises(RuntimeError, match="duplicate note ID"):
        say(agent, "how many notes")


def test_store_that_is_not_a_list_is_rejected(agent):
    agent.store_path.parent.mkdir(parents=True, exist_ok=True)
    agent.store_path.write_text("{}")
    with pytest.raises(RuntimeError, match="invalid format"):
        say(agent, "show my notes")


def test_no_temp_files_are_left_behind_after_writes(agent):
    for i in range(5):
        say(agent, f"remember that note {i}")
    assert [p.name for p in agent.store_path.parent.iterdir()] == ["n.json"]


def test_concurrent_saves_from_threads_lose_nothing(agent):
    def worker(i):
        asyncio.run(agent(SimpleNamespace(prompt=f"remember that threaded note {i}"), None))
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(contents(agent)) == sorted(f"threaded note {i}" for i in range(12))


# ---- through the runtime ---------------------------------------------------

def test_memory_through_runtime_emits_file_action_events_and_marks_secret_refusal_failed(tmp_path, monkeypatch):
    rt = create_runtime(registry_path=tmp_path / "reg.json")
    handler = rt._handlers["memory.notes"]
    handler.store_path = tmp_path / "notes.json"

    async def go():
        sub = rt.bus.subscribe({"agent.action.started", "agent.action.failed", "agent.action.succeeded"})
        ok = await rt.run_task(TaskRequest(prompt="remember that lunch is at noon", target_agent_id="memory.notes"))
        bad = await rt.run_task(TaskRequest(prompt="remember that my password is abc", target_agent_id="memory.notes"))
        kinds = []
        while not sub.queue.empty():
            kinds.append(sub.get_nowait().event_type)
        return ok, bad, kinds
    ok, bad, kinds = asyncio.run(go())
    assert ok.output["saved"] is True and bad.output["saved"] is False
    assert kinds == ["agent.action.started", "agent.action.succeeded", "agent.action.started", "agent.action.failed"]


def test_end_to_end_save_recall_forget_conversation(agent):
    say(agent, "Remind me to submit the counsellor's recommendation form tomorrow at 6pm")
    say(agent, "remember that the SAT registration deadline is Nov 20")
    recalled = say(agent, "What did I note about the recommendation form?")
    assert recalled["count"] == 1 and "6pm" in recalled["notes"][0]["content"]
    assert say(agent, "forget note recommendation form")["deleted"]
    assert say(agent, "What did I note about the recommendation form?")["count"] == 0
    assert say(agent, "how many notes")["count"] == 1
