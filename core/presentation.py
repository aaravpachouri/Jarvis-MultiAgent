"""Plain-language presentation helpers for agent answers.

Pure functions, no network and no model key needed. They turn structured agent
output into short, scannable text: the answer first, technical detail last.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Mapping

_GENERIC_DELIVERABLES = {
    "a reviewable output or recorded result for this step",
    "recorded verification results and unresolved gaps",
}
_EFFORT_WORDS = {"small": "short", "medium": "medium", "large": "long"}


def friendly_date(value: Any) -> str:
    """'2026-12-05' -> 'Sat 5 Dec'. Unparseable values come back unchanged."""
    text = str(value or "").strip()
    try:
        parsed = datetime.strptime(text[:10], "%Y-%m-%d").date()
    except ValueError:
        return text
    return f"{parsed.strftime('%a')} {parsed.day} {parsed.strftime('%b')}"


def _short_title(title: str, goal: str) -> str:
    """Drop the echoed goal ('... for: <goal>') and trim to the first clause."""
    cleaned = title.strip()
    if goal and goal in cleaned:
        cleaned = cleaned.split(" for: ")[0].strip()
    # "Baseline and setup: define the target, measure ..." -> keep the label, then the detail.
    return cleaned.rstrip(".")


def format_plan(output: Mapping[str, Any]) -> str:
    """Planner output as a day-by-day checklist with the next action on top."""
    steps = [s for s in (output.get("steps") or []) if s]
    goal = str(output.get("goal", "")).strip()
    lines = [f"Your plan: {goal}" if goal else "Your plan", ""]
    nxt = output.get("next_action")
    if isinstance(nxt, dict) and nxt.get("title"):
        lines.extend([f"Start here: {_short_title(str(nxt['title']), goal)}", ""])
    deadline = str(output.get("deadline") or "").strip()
    if deadline:
        lines.append(f"Deadline: {deadline} ({friendly_date(deadline)})")
    lines.append(f"{len(steps)} steps, in order.")
    current_due = None
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            lines.append(f"{index}. {step}")
            continue
        due = str(step.get("due_by") or "").strip()
        if due != current_due:
            current_due = due
            lines.extend(["", f"By {friendly_date(due)}" if due else "Steps"])
        title = _short_title(str(step.get("title") or step.get("action") or f"Step {index}"), goal)
        effort = _EFFORT_WORDS.get(str(step.get("effort") or "").lower(), "")
        lines.append(f"  [ ] {index}. {title}" + (f" ({effort})" if effort else ""))
        deliverable = str(step.get("deliverable", "")).strip()
        if deliverable and deliverable.lower() not in _GENERIC_DELIVERABLES:
            lines.append(f"        Done when: {deliverable}")
    risks = [str(r) for r in (output.get("risks") or []) if r]
    if risks:
        lines.extend(["", "Watch out for:"])
        lines.extend(f"- {r}" for r in risks[:3])
    status = str(output.get("execution_status", "")).strip()
    if status:
        lines.extend(["", f"Status: this is a plan only, nothing has been run ({status})."])
    lines.extend(["", "Tip: do the steps in order, and tick each one off before starting the next."])
    return "\n".join(lines)


def format_notes(output: Mapping[str, Any]) -> str | None:
    """Memory results that include the notes themselves, not just a count."""
    notes = output.get("notes")
    summary = str(output.get("summary", "")).strip()
    if not isinstance(notes, list) or not notes:
        return None
    lines = [summary, ""]
    for note in notes[:10]:
        content = str(note.get("content", "")).strip()
        created = friendly_date(note.get("created_at"))
        lines.append(f"- {content}" + (f"  (saved {created})" if created else ""))
    if len(notes) > 10:
        lines.append(f"...and {len(notes) - 10} more.")
    return "\n".join(lines)


def format_scribe(content: str) -> str:
    """Make Scribe's footer say what to do next instead of listing field names."""
    text = content.rstrip()
    missing_match = re.search(r"Missing context: ([^\n]+)", text)
    text = re.sub(r"\n?---\nDraft only:[^\n]*", "", text)
    text = re.sub(r"\n?Missing context: [^\n]+", "", text).rstrip()
    notes = ["", "---", "This is a draft. Nothing was sent or saved."]
    if missing_match:
        fields = re.findall(r"`([^`]+)`", missing_match.group(1))
        asks = {
            "purpose_or_body_or_key_points": "who it is for and what you want to say",
            "source_material_or_key_points": "the notes or key points to include",
        }
        wanted = [asks.get(f, f.replace("_", " ")) for f in fields]
        notes.append("To fill in the [brackets], tell me: " + "; ".join(wanted) + ".")
    return text + "\n" + "\n".join(notes)


def format_research(text: str) -> str:
    """Athena brief: key sources first, how reliable it is, details last."""
    items = re.findall(
        r"^\d+\. (?P<title>.+)\n\s+URL: (?P<url>\S+)(?:\n\s+Search snippet[^:]*: (?P<snip>.+))?",
        text, re.MULTILINE,
    )
    if not items:
        if "INSUFFICIENT EVIDENCE" in text:
            topic = (re.match(r"Athena research attempt: (.+)", text) or [None, "your question"])[1]
            return (f"Research: {topic}\n\nI could not find sources for this right now, so I am not going to guess an answer.\n"
                    "Why: web search returned nothing (offline, rate-limited, or no search provider set up).\n"
                    "What to try: ask again in a few minutes, or add a search key / local model to get real answers.\n\n"
                    "--- Technical details ---\n" + text.strip())
        return text
    topic_match = re.match(r"Athena research brief: (.+)", text)
    topic = topic_match.group(1).strip() if topic_match else "your question"
    lines = [f"Research: {topic}", "", "Most useful sources:"]
    for title, url, snip in items[:5]:
        first = re.split(r"(?<=[.!?])\s", (snip or "").strip())[0][:220].strip()
        lines.append(f"- {title.strip()}" + (f": {first}" if first else ""))
        lines.append(f"  {url}")
    verified = "not independently opened" in text
    lines.extend(["", "How far to trust this:",
                  "These are search results, not pages Jarvis opened and checked. "
                  "Read the top one or two before relying on them." if verified else
                  "Some source content was extracted by the search provider. Still skim the originals before relying on them."])
    if len(items) > 5:
        lines.append(f"({len(items) - 5} more sources are listed in the technical details below.)")
    lines.extend(["", "--- Technical details ---", text.strip()])
    return "\n".join(lines)


def friendly_failure(name: str, status: str, detail: str) -> str:
    """One calm sentence on what went wrong and what to try."""
    detail = (detail or "").strip()
    hint = ""
    if re.search(r"no valid|no usable|rate|timed? ?out|network|unreachable|connection", detail, re.I):
        hint = "Web search did not return results (offline or rate-limited). Try again in a few minutes, or ask something that does not need the web."
    return f"{name} could not finish this one.\n\nWhat happened: {detail or status}" + (f"\nWhat to try: {hint}" if hint else "")


def specialist_header(name: str) -> str:
    return f"Answered by {name}"
