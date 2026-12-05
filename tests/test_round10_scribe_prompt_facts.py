"""Scribe keeps the facts the user wrote in the request, and still invents nothing."""
import asyncio
from types import SimpleNamespace

from agents.documentation_agent.agent import DocumentationAgent


def run(prompt, context=None):
    task = SimpleNamespace(prompt=prompt, context=context or {})
    return asyncio.run(DocumentationAgent()(task, None))


def test_email_keeps_the_request_and_recipient():
    out = run("Draft an email to my physics teacher asking for an extension on the lab report due Friday")
    text = out["content"]
    assert "I'm writing to ask for an extension on the lab report due Friday." in text
    assert "Subject: Request: an extension on the lab report due Friday" in text
    assert "my physics teacher" in text
    assert "[topic/purpose]" not in text


def test_email_names_the_recipient_when_a_title_is_given():
    out = run("write to my mentor Dr. Rao thanking him for the recommendation letter")
    assert "Hello Dr. Rao," in out["content"]
    assert "Thank you for the recommendation letter." in out["content"]


def test_email_telling_someone_something():
    out = run("Draft an email to my landlord saying the heater is broken")
    assert "I wanted to let you know that the heater is broken." in out["content"]
    assert "Subject: The heater is broken" in out["content"]


def test_email_requesting_something():
    out = run("Write an email to my principal requesting leave on Monday for my SAT")
    assert "I'm writing to request leave on Monday for my SAT." in out["content"]


def test_email_flags_what_is_still_missing():
    out = run("Draft an email to my coach asking for a different practice slot")
    assert {"recipient_email_address", "sender_name"} <= set(out["missing_context"])
    assert "[Your name]" in out["content"]


def test_email_without_a_stated_purpose_stays_a_placeholder():
    out = run("Draft a professional email to the project team")
    assert "[topic/purpose]" in out["content"]
    assert out["missing_context"] == ["purpose_or_body_or_key_points"]


def test_supplied_context_still_wins_over_the_prompt():
    out = run(
        "Draft an email to my coach asking for a new slot",
        {"recipient": "coach@example.org", "subject": "Practice", "body": "Can we move to 6 pm?", "sender": "Aarav"},
    )
    assert "To: coach@example.org" in out["content"]
    assert "Subject: Practice" in out["content"]
    assert "Can we move to 6 pm?" in out["content"]
    assert "I'm writing to ask" not in out["content"]


def test_meeting_notes_split_decisions_and_actions():
    out = run("Write meeting notes for our robotics club meeting: we agreed to order parts and Riya will build the chassis")
    text = out["content"]
    assert "## Decisions" in text and "- order parts" in text
    assert "- [ ] Riya: build the chassis" in text
    assert "Meeting Notes: robotics club meeting" in text
    assert "our our" not in text and "the our" not in text


def test_meeting_notes_without_details_do_not_invent_any():
    out = run("Write meeting notes for the team sync")
    assert "## Decisions" not in out["content"] and "## Action Items" not in out["content"]
    assert "purpose_or_summary" in out["missing_context"]


def test_release_notes_use_the_changes_in_the_request():
    out = run("Write release notes for version 2.1 which adds dark mode and fixes login bug")
    text = out["content"]
    assert "# Release Notes 2.1" in text
    assert "- Added dark mode" in text and "- Fixed login bug" in text
    assert "test_results" in out["missing_context"]


def test_proposal_and_readme_titles_come_from_the_request():
    assert "# Proposal: school recycling project" in run("Write a proposal for a school recycling project")["content"]
    assert "# Weather app" in run("Create a README for my weather app")["content"]


def test_project_name_in_context_beats_a_title_guessed_from_the_prompt():
    out = run("Create a README for my app", {"project_name": "OpenSTEM Example"})
    assert "# OpenSTEM Example" in out["content"]
