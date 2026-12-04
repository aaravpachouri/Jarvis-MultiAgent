"""Routing evaluation harness.

Scores the keyword router (rules) and, when present, the learned advisory
router on labelled prompt sets in ``evaluation/sets/*.txt`` (``label|prompt``,
label is an agent id or ``none`` for small talk). Each set's FIRST score is
written once to ``evaluation/first_run.json`` and never overwritten, so later
tuning cannot rewrite history.

Run: python -m evaluation.routing_eval [--json] [--no-freeze]
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETS_DIR = ROOT / "evaluation" / "sets"
FIRST_RUN = ROOT / "evaluation" / "first_run.json"
EXCLUDE = ("voice.jarvis",)


def load_set(path: Path) -> list[tuple[str, str]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and "|" in line and not line.startswith("#"):
            label, prompt = line.split("|", 1)
            rows.append((label.strip(), prompt.strip()))
    return rows


def _router(learned=None):
    from core.bootstrap import create_runtime
    from core.router import CapabilityRouter

    return CapabilityRouter(create_runtime(project_root=ROOT).registry, learned=learned)


def learned_from(path):
    import json as _json
    from core.learned_router import LearnedRouter

    return LearnedRouter(_json.loads(Path(path).read_text(encoding="utf-8")))


def predict_rules(router, prompt: str) -> str:
    matches = router.route(prompt, limit=1, exclude=EXCLUDE, minimum_score=1.0)
    return matches[0].agent_id if matches else "none"


def predict_with_model(router, prompt: str) -> str:
    """Rules first; the learned model is consulted by CapabilityRouter itself."""
    return predict_rules(router, prompt)


def score(rows, predict) -> dict:
    wrong, per = [], defaultdict(lambda: [0, 0])
    start = time.perf_counter()
    for label, prompt in rows:
        got = predict(prompt)
        per[label][1] += 1
        if got == label:
            per[label][0] += 1
        else:
            wrong.append({"label": label, "got": got, "prompt": prompt})
    elapsed = time.perf_counter() - start
    n = len(rows)
    # false positive = small talk (label none) that got routed to an agent
    fp = sum(1 for w in wrong if w["label"] == "none")
    missed = sum(1 for w in wrong if w["got"] == "none" and w["label"] != "none")
    confused = sum(1 for w in wrong if w["got"] != "none" and w["label"] != "none")
    return {
        "n": n,
        "correct": n - len(wrong),
        "accuracy": round((n - len(wrong)) / n, 4) if n else 0.0,
        "false_routes_on_small_talk": fp,
        "unrouted_but_should_route": missed,
        "routed_to_wrong_agent": confused,
        "ms_per_prompt": round(1000 * elapsed / max(1, n), 3),
        "per_agent": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per.items())},
        "wrong": wrong,
    }


def set_meta() -> dict:
    meta_path = SETS_DIR / "sets.json"
    return json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-freeze", action="store_true")
    parser.add_argument("--weights", help="score with these learned weights as well as rules alone")
    parser.add_argument("--only", help="comma separated set names")
    args = parser.parse_args()
    router = _router(None)
    model_router = _router(learned_from(args.weights)) if args.weights else None
    meta = set_meta()
    frozen = json.loads(FIRST_RUN.read_text(encoding="utf-8")) if FIRST_RUN.exists() else {}
    report = {}
    for path in sorted(SETS_DIR.glob("routing_*.txt")):
        name = path.stem
        if args.only and name not in args.only.split(","):
            continue
        rows = load_set(path)
        result = score(rows, lambda p: predict_rules(router, p))
        if model_router is not None:
            result["with_learned_model"] = score(rows, lambda p: predict_rules(model_router, p))
        report[name] = result
        if name not in frozen and not args.no_freeze:
            frozen[name] = {
                "first_run_accuracy": result["accuracy"],
                "n": result["n"],
                "correct": result["correct"],
                "kind": meta.get(name, {}).get("kind", "unknown"),
                "note": "frozen at first evaluation; never overwritten",
            }
    if not args.no_freeze:
        FIRST_RUN.write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for name, r in report.items():
            f = frozen.get(name, {})
            print(f"{name}: {r['correct']}/{r['n']} = {r['accuracy']:.1%} (first run {f.get('first_run_accuracy', 'n/a')}) "
                  f"smalltalk-FP={r['false_routes_on_small_talk']} unrouted={r['unrouted_but_should_route']} wrong-agent={r['routed_to_wrong_agent']} {r['ms_per_prompt']}ms")
            if "with_learned_model" in r:
                m = r["with_learned_model"]
                print(f"   + learned model: {m['correct']}/{m['n']} = {m['accuracy']:.1%} smalltalk-FP={m['false_routes_on_small_talk']} unrouted={m['unrouted_but_should_route']} wrong-agent={m['routed_to_wrong_agent']} {m['ms_per_prompt']}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
