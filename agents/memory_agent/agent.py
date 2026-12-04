"""Memory & Notes: explicit, local-first note storage and recall."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from core.action_scope import action_scope


class MemoryNotesAgent:
    """Persist only explicitly requested notes in a local JSON file."""

    _SAVE_PREFIX = re.compile(
        r"^\s*(?:please\s+)?(?:remember(?:\s+that|\s+for\s+later)?|"
        r"save(?:\s+this)?(?:\s+note)?|add\s+(?:a\s+)?note|"
        r"make\s+a\s+note(?:\s+(?:that|of|for))?|note\s+this|write\s+this\s+down|"
        r"store\s+this\s+note|jot\s+(?:this\s+)?down|keep\s+in\s+mind(?:\s+that)?|"
        r"note\s+down(?:\s+that)?|take\s+(?:a\s+)?note(?:\s+(?:of|that))?|"
        r"keep\s+a\s+note\s+of|write\s+down(?:\s+that)?|jot\s+down(?:\s+that)?|"
        r"store(?:\s+that)?|add\s+to\s+my\s+notes(?:\s+that)?|put\s+on\s+my\s+list|"
        r"note\s+to\s+self|note(?:\s+that)?(?=\s*:)|note\s+that|"
        r"set\s+a\s+reminder(?:\s+(?:for|to|that))?)\s*[:,-]?\s*",
        re.I,
    )
    _ADD_TO_LIST = re.compile(r"^\s*(?:please\s+)?add\s+(.+?)\s+to\s+my\s+(?:\w+\s+)?list\s*$", re.I)
    _LIST_PATTERNS = tuple(
        re.compile(pattern, re.I)
        for pattern in (
            r"\b(?:show|list|display|view)\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?(?:my\s+)?(?:saved\s+)?(?:notes|reminders)\b(?!\s+(?:about|on|regarding)\b)",
            r"\bwhat\s+have\s+you\s+remembered\b",
            r"\bwhat\s+(?:notes|reminders)\s+do\s+i\s+have\b",
            r"\bwhat\s+are\s+my\s+(?:notes|reminders)\b",
            r"\b(?:show|tell)\s+me\s+everything\s+i\s+(?:asked|told)\s+you\s+to\s+remember\s*$",
        )
    )
    _SENSITIVE = re.compile(
        r"\b(?:password|passwd|passphrase|api[\s_-]*key|secret[\s_-]*key|"
        r"access[\s_-]*token|refresh[\s_-]*token|private[\s_-]*key|"
        r"recovery[\s_-]*code|one[\s_-]*time[\s_-]*password|otp)\b",
        re.I,
    )
    _NOTE_FIELDS = {"id", "content", "created_at"}
    _RECALL_PATTERNS = tuple(
        re.compile(pattern, re.I)
        for pattern in (
            r"\bwhat\s+(?:did|have)\s+i\s+(?:save|saved|note|noted|write|wrote|tell\s+you|told\s+you)"
            r"(?:\s+down)?\s+(?:about|on|regarding)\s+(.+)$",
            r"\b(?:do\s+you\s+remember|did\s+i\s+(?:note|save)|did\s+i\s+tell\s+you)\s+(?:about\s+)?(.+)$",
            r"\b(?:look\s+up|check)\s+(.+?)\s+in\s+my\s+notes\b",
            r"\bsearch\s+(?:my\s+)?notes\s+(?:for\s+)?(.+)$",
            r"\bnotes?\s+(?:about|on|regarding)\s+(.+)$",
            r"\brecall\s+what\s+i\s+(?:said|told\s+you|saved|noted)\s+(?:about|on|regarding)\s+(.+)$",
            r"\btell\s+me\s+what\s+i\s+(?:asked|told)\s+you\s+to\s+remember\s+(?:about|on|regarding)\s+(.+)$",
            r"\bwhat\s+notes\s+(?:have|did)\s+i\s+(?:saved|save|made|make)\s+(?:about|on|regarding)\s+(.+)$",
        )
    )
    _STOPWORDS = frozenset(
        "a an the of to for on in at is are was were be my me i you it its that this "
        "about note notes any all and or with from do did does have has had what when "
        "where which who how remember saved save".split()
    )

    def __init__(self, store_path: str | Path | None = None):
        self.store_path = (
            Path(store_path)
            if store_path
            else Path(__file__).resolve().parents[2] / "data" / "memory_notes.json"
        )
        self._lock = threading.RLock()

    async def __call__(self, task: Any, context: Any) -> dict[str, Any]:
        prompt = str(getattr(task, "prompt", "") or "").strip()
        if not prompt:
            raise ValueError("Memory & Notes requires a non-empty request.")
        intent, payload = self._classify(prompt)
        if intent == "save":
            with action_scope(
                context, "memory.note.save", action_type="file",
                metadata={"operation": "write", "tool_name": "local_notes_store"},
            ) as action:
                result = self._save(payload)
                if result.get("saved") is False:
                    action.set_outcome("failed", reason_code="save_rejected")
                return result
        if intent == "list":
            with action_scope(
                context, "memory.note.list", action_type="file",
                metadata={"operation": "read", "tool_name": "local_notes_store"},
            ):
                notes = self._read_all()
            return {
                "operation": "list", "count": len(notes),
                "notes": [self._public_note(note) for note in notes],
                "summary": f"Found {len(notes)} saved note(s)." if notes else "No saved notes yet.",
            }
        if intent == "search":
            with action_scope(
                context, "memory.note.search", action_type="file",
                metadata={"operation": "read", "tool_name": "local_notes_store"},
            ):
                notes = self._rank_notes(self._read_all(), payload)
            return {
                "operation": "search", "query": payload, "count": len(notes),
                "notes": [self._public_note(note) for note in notes],
                "summary": (
                    f"Found {len(notes)} note(s) matching “{payload}”."
                    if notes else f"No saved notes matched “{payload}”."
                ),
            }
        if intent == "count":
            with action_scope(
                context, "memory.note.list", action_type="file",
                metadata={"operation": "read", "tool_name": "local_notes_store"},
            ):
                total = len(self._read_all())
            return {
                "operation": "count", "count": total,
                "summary": f"You have {total} saved note(s)." if total else "No saved notes yet.",
            }
        if intent == "delete":
            with action_scope(
                context, "memory.note.delete", action_type="file",
                metadata={"operation": "delete", "tool_name": "local_notes_store"},
            ) as action:
                result = self._delete(payload)
                if result.get("deleted") is False and result.get("summary", "").startswith(
                    "More than one note matched"
                ):
                    action.set_outcome("failed", reason_code="ambiguous_target")
                return result
        return {
            "operation": "help",
            "summary": "I can save a note, list saved notes, search them, or delete a specific note.",
            "examples": [
                "Remember that my project deadline is Friday",
                "Save a note: discuss test results tomorrow",
                "Show my notes",
                "Find my note about the project deadline",
                "Forget note <note-id>",
            ],
        }

    @classmethod
    def _classify(cls, prompt: str) -> tuple[str, str]:
        text = prompt.strip()
        if any(pattern.search(text) for pattern in cls._LIST_PATTERNS):
            return "list", ""
        # "Delete/forget/erase the note about X" is handled before saving or
        # searching so a deletion phrase is never read as a recall request.
        match = re.search(
            r"^\s*(?:please\s+)?(?:forget|delete|remove|erase|clear)\s+"
            r"(?:the\s+|my\s+)?(?:saved\s+)?notes?\s*(?:about|on|regarding)?\s*(.*)$", text, re.I,
        )
        if match:
            return "delete", match.group(1).strip().strip("\"' ")
        add = cls._ADD_TO_LIST.match(text)
        if add:
            return "save", f"List item: {add.group(1).strip()}"
        reminder = re.match(
            r"^\s*(?:please\s+)?(?:remind\s+me|don'?t\s+let\s+me\s+forget|don'?t\s+forget)\s+"
            r"(?:to\s+|that\s+|about\s+)?(.+)$", text, re.I,
        )
        if reminder:
            body = reminder.group(1).strip().strip("\"' ")
            if body:
                return "save", f"Reminder: {body}"
        match = cls._SAVE_PREFIX.match(text)
        if match:
            content = text[match.end():].strip().strip("\"' ")
            if not content or content.casefold() in {"this", "that", "it", "for later"}:
                return "help", ""
            return "save", content
        match = re.search(
            r"^\s*(?:please\s+)?(?:forget|delete|remove)\s+"
            r"(?:my\s+)?(?:saved\s+)?note\s*(.*)$", text, re.I,
        )
        if match:
            return "delete", match.group(1).strip().strip("\"' ")
        match = re.search(r"^\s*(?:please\s+)?forget\s+(?:that\s+)?(.+)$", text, re.I)
        if match and not re.search(r"\bwhat do you remember\b", text, re.I):
            return "delete", match.group(1).strip().strip("\"' ")
        match = re.search(
            r"\b(?:find|search|recall)\s+(?:my\s+)?(?:saved\s+)?notes?\s+"
            r"(?:about|for|on|containing)\s+(.+)$", text, re.I,
        )
        if match:
            return "search", match.group(1).strip().strip("\"' ?")
        match = re.search(r"\bwhat do you remember about\s+(.+)$", text, re.I)
        if match:
            return "search", match.group(1).strip().strip("\"' ?")
        for pattern in cls._RECALL_PATTERNS:
            match = pattern.search(text)
            if match:
                query = match.group(1).strip().strip("\"' ?.!")
                if query:
                    return "search", query
        if re.search(r"\bhow many notes\b", text, re.I):
            return "count", ""
        return "help", ""

    @classmethod
    def _terms(cls, text: str) -> set[str]:
        words = re.findall(r"[a-z0-9][a-z0-9'+#.-]*", text.casefold())
        terms = set()
        for word in words:
            word = word.strip(".-'")
            if not word or word in cls._STOPWORDS:
                continue
            for suffix in ("ing", "ed", "es", "s"):
                if len(word) > len(suffix) + 3 and word.endswith(suffix):
                    word = word[: -len(suffix)]
                    # "submitting" -> "submitt" -> "submit", "planned" -> "plann" -> "plan"
                    if suffix in ("ing", "ed") and len(word) > 4 and word[-1] == word[-2] and word[-1] not in "aeioulsz":
                        word = word[:-1]
                    break
            terms.add(word)
        return terms

    @classmethod
    def _rank_notes(cls, notes: list[dict[str, str]], query: str) -> list[dict[str, str]]:
        """Exact phrase matches first, then notes sharing most query terms.

        Newest note wins ties. A fuzzy match needs at least two thirds of the query terms
        so unrelated notes are not returned.
        """
        phrase = query.casefold().strip()
        if not phrase:
            return []
        exact = [n for n in notes if phrase in n["content"].casefold()]
        exact_ids = {n["id"] for n in exact}
        terms = cls._terms(query)
        scored: list[tuple[int, str, int, dict[str, str]]] = []
        if terms:
            needed = max(1, -(-2 * len(terms) // 3))
            for position, note in enumerate(notes):
                if note["id"] in exact_ids:
                    continue
                overlap = len(terms & cls._terms(note["content"]))
                if overlap >= needed:
                    scored.append((overlap, note["created_at"], position, note))
        scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        return exact + [item[3] for item in scored]

    def _save(self, content: str) -> dict[str, Any]:
        if self._SENSITIVE.search(content):
            return {
                "operation": "save", "saved": False,
                "summary": "I didn't save that note because it appears to contain a credential or secret. Store credentials in a password manager instead.",
            }
        if len(content) > 4000:
            return {
                "operation": "save", "saved": False,
                "summary": "That note is over the 4,000-character limit. Please split it into smaller notes.",
            }
        note = {
            "id": str(uuid.uuid4()), "content": content,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            notes = self._read_all()
            notes.append(note)
            self._write_all(notes)
        return {
            "operation": "save", "saved": True, "note": self._public_note(note),
            "summary": "Saved your note locally. It will remain on this machine until you delete it or remove the local notes file.",
        }

    def _delete(self, target: str) -> dict[str, Any]:
        if not target:
            return {
                "operation": "delete", "deleted": False,
                "summary": "Provide a note ID or distinctive phrase. I won't delete all notes without a specific target.",
            }
        with self._lock:
            notes = self._read_all()
            folded = target.casefold()
            matches = [
                note for note in notes
                if note["id"].casefold() == folded or folded in note["content"].casefold()
            ]
            if not matches:
                # No literal match: accept term overlap, but only a single clear
                # candidate is ever deleted (ambiguity refuses, as below).
                matches = self._rank_notes(notes, target)
            if len(matches) != 1:
                return {
                    "operation": "delete", "deleted": False,
                    "matches": [self._public_note(note) for note in matches],
                    "summary": (
                        "More than one note matched. Provide a note ID or a more specific phrase."
                        if matches else "No saved note matched that ID or phrase."
                    ),
                }
            chosen = matches[0]
            self._write_all([note for note in notes if note["id"] != chosen["id"]])
        return {
            "operation": "delete", "deleted": True, "note": self._public_note(chosen),
            "summary": "Deleted the matching local note.",
        }

    def _read_all(self) -> list[dict[str, str]]:
        with self._lock:
            if not self.store_path.exists():
                return []
            try:
                payload = json.loads(self.store_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    f"Local notes store could not be read safely: {type(exc).__name__}"
                ) from None
            if not isinstance(payload, list):
                raise RuntimeError(
                    "Local notes store has an invalid format; no data was changed."
                )

            notes: list[dict[str, str]] = []
            seen_ids: set[str] = set()
            for index, item in enumerate(payload):
                if (
                    not isinstance(item, dict)
                    or set(item) != self._NOTE_FIELDS
                    or not all(isinstance(item.get(field), str) for field in self._NOTE_FIELDS)
                    or not item["id"].strip()
                    or not item["content"].strip()
                    or not item["created_at"].strip()
                ):
                    raise RuntimeError(
                        f"Local notes store contains an invalid note at index {index}; "
                        "no data was changed. Restore the file from backup or repair that entry."
                    )
                if item["id"] in seen_ids:
                    raise RuntimeError(
                        f"Local notes store contains a duplicate note ID at index {index}; "
                        "no data was changed."
                    )
                seen_ids.add(item["id"])
                notes.append({
                    "id": item["id"],
                    "content": item["content"],
                    "created_at": item["created_at"],
                })
            return notes

    def _write_all(self, notes: list[dict[str, str]]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix=".memory-notes-", suffix=".tmp", dir=self.store_path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(notes, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.store_path)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass

    @staticmethod
    def _public_note(note: Mapping[str, str]) -> dict[str, str]:
        return {
            "id": note["id"],
            "content": note["content"],
            "created_at": note["created_at"],
        }


def create_handler() -> MemoryNotesAgent:
    return MemoryNotesAgent()
