"""Plain-language presentation helpers for agent answers.

Pure functions, no network and no model key needed. They turn structured agent
output into short, scannable text: the answer first, technical detail last.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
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


def chain_topic(prompt: str) -> str:
    """'Research spaced repetition for exams, then make a plan...' -> 'spaced repetition for exams'."""
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()
    text = re.sub(r"^(?:please\s+|can you\s+|could you\s+)?(?:research|investigate|analy[sz]e|compare)\s+", "", text, flags=re.I)
    text = re.split(r",?\s*(?:and\s+)?\b(?:then|after that|next|finally)\b|[.;!?\n]", text, maxsplit=1, flags=re.I)[0]
    text = text.strip(" ,:-")
    return text[:120] if text else (str(prompt or "").strip()[:120] or "your topic")


_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
           "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_MONTH_NAMES = "january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec"


def extract_deadline(prompt: str, today: date | None = None) -> date | None:
    """Read a date from the request: 2026-12-05, 'December 5, 2026', 'Dec 5', '5 December'.

    A date without a year means its next occurrence on or after today.
    """
    today = today or date.today()
    text = str(prompt or "")
    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if iso:
        try:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        except ValueError:
            return None
    patterns = (
        (rf"\b({_MONTH_NAMES})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", False),
        (rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_NAMES})\.?(?:,?\s+(\d{{4}}))?\b", True),
    )
    for pattern, day_first in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            continue
        month_text, day_text = (match[2], match[1]) if day_first else (match[1], match[2])
        month = _MONTHS[month_text.lower()[:3]]
        try:
            if match[3]:
                return date(int(match[3]), month, int(day_text))
            found = date(today.year, month, int(day_text))
            return found if found >= today else date(today.year + 1, month, int(day_text))
        except ValueError:
            return None
    return None


def chain_constraints(prompt: str, today: date | None = None) -> dict[str, Any]:
    """Concrete constraints in the original request that the plan must keep.

    Returns deadline (ISO or ''), start_date (ISO), days (a requested N-day length or 0),
    constraints (plain sentences for the Planner and Scribe) and notes (what was assumed).
    """
    today = today or date.today()
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()
    constraints: list[str] = []
    notes: list[str] = []
    deadline = extract_deadline(text, today)
    days = 0
    length = re.search(r"\b(\d{1,2})[- ]days?\b(?!\s+(?:a|per|each|every)\b)", text, re.IGNORECASE)
    if length and 1 <= int(length[1]) <= 60:
        days = int(length[1])
    deadline_iso = ""
    if deadline and deadline < today:
        notes.append(f"The date in your request ({deadline.isoformat()}) has already passed, so the plan has no dates.")
        constraints.append(f"Deadline {deadline.isoformat()} has already passed")
        deadline = None
    if deadline:
        deadline_iso = deadline.isoformat()
        constraints.append(f"Deadline: {deadline_iso} ({friendly_date(deadline_iso)})")
    elif days:
        deadline_iso = (today + timedelta(days=days - 1)).isoformat()
        constraints.append(f"Requested length: {days} days, starting today")
        notes.append(f"No date was given, so the {days}-day plan runs from today to {friendly_date(deadline_iso)}.")
    for hours in re.finditer(r"\b(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?)\s*(?:a|per|each|every)\s*(day|week)\b", text, re.IGNORECASE):
        constraints.append(f"Time available: {hours[1]} {hours[2].lower()} per {hours[3].lower()}")
    focus = re.search(r"\b(?:focus(?:ing)? on|especially|mainly|mostly)\s+([^,.;]{3,60})", text, re.IGNORECASE)
    if focus:
        constraints.append(f"Focus on {focus[1].strip()}")
    return {"deadline": deadline_iso, "start_date": today.isoformat() if deadline_iso else "",
            "days": days, "constraints": constraints, "notes": notes}


def _first_sentence(snippet: str, limit: int = 200) -> str:
    return re.split(r"(?<=[.!?])\s", (snippet or "").strip())[0][:limit].strip()


def research_summary(topic: str, sources: list, evidence_level: str = "") -> str:
    """Two plain sentences describing what research found, for the downstream stages."""
    titles = [str(s.get("title") or s.get("url") or "").strip() for s in sources[:3] if isinstance(s, dict)]
    titles = [t for t in titles if t]
    summary = f"Research on {topic}: {len(sources)} source{'s' if len(sources) != 1 else ''} found by web search."
    if titles:
        summary += " Top sources: " + "; ".join(titles) + "."
    return summary + " These are search results that were not independently verified."


def format_chain(topic: str, sources: list, plan: Any, report: str, technical: str, failed_queries: int = 0,
                 request_notes: list | None = None) -> str:
    """Research -> plan -> report answer: findings, plan and draft first, audit detail last."""
    shown = [s for s in sources if isinstance(s, dict)]
    lines = [f"Research, plan and report: {topic}", "", "What I found:"]
    for src in shown[:3]:
        title = str(src.get("title") or src.get("url") or "Untitled source").strip()
        first = _first_sentence(str(src.get("snippet", "")))
        lines.append(f"- {title}" + (f": {first}" if first else ""))
        if src.get("url"):
            lines.append(f"  {src['url']}")
    if len(shown) > 3:
        lines.append(f"({len(shown) - 3} more sources are in the technical details below.)")
    extracted = any(str(s.get("page_content", "")).strip() for s in shown)
    lines.extend(["", "How far to trust this:",
                  "Some source text came from the search provider. Still skim the originals before relying on it." if extracted else
                  "These are search results, not pages Jarvis opened and checked. Read the top one or two before relying on them."])
    if failed_queries:
        lines.append(f"{failed_queries} of the searches failed, so coverage is partial.")
    lines.extend(["", "## Plan", ""])
    for note in request_notes or []:
        lines.append(f"Note: {note}")
    if request_notes:
        lines.append("")
    lines.append(format_plan(plan) if isinstance(plan, Mapping) else str(plan).strip())
    lines.extend(["", "## Report draft", "", format_scribe(report)])
    lines.extend(["", "--- Technical details ---", technical.strip()])
    return "\n".join(lines)


def format_no_evidence(topic: str, queries: list, failures: list, technical: str) -> str:
    """Search found nothing: say so plainly. No plan, no report, nothing invented."""
    lines = [f"Research, plan and report: {topic}", "",
             "No sources were found, so I stopped here.",
             "I did not make a plan or a report, because both would have been guesses with nothing to base them on.",
             "",
             "Why: web search returned nothing (offline, rate-limited, or no search provider set up).",
             "What to try: ask again in a few minutes, add a search key, or ask for a plan without the research step.",
             "", "--- Technical details ---"]
    if queries:
        lines.append("Searches tried: " + "; ".join(str(q) for q in queries))
    if failures:
        lines.append("Search failures: " + "; ".join(str(f) for f in failures)[:600])
    lines.extend(["", technical.strip()])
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
