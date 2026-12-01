"""Planner: deterministic, offline-capable goal decomposition.

This handler creates a transparent plan from the user's goal and supplied
context. It does not pretend to execute tasks or require a model/search service.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Mapping

from core.action_scope import action_scope
from core.capability_match import rank_agent_capabilities


class PlannerAgent:
    """Build a structured action plan with explicit dependencies and verification gates."""

    async def __call__(self, task: Any, context: Any) -> dict[str, Any]:
        async with action_scope(context, "planner.plan.build", action_type="workflow", metadata={"operation": "goal_decomposition"}):
            return await self._build_plan(task, context)

    async def _build_plan(self, task: Any, context: Any) -> dict[str, Any]:
        prompt = str(getattr(task, "prompt", "") or "").strip()
        if not prompt:
            raise ValueError("Planner requires a non-empty goal or planning request.")

        raw_context = getattr(task, "context", {}) or {}
        if not isinstance(raw_context, Mapping):
            raise TypeError("Planner task context must be a mapping.")
        supplied = dict(raw_context.get("planning", {})) if isinstance(raw_context.get("planning"), Mapping) else {}
        supplied.update({key: value for key, value in raw_context.items() if key != "planning"})

        goal = self._first_text(supplied.get("goal"), supplied.get("objective"), prompt)
        constraints = self._as_lines(supplied.get("constraints"))
        resources = self._as_lines(supplied.get("available_resources"))
        success_criteria = self._as_lines(supplied.get("success_criteria"))
        deadline = self._first_text(supplied.get("deadline"), supplied.get("due_date"), "")
        inferred_deadline = False
        if not deadline:
            found = self._infer_deadline(prompt, date.today())
            if found:
                deadline, inferred_deadline = found.isoformat(), True
                supplied.setdefault("start_date", date.today().isoformat())
        explicit_milestones = self._as_lines(supplied.get("milestones"))
        explicit_tasks = self._as_lines(supplied.get("tasks"))

        raw_steps = explicit_tasks or explicit_milestones or self._extract_requested_steps(prompt)
        if raw_steps:
            step_titles = raw_steps
            plan_basis = "user_supplied_tasks" if explicit_tasks else (
                "user_supplied_milestones" if explicit_milestones else "steps_extracted_from_request"
            )
        else:
            timeboxed = self._timeboxed_steps(goal)
            if timeboxed:
                step_titles = timeboxed
                plan_basis = "timeboxed_goal_decomposition"
            else:
                step_titles = self._default_steps(goal)
                plan_basis = "goal_decomposition"

        # A list is an order, not proof of a dependency. Only language that
        # explicitly describes a sequence creates edges automatically.
        sequential = (
            plan_basis == "steps_extracted_from_request"
            and bool(re.search(r"\b(?:then|after that|once|when completed)\b", prompt, re.IGNORECASE))
        ) or plan_basis == "timeboxed_goal_decomposition" or (
            plan_basis == "user_supplied_tasks" and supplied.get("sequential") is True
        )
        available_agents = supplied.get("available_executable_agents", [])
        if not isinstance(available_agents, list):
            available_agents = []
        steps: list[dict[str, Any]] = []
        for index, title in enumerate(step_titles, start=1):
            dependencies = [index - 1] if sequential and index > 1 else []
            step = {
                "id": index,
                "title": title,
                "action": title if title.endswith((".", "!", "?")) else title + ".",
                "depends_on": dependencies,
                "deliverable": self._deliverable_for(title),
                "acceptance_criteria": self._acceptance_criteria_for(title),
                "verification": self._verification_for(title),
                "status": "not_started",
            }
            assignment = self._assign_specialist(title, available_agents)
            if assignment:
                step["agent_id"] = assignment["agent_id"]
                step["capability"] = assignment["capability"]
            steps.append(step)

        checklist = [f"[ ] {step['title']}" for step in steps]
        risks = self._risks(constraints, deadline, resources)
        assumptions = []
        if not success_criteria:
            assumptions.append("No mission-level success criteria were supplied; confirm the measurable completion conditions before execution.")
        if inferred_deadline:
            assumptions.append(f"Deadline {deadline} was read from the request text; the schedule starts today.")
        if not deadline:
            assumptions.append("No deadline was supplied; schedule is based on dependencies and available capacity.")
        if not resources:
            assumptions.append("Available resources were not specified; confirm ownership, tools and access before execution.")

        parallel_groups = self._parallel_groups(steps)
        for step in steps:
            step["effort"] = self._effort_for(step["title"])
        critical_path = self._critical_path(steps)
        for step in steps:
            step["on_critical_path"] = step["id"] in critical_path
        self._apply_schedule(steps, parallel_groups, supplied.get("start_date"), deadline)
        next_action = next((s for s in steps if not s["depends_on"]), steps[0] if steps else None)
        return {
            "goal": goal,
            "plan_basis": plan_basis,
            "steps": steps,
            "parallel_groups": parallel_groups,
            "checklist": checklist,
            "constraints": constraints,
            "available_resources": resources,
            "deadline": deadline or None,
            "success_criteria": success_criteria,
            "risks": risks,
            "assumptions": assumptions,
            "critical_path": critical_path,
            "next_action": (
                {"id": next_action["id"], "title": next_action["title"], "deliverable": next_action["deliverable"]}
                if next_action else None
            ),
            "execution_status": "plan_only_not_executed",
            "summary": f"Planner created a {len(steps)}-step plan for: {goal}",
        }

    _MONTHS = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    }

    @classmethod
    def _infer_deadline(cls, prompt: str, today: date) -> date | None:
        """Read a date like "on December 5", "by 5 Dec" or "2026-12-05" from the request.

        A date without a year means its next occurrence on or after today.
        """
        iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", prompt)
        if iso:
            try:
                return date(int(iso[1]), int(iso[2]), int(iso[3]))
            except ValueError:
                return None
        month_names = "|".join(sorted(cls._MONTHS, key=len, reverse=True))
        patterns = (
            (rf"\b({month_names})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", False),
            (rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_names})[a-z]*\b", True),
        )
        for pattern, day_first in patterns:
            match = re.search(pattern, prompt, re.IGNORECASE)
            if not match:
                continue
            month_text, day_text = (match[2], match[1]) if day_first else (match[1], match[2])
            month = cls._MONTHS[month_text.lower()[:4] if month_text.lower()[:4] in cls._MONTHS else month_text.lower()[:3]]
            try:
                found = date(today.year, month, int(day_text))
                if found < today:
                    found = date(today.year + 1, month, int(day_text))
            except ValueError:
                return None
            return found
        return None

    @staticmethod
    def _effort_for(title: str) -> str:
        """Rough size so the user can see where the time goes (small/medium/large)."""
        text = title.casefold()
        if any(w in text for w in ("full-length", "implement", "build", "develop", "research", "migrate", "week ")):
            return "large"
        if any(w in text for w in ("define", "clarify", "inventory", "final review", "baseline", "document", "record")):
            return "small"
        return "medium"

    @staticmethod
    def _critical_path(steps: list[dict[str, Any]]) -> list[int]:
        """Longest dependency chain; these steps set the minimum plan length."""
        by_id = {s["id"]: s for s in steps}
        best: dict[int, list[int]] = {}

        def chain(step_id: int) -> list[int]:
            if step_id in best:
                return best[step_id]
            deps = by_id[step_id]["depends_on"]
            longest = max((chain(d) for d in deps), key=len, default=[])
            best[step_id] = longest + [step_id]
            return best[step_id]

        return max((chain(i) for i in by_id), key=len, default=[])

    @staticmethod
    def _apply_schedule(steps: list[dict[str, Any]], groups: list[list[int]], start: Any, deadline: str) -> None:
        """Spread dependency layers evenly between ISO start_date and deadline.

        Only runs when both are valid ISO dates (YYYY-MM-DD) and the deadline is
        not before the start; otherwise no dates are invented.
        """
        try:
            first = date.fromisoformat(str(start).strip()[:10])
            last = date.fromisoformat(str(deadline).strip()[:10])
        except (TypeError, ValueError):
            return
        if last < first or not groups:
            return
        span = (last - first).days
        by_id = {s["id"]: s for s in steps}
        for index, group in enumerate(groups, start=1):
            due = first + timedelta(days=round(span * index / len(groups)))
            for step_id in group:
                by_id[step_id]["due_by"] = due.isoformat()

    @staticmethod
    def _parallel_groups(steps: list[dict[str, Any]]) -> list[list[int]]:
        """Return dependency layers suitable for parallel execution."""
        completed: set[int] = set()
        remaining = {step["id"]: set(step["depends_on"]) for step in steps}
        groups: list[list[int]] = []
        while remaining:
            ready = sorted(step_id for step_id, deps in remaining.items() if set(deps).issubset(completed))
            if not ready:
                # Planner-generated edges are acyclic by construction. Keep this
                # defensive guard so malformed future changes never loop forever.
                raise ValueError("Planner generated a cyclic dependency graph.")
            groups.append(ready)
            completed.update(ready)
            for step_id in ready:
                remaining.pop(step_id)
        return groups

    @staticmethod
    def _assign_specialist(title: str, available_agents: list[Any]) -> dict[str, str] | None:
        """Assign only a confident match from the live capability catalog."""
        agents = [item for item in available_agents if isinstance(item, Mapping)]
        matches = rank_agent_capabilities(title, agents)
        if not matches:
            return None
        if (
            len(matches) > 1
            and matches[0][1] != matches[1][1]
            and matches[0][0] - matches[1][0] < 0.035
        ):
            return None
        _, agent_id, capability = matches[0]
        return {"agent_id": agent_id, "capability": capability}

    @staticmethod
    def _extract_requested_steps(prompt: str) -> list[str]:
        explicit = re.findall(r"(?:^|\n)\s*(?:\d+[.)]|[-*])\s+(.+)", prompt)
        if len(explicit) >= 2:
            return [item.strip().rstrip(".; ") for item in explicit if item.strip()]
        body = re.sub(r"^(?:please\s+)?(?:make|create|build|give me|prepare)\s+(?:me\s+)?(?:a\s+)?(?:plan|roadmap|checklist)\s*(?:for|to|of)?\s*", "", prompt, flags=re.I)
        parts = re.split(r"\s*(?:;|\n|\bthen\b|\bafter that\b)\s*", body, flags=re.I)
        cleaned = [part.strip(" .;:-") for part in parts if part.strip(" .;:-")]
        return cleaned if len(cleaned) >= 2 else []

    @staticmethod
    def _timeboxed_steps(goal: str) -> list[str]:
        """Split a goal like "a 4-week SAT study plan" into one phase per period.

        Only fires for an explicit duration of 2 to 12 days/weeks/months, so a
        plan is never padded with invented periods.
        """
        match = re.search(r"\b(\d{1,2})[\s-]*(day|week|month)s?\b", goal, re.IGNORECASE)
        if not match:
            return []
        count, unit = int(match.group(1)), match.group(2).lower().capitalize()
        if not 2 <= count <= 12:
            return []
        subject = re.sub(r"\s+", " ", goal).strip().rstrip(".")
        steps = [f"Baseline and setup: define the target, measure the starting point and set the schedule for: {subject}"]
        for number in range(1, count + 1):
            if number == 1:
                focus = "build foundations and fix the biggest gaps first"
            elif number == count:
                focus = "full-length practice or final run-through, then close remaining gaps"
            elif number == count - 1:
                focus = "work under realistic conditions and review mistakes"
            else:
                focus = "practice the next-priority areas and review mistakes"
            steps.append(f"{unit} {number}: {focus}")
        steps.append("Final review: compare results to the baseline and decide what to repeat or adjust")
        return steps

    @staticmethod
    def _default_steps(goal: str) -> list[str]:
        normalized = goal.casefold()
        if any(term in normalized for term in ("agent network", "multi-agent", "multi agent")) and any(
            term in normalized for term in ("test", "verify", "validate", "quality")
        ):
            return [
                "Run the full automated test suite and record the exact pass/fail summary",
                "Check the agent registry and confirm which specialist handlers are actually executable",
                "Run routing smoke tests for Scribe email drafting, Planner test planning and Athena context analysis",
                "Execute one request per specialist and inspect the returned specialist content, not only the parent JARVIS task status",
                "Inspect parent/child task records to confirm each request was delegated to the expected specialist",
                "Test safe failure behavior with external search unavailable and confirm failures are not reported as completed research",
                "Run Python compilation and regression tests, then package the verified project without changing Forge's implementation",
            ]
        return [
            f"Define the outcome and acceptance criteria for {goal}",
            "Inventory prerequisites, dependencies, access and available resources",
            "Break the work into small deliverables and sequence them by dependency",
            "Complete the highest-priority independent task and record its result",
            "Validate each deliverable against the acceptance criteria and resolve gaps",
            "Review remaining risks, document the final state and identify follow-up work",
        ]

    @staticmethod
    def _deliverable_for(title: str) -> str:
        text = title.casefold()
        if any(word in text for word in ("define", "clarify", "criteria", "scope")):
            return "Written goal, scope and acceptance criteria"
        if any(word in text for word in ("inventory", "identify", "prerequisite", "dependency", "resource")):
            return "Dependency and resource list"
        if any(word in text for word in ("validate", "test", "review", "verify")):
            return "Recorded verification results and unresolved gaps"
        if any(word in text for word in ("document", "record", "close", "follow-up")):
            return "Completion notes and follow-up list"
        return "A reviewable output or recorded result for this step"

    @staticmethod
    def _acceptance_criteria_for(title: str) -> list[str]:
        text = title.casefold()
        if any(word in text for word in ("test", "validate", "verify", "compile")):
            return ["The exact command/check and exit status are recorded", "All required checks pass or each failure is explicitly listed"]
        if any(word in text for word in ("research", "investigate", "evidence", "compare")):
            return ["Findings include traceable source/evidence references", "Uncertainty, conflicts and missing evidence are called out"]
        if any(word in text for word in ("implement", "build", "develop", "fix", "refactor")):
            return ["A concrete change or artifact is produced", "Relevant tests or validation are run and their results are recorded"]
        if any(word in text for word in ("document", "report", "write-up")):
            return ["The document covers the requested scope", "Claims are traceable to verified inputs and limitations are stated"]
        return ["The named deliverable exists and is reviewable", "Completion is supported by observable evidence"]

    @staticmethod
    def _verification_for(title: str) -> str:
        text = title.casefold()
        if any(word in text for word in ("test", "validate", "verify", "review", "compile")):
            return "Record the check performed, expected result, actual result and any remaining failure."
        if any(word in text for word in ("research", "investigate", "evidence", "compare")):
            return "Check source relevance, dates, provenance and whether the evidence supports each finding."
        if any(word in text for word in ("implement", "build", "develop", "fix", "refactor")):
            return "Inspect the changed artifact and run the relevant automated or manual validation."
        return "Confirm the deliverable exists, meets its stated purpose and has no blocking dependency."

    @staticmethod
    def _risks(constraints: list[str], deadline: str, resources: list[str]) -> list[str]:
        risks = ["A dependency may block later steps; verify prerequisites before committing to dates."]
        if deadline:
            risks.append("The deadline may be at risk if scope or dependencies change; reserve time for verification.")
        if constraints:
            risks.append("Validate each deliverable against the supplied constraints before marking it complete.")
        if not resources:
            risks.append("Ownership, required access and tooling are unspecified and may delay execution.")
        return risks

    @staticmethod
    def _first_text(*values: Any) -> str:
        for value in values:
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _as_lines(value: Any) -> list[str]:
        if value is None:
            return []
        values = [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple, set)) else [value]
        return [str(item).strip() for item in values if str(item).strip()]


def create_handler() -> PlannerAgent:
    return PlannerAgent()
