"""Behaviour checks for individual agents (offline, deterministic).

Each suite loads a labelled set from ``evaluation/sets`` and runs the real agent
in a temporary sandbox. First-run scores are frozen in ``evaluation/first_run.json``
under ``behavior:<suite>`` and never overwritten.

Run: python -m evaluation.behavior_eval [--no-freeze]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

from evaluation.routing_eval import FIRST_RUN, SETS_DIR, load_set

SEED_NOTES = ["my locker code is 4471", "chemistry practical is on Tuesday", "dentist appointment on Friday", "SAT registration closes in January"]


async def _ask(agent, prompt):
    return await agent(SimpleNamespace(prompt=prompt, context={}), None)


async def _memory(set_name: str) -> dict:
    from agents.memory_agent.agent import MemoryNotesAgent

    rows = load_set(SETS_DIR / f"{set_name}.txt")
    wrong = []
    for op, prompt in rows:
        with tempfile.TemporaryDirectory() as tmp:
            agent = MemoryNotesAgent(Path(tmp) / "notes.json")
            for note in SEED_NOTES:
                await _ask(agent, f"Remember that {note}")
            before = len(agent._read_all())
            out = await _ask(agent, prompt)
            after = len(agent._read_all())
            got = out.get("operation") if isinstance(out, dict) else "unknown"
            ok = got == op
            if op == "save":
                ok = ok and after == before + 1
            elif op == "delete":
                ok = ok and after == before - 1
            elif op in ("list", "search", "help"):
                ok = ok and after == before
            if not ok:
                wrong.append({"label": op, "got": got, "prompt": prompt})
    n = len(rows)
    return {"n": n, "correct": n - len(wrong), "accuracy": round((n - len(wrong)) / n, 4), "wrong": wrong}


async def memory_01() -> dict:
    return await _memory("memory_intents_01")


async def memory_02() -> dict:
    return await _memory("memory_intents_02")


def _planner_rows(set_name):
    rows = []
    for line in (SETS_DIR / f"{set_name}.txt").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            exp, prompt = (p.strip() for p in line.split("|", 1))
            rows.append((exp, prompt))
    return rows


async def planner_01() -> dict:
    from datetime import date

    from agents.planner_agent.agent import PlannerAgent

    rows = _planner_rows("planner_deadlines_01")
    agent, wrong = PlannerAgent(), []
    for exp, prompt in rows:
        out = await _ask(agent, prompt)
        dl = out.get("deadline")
        ok = out.get("execution_status") == "plan_only_not_executed" and bool(out.get("steps"))
        if exp == "none":
            ok = ok and dl is None
        else:
            ok = ok and bool(dl) and dl[5:] == exp and date.fromisoformat(dl) >= date.today()
        if not ok:
            wrong.append({"label": exp, "got": dl, "prompt": prompt})
    n = len(rows)
    return {"n": n, "correct": n - len(wrong), "accuracy": round((n - len(wrong)) / n, 4), "wrong": wrong}


SUITES = {"memory_intents_01": memory_01, "memory_intents_02": memory_02, "planner_deadlines_01": planner_01}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-freeze", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    frozen = json.loads(FIRST_RUN.read_text(encoding="utf-8")) if FIRST_RUN.exists() else {}
    report = {}
    for name, fn in SUITES.items():
        result = asyncio.run(fn())
        report[name] = result
        key = f"behavior:{name}"
        if key not in frozen and not args.no_freeze:
            frozen[key] = {"first_run_accuracy": result["accuracy"], "n": result["n"], "correct": result["correct"], "kind": "behavior", "note": "frozen at first evaluation; never overwritten"}
    if not args.no_freeze:
        FIRST_RUN.write_text(json.dumps(frozen, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for name, r in report.items():
            f = frozen.get(f"behavior:{name}", {})
            print(f"{name}: {r['correct']}/{r['n']} = {r['accuracy']:.1%} (first run {f.get('first_run_accuracy', 'n/a')})")
            for w in r["wrong"]:
                print("   ", w["label"], "->", w["got"], "|", w["prompt"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
