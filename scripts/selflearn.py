"""Nightly self-learning job for the routing advisor.

What it does (never merges anything, never edits agents or Quant):

1. Scores keyword rules and the published learned model on every labelled set
   in evaluation/sets and evaluation/inbox. New sets get a first-run score that
   is frozen in evaluation/first_run.json.
2. Generates a fresh seeded synthetic set (labelled synthetic) as held-out data.
3. Writes a failure-pattern report.
4. Trains a candidate model and applies the gates in docs/SELF_LEARNING.md.
5. Writes decision.json; the workflow opens a pull request only if it says so.

Usage: python scripts/selflearn.py --out-dir out [--date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.learned_router import LearnedRouter, NEVER_ROUTE  # noqa: E402
from evaluation import routing_eval as ev  # noqa: E402
from evaluation.synth import generate  # noqa: E402
from evaluation.train_router import dump, manifest_rows, train  # noqa: E402

PUBLISHED = ROOT / "core" / "model" / "routing_weights.json"
INBOX = ROOT / "evaluation" / "inbox"
TRAIN_KINDS = {"blind", "tuned", "training"}


def predict(router, prompt):
    return ev.predict_rules(router, prompt)


def score_rows(rows, model):
    router = ev._router(model)
    return ev.score(rows, lambda p: predict(router, p))


def load_all_sets():
    meta = ev.set_meta()
    frozen = json.loads(ev.FIRST_RUN.read_text(encoding="utf-8")) if ev.FIRST_RUN.exists() else {}
    curated, inbox_new, inbox_old = {}, {}, {}
    for path in sorted(ev.SETS_DIR.glob("routing_*.txt")):
        if meta.get(path.stem, {}).get("kind") in TRAIN_KINDS:
            curated[path.stem] = ev.load_set(path)
    for path in sorted(INBOX.glob("*.txt")):
        rows = ev.load_set(path)
        (inbox_old if f"inbox:{path.stem}" in frozen else inbox_new)[path.stem] = rows
    return curated, inbox_new, inbox_old, frozen


def fit(rows_by_set, synth_seed):
    rows = generate(synth_seed, 60) + manifest_rows()
    for sample in rows_by_set.values():
        rows += sample
    classes, bias, weights = train(rows, seed=synth_seed)
    return LearnedRouter(dump(classes, bias, weights, version=f"candidate-{synth_seed}", default_floor=0.8))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--date", default=date.today().isoformat())
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    seed = int(args.date.replace("-", ""))

    published = LearnedRouter(json.loads(PUBLISHED.read_text(encoding="utf-8")))
    curated, inbox_new, inbox_old, frozen = load_all_sets()
    trainable = dict(curated)
    trainable.update({f"inbox:{k}": v for k, v in inbox_old.items()})

    # 1. current numbers, rules vs published model
    table = {}
    for name, rows in {**curated, **{f"inbox:{k}": v for k, v in {**inbox_old, **inbox_new}.items()}}.items():
        table[name] = {"rules": score_rows(rows, None), "published": score_rows(rows, published)}

    # 2. fresh held-out data: this date's synthetic set + any brand-new inbox files
    fresh = {f"synthetic:{args.date}": generate(seed + 1000, 25)}
    fresh.update({f"inbox:{k}": v for k, v in inbox_new.items()})

    # 3. candidate, trained on everything curated or previously frozen, never on fresh data
    candidate = fit(trainable, seed)

    # 4. gates
    gates, heldout = {}, {}
    for name, rows in fresh.items():
        heldout[name] = {
            "rules": score_rows(rows, None),
            "published": score_rows(rows, published),
            "candidate": score_rows(rows, candidate),
        }
    pub_correct = sum(h["published"]["correct"] for h in heldout.values())
    cand_correct = sum(h["candidate"]["correct"] for h in heldout.values())
    total_n = sum(h["rules"]["n"] for h in heldout.values())
    margin = max(3, int(0.02 * total_n))  # ignore noise: need a real margin
    gates["beats_published_on_fresh_heldout_by_margin"] = cand_correct >= pub_correct + margin
    gates["required_margin"] = margin
    gates["heldout_correct"] = {"published": pub_correct, "candidate": cand_correct}
    # leave-one-set-out false routes on small talk: candidate must not add any
    added_fp = 0
    for name, rows in trainable.items():
        rest = {k: v for k, v in trainable.items() if k != name}
        cand_loo = fit(rest, seed)
        pub_fp = score_rows(rows, published)["false_routes_on_small_talk"]
        added_fp += max(0, score_rows(rows, cand_loo)["false_routes_on_small_talk"] - pub_fp)
    gates["no_added_small_talk_false_routes_leave_one_set_out"] = added_fp == 0
    gates["added_false_routes"] = added_fp
    never_quant = all(
        (candidate.advise(p) or ("", 0))[0] not in NEVER_ROUTE
        for rows in trainable.values() for _, p in rows
    )
    gates["never_routes_to_quant_or_front_door"] = never_quant
    model_pr = all(v for k, v in gates.items() if isinstance(v, bool))
    bookkeeping_pr = bool(inbox_new)
    decision = {
        "date": args.date,
        "open_pr": bool(model_pr or bookkeeping_pr),
        "model_changed": bool(model_pr),
        "new_inbox_sets": sorted(inbox_new),
        "gates": gates,
    }
    (out / "decision.json").write_text(json.dumps(decision, indent=2), encoding="utf-8")
    if model_pr:
        payload = {"version": f"{args.date}-auto", **{k: v for k, v in dump(
            candidate.classes, candidate.bias, candidate.weights, version=f"{args.date}-auto", default_floor=0.8).items() if k != "version"}}
        (out / "candidate_weights.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")

    # freeze first-run for brand-new inbox sets (written into the PR branch by the workflow)
    for name, rows in inbox_new.items():
        r = score_rows(rows, None)
        frozen[f"inbox:{name}"] = {"first_run_accuracy": r["accuracy"], "n": r["n"], "correct": r["correct"], "kind": "inbox", "note": "frozen at first evaluation; never overwritten"}
    (out / "first_run.json").write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # 5. failure-pattern report
    lines = [f"# Self-learning report {args.date}", "", "Advisory routing model. Numbers below are measured, not claimed.", ""]
    lines += ["| set | kind | n | rules | published model |", "|---|---|---|---|---|"]
    meta = ev.set_meta()
    for name, t in table.items():
        kind = meta.get(name, {}).get("kind", "inbox")
        lines.append(f"| {name} | {kind} | {t['rules']['n']} | {t['rules']['accuracy']:.1%} | {t['published']['accuracy']:.1%} |")
    lines += ["", "## Fresh held-out data tonight", ""]
    for name, h in heldout.items():
        lines.append(f"- {name}: rules {h['rules']['accuracy']:.1%}, published {h['published']['accuracy']:.1%}, candidate {h['candidate']['accuracy']:.1%} (n={h['rules']['n']})")
    lines += ["", "## Gates", "", "```json", json.dumps(gates, indent=2), "```", ""]
    confusion = collections.Counter()
    examples = collections.defaultdict(list)
    for t in table.values():
        for w in t["published"]["wrong"]:
            key = (w["label"], w["got"])
            confusion[key] += 1
            if len(examples[key]) < 3:
                examples[key].append(w["prompt"])
    lines += ["## Most common remaining mistakes (published model, all sets)", "", "| should go to | went to | count | examples |", "|---|---|---|---|"]
    for (label, got), count in confusion.most_common(12):
        lines.append(f"| {label} | {got} | {count} | {'; '.join(examples[(label, got)])[:160]} |")
    lines += ["", f"Decision: open PR = {decision['open_pr']} (model change = {decision['model_changed']})."]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
