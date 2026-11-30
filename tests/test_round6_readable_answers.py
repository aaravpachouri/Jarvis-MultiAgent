"""Round 6: answers are short, ordered and plain-language."""
from core import presentation as pr


def test_friendly_date():
    assert pr.friendly_date("2026-12-05") == "Sat 5 Dec"
    assert pr.friendly_date("soon") == "soon"


def test_plan_groups_by_day_and_hides_boilerplate():
    out = {
        "goal": "SAT prep", "deadline": "2026-12-05",
        "next_action": {"title": "Baseline for: SAT prep"},
        "steps": [
            {"title": "Baseline for: SAT prep", "effort": "small", "due_by": "2026-12-01",
             "deliverable": "Written goal", "verification": "x", "depends_on": []},
            {"title": "Day 1", "effort": "large", "due_by": "2026-12-01",
             "deliverable": "A reviewable output or recorded result for this step", "depends_on": [1]},
            {"title": "Day 2", "effort": "medium", "due_by": "2026-12-02", "deliverable": "", "depends_on": [2]},
        ],
        "risks": ["a", "b", "c", "d"],
    }
    text = pr.format_plan(out)
    assert text.count("By Tue 1 Dec") == 1 and "By Wed 2 Dec" in text
    assert "Depends on" not in text and "Verify:" not in text
    assert "Done when: Written goal" in text and "reviewable output" not in text
    assert "for: SAT prep" not in text
    assert "- d" not in text  # at most three risks


def test_notes_show_content():
    text = pr.format_notes({"summary": "Found 1 note.", "notes": [{"content": "call dentist", "created_at": "2026-11-30T10:00:00"}]})
    assert "call dentist" in text and "Mon 30 Nov" in text
    assert pr.format_notes({"summary": "none", "notes": []}) is None


def test_scribe_footer_is_plain():
    raw = "Hello\n\n---\nDraft only: Scribe did not write files.\nMissing context: `purpose_or_body_or_key_points`.\n"
    text = pr.format_scribe(raw)
    assert "Missing context" not in text and "Draft only" not in text
    assert "who it is for" in text and "Nothing was sent" in text


def test_research_leads_with_sources_then_details():
    raw = ("Athena research brief: how X works\n\nScope and limitations:\n- Source pages were not independently opened or verified by Athena in this pass.\n\n"
           "Evidence discovered:\n1. X explained\n   URL: https://example.org/x\n   Search snippet (discovery only): X is a thing. It does stuff.\n")
    text = pr.format_research(raw)
    assert text.startswith("Research: how X works")
    assert text.index("Most useful sources") < text.index("Technical details")
    assert "X is a thing." in text and "Most useful sources" in text.split("Technical details")[0] and "It does stuff" not in text.split("Technical details")[0]
    assert raw.strip() in text


def test_research_failure_is_plain():
    text = pr.format_research("Athena research attempt: q\n\nStatus: INSUFFICIENT EVIDENCE\n")
    assert "not going to guess" in text


def test_failure_message_has_next_step():
    text = pr.friendly_failure("Scout", "failed", "Provider returned no valid, unique source links")
    assert "What to try" in text
