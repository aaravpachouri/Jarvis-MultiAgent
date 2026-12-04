"""Train the learned routing advisor (pure Python softmax regression).

Training data = synthetic prompts (seeded) + manifest routing keywords + curated
labelled sets passed with --train-sets. Evaluation sets must NOT be listed in
--train-sets when measuring generalisation (leave-set-out).

Run: python -m evaluation.train_router --train-sets routing_blind_01 --out /tmp/w.json
"""
from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

from core.learned_router import features, LearnedRouter
from evaluation.routing_eval import ROOT, SETS_DIR, load_set
from evaluation.synth import generate


def manifest_rows() -> list[tuple[str, str]]:
    rows = []
    for path in sorted((ROOT / "agents").glob("*/manifest.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        if spec["agent_id"] == "voice.jarvis":
            continue
        for kw in spec.get("routing_keywords", []):
            rows.append((spec["agent_id"], kw))
    return rows


def train(rows, *, epochs=40, lr=0.35, l2=1e-5, seed=7, class_weights=None):
    classes = sorted({label for label, _ in rows})
    index = {c: i for i, c in enumerate(classes)}
    data = [(index[label], features(text)) for label, text in rows]
    vocab = sorted({f for _, feats in data for f in feats})
    weights = {f: [0.0] * len(classes) for f in vocab}
    bias = [0.0] * len(classes)
    rng = random.Random(seed)
    for epoch in range(epochs):
        rng.shuffle(data)
        step = lr / (1 + 0.1 * epoch)
        for y, feats in data:
            scores = list(bias)
            for f in feats:
                w = weights[f]
                for i in range(len(classes)):
                    scores[i] += w[i]
            top = max(scores)
            exps = [math.exp(s - top) for s in scores]
            z = sum(exps)
            for i in range(len(classes)):
                grad = exps[i] / z - (1.0 if i == y else 0.0)
                bias[i] -= step * grad
                for f in feats:
                    w = weights[f]
                    w[i] -= step * (grad + l2 * w[i])
    return classes, bias, weights


PRUNE = 0.15


def dump(classes, bias, weights, *, version, floors=None, default_floor=0.7):
    pruned = {f: [round(v, 3) for v in w] for f, w in weights.items() if any(abs(v) > PRUNE for v in w)}
    return {
        "version": version,
        "classes": classes,
        "bias": [round(b, 3) for b in bias],
        "weights": pruned,
        "floors": floors or {"memory.notes": 0.85},
        "default_floor": default_floor,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train-sets", default="", help="comma separated set names to include")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--synth-per-agent", type=int, default=60)
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", default="candidate")
    ap.add_argument("--floor", type=float, default=0.7)
    args = ap.parse_args()
    rows = generate(args.seed, args.synth_per_agent) + manifest_rows()
    for name in filter(None, args.train_sets.split(",")):
        rows += load_set(SETS_DIR / f"{name}.txt")
    classes, bias, weights = train(rows, seed=args.seed)
    payload = dump(classes, bias, weights, version=args.version, default_floor=args.floor)
    Path(args.out).write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    print(f"trained on {len(rows)} rows, {len(payload['weights'])} features -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
