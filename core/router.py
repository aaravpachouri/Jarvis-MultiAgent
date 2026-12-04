"""Low-latency keyword/capability routing for the expandable agent network."""
from __future__ import annotations

from dataclasses import dataclass
import re
from .registry import AgentRegistry
from . import learned_router

_WORD_RE = re.compile(r"[a-z0-9_+#.-]+", re.IGNORECASE)


def _stem(word: str) -> str:
    """Tiny suffix stemmer so "plans", "planning" and "plan" match each other."""
    word = word.casefold()
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            word = word[: -len(suffix)]
            break
    if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "aeiou":
        word = word[:-1]  # "planning" -> "plann" -> "plan"
    return word


@dataclass(frozen=True, slots=True)
class RouteMatch:
    agent_id: str
    name: str
    score: float
    matched_terms: tuple[str, ...]
    capabilities: tuple[str, ...]
    executable: bool = False


class CapabilityRouter:
    """Fast deterministic routing; expensive model reasoning is not required for clear tasks."""

    def __init__(self, registry: AgentRegistry, *, learned: object | None = "default") -> None:
        self.registry = registry
        # Advisory learned fallback: used only when no keyword rule matched.
        # Pass learned=None to disable it (the keyword rules alone).
        self.learned = learned_router.load_default() if learned == "default" else learned

    def route(
        self,
        prompt: str,
        *,
        limit: int = 5,
        minimum_score: float = 1.0,
        exclude: tuple[str, ...] | list[str] = (),
        executable_ids: set[str] | None = None,
    ) -> list[RouteMatch]:
        # Normalize punctuation that commonly separates words in natural-language
        # requests (e.g. "step-by-step" vs the manifest phrase "step by step").
        # Keep the original request untouched; this is routing-only normalization.
        text = re.sub(r"[-–—_/]+", " ", str(prompt or "").casefold()).strip()
        text = re.sub(r"\s+", " ", text)
        if not text or limit < 1:
            return []
        excluded = {str(item).strip().lower() for item in exclude}
        words = set(_WORD_RE.findall(text))
        stems = {_stem(word) for word in words}
        matches: list[RouteMatch] = []
        for spec in self.registry.list(enabled_only=True):
            if spec.agent_id in excluded:
                continue
            score = 0.0
            matched: list[str] = []
            for keyword in spec.routing_keywords:
                phrase = re.sub(r"[-–—_/]+", " ", keyword.casefold().strip())
                phrase = re.sub(r"\s+", " ", phrase)
                if not phrase:
                    continue
                if " " in phrase and phrase in text:
                    score += 3.0
                    matched.append(phrase)
                elif " " not in phrase and (phrase in words or _stem(phrase) in stems):
                    score += 1.0
                    matched.append(phrase)
            capability_tokens: set[str] = set()
            for capability in spec.capabilities:
                capability_tokens.update(
                    _WORD_RE.findall(capability.replace(".", " ").replace("_", " "))
                )
            overlap = capability_tokens & words
            if overlap:
                score += min(1.5, 0.75 * len(overlap))
                matched.extend(sorted(overlap))
            if score >= minimum_score:
                matches.append(RouteMatch(
                    agent_id=spec.agent_id,
                    name=spec.name,
                    score=score,
                    matched_terms=tuple(dict.fromkeys(matched)),
                    capabilities=spec.capabilities,
                    executable=spec.agent_id in (executable_ids or set()),
                ))
        matches.sort(key=lambda item: (-item.score, not item.executable, item.name.casefold(), item.agent_id))
        if not matches and self.learned is not None and minimum_score <= 1.0:
            matches = self._learned_fallback(prompt, excluded, executable_ids)
        return matches[:limit]

    def _learned_fallback(self, prompt: str, excluded: set[str], executable_ids: set[str] | None) -> list[RouteMatch]:
        """Advisory only: runs when the keyword rules found nothing at all."""
        advice = self.learned.advise(str(prompt or ""))
        if advice is None:
            return []
        agent_id, confidence = advice
        if agent_id in excluded:
            return []
        for spec in self.registry.list(enabled_only=True):
            if spec.agent_id == agent_id:
                return [RouteMatch(
                    agent_id=spec.agent_id,
                    name=spec.name,
                    score=1.0,
                    matched_terms=(f"learned:{confidence:.2f}",),
                    capabilities=spec.capabilities,
                    executable=spec.agent_id in (executable_ids or set()),
                )]
        return []

    @staticmethod
    def top_agent(matches: list[RouteMatch]) -> RouteMatch | None:
        return matches[0] if matches else None
