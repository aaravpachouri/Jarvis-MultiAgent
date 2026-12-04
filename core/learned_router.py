"""Learned routing advisor: a tiny word and word-pair logistic regression.

Pure-Python inference (no dependencies, about 0.1 ms). It is ADVISORY:

* It is consulted only when the keyword router found no agent at all.
* It never overrides, re-ranks or lowers a keyword match.
* It never routes to Quant or the JARVIS front door.
* It answers only above a per-agent confidence floor; memory notes need more,
  because a wrong guess there would save a note nobody asked for.
* Small talk is a trained class ("none") and stays unrouted.

Weights ship as JSON in ``core/model/routing_weights.json`` and are retrained by
``evaluation/train_router.py``. A candidate model is only adopted through a
reviewed pull request that passes the gates in ``docs/SELF_LEARNING.md``.
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

WEIGHTS_PATH = Path(__file__).with_name("model") / "routing_weights.json"
NEVER_ROUTE = frozenset({"trading.quant", "voice.jarvis", "none"})
_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"the", "a", "an", "to", "of", "and", "my", "me", "i", "is", "it", "in", "on", "for", "this", "that", "please", "can", "you"})


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            word = word[: -len(suffix)]
            break
    if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "aeiou":
        word = word[:-1]
    return word


def features(text: str) -> list[str]:
    words = [_stem(w) for w in _TOKEN.findall(str(text or "").casefold())]
    content = [w for w in words if w not in _STOP]
    feats = [f"w:{w}" for w in content]
    feats += [f"b:{a}_{b}" for a, b in zip(words, words[1:]) if not (a in _STOP and b in _STOP)]
    if words:
        feats.append(f"first:{words[0]}")
    feats.append(f"len:{min(len(words), 12)}")
    return feats


class LearnedRouter:
    def __init__(self, payload: dict) -> None:
        self.classes: list[str] = payload["classes"]
        self.bias: list[float] = payload["bias"]
        self.weights: dict[str, list[float]] = payload["weights"]
        self.floors: dict[str, float] = payload.get("floors", {})
        self.default_floor: float = float(payload.get("default_floor", 0.7))
        self.version: str = str(payload.get("version", "unknown"))

    def probabilities(self, text: str) -> dict[str, float]:
        scores = list(self.bias)
        for feat in features(text):
            row = self.weights.get(feat)
            if row:
                for i, value in enumerate(row):
                    scores[i] += value
        top = max(scores)
        exps = [math.exp(s - top) for s in scores]
        total = sum(exps)
        return {name: e / total for name, e in zip(self.classes, exps)}

    def advise(self, text: str) -> tuple[str, float] | None:
        """Return (agent_id, confidence) or None when the model abstains."""
        probs = self.probabilities(text)
        best = max(probs, key=probs.get)
        confidence = probs[best]
        if best in NEVER_ROUTE:
            return None
        if confidence < self.floors.get(best, self.default_floor):
            return None
        return best, confidence


@lru_cache(maxsize=1)
def load_default() -> LearnedRouter | None:
    try:
        return LearnedRouter(json.loads(WEIGHTS_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError):
        return None
