"""Regenerate docs/STATUS.md from the real evaluation numbers."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.learned_router import load_default  # noqa: E402
from evaluation import routing_eval as ev  # noqa: E402


def main() -> int:
    meta, frozen = ev.set_meta(), json.loads(ev.FIRST_RUN.read_text(encoding="utf-8"))
    rules, model = ev._router(None), ev._router(load_default())
    lines = ["# Status (generated, do not edit by hand)", "",
             "Routing: does a prompt reach the right specialist, or correctly stay unrouted (small talk)?", "",
             "| set | kind | n | first run (rules, frozen) | rules now | rules + learned fallback now |", "|---|---|---|---|---|---|"]
    for path in sorted(ev.SETS_DIR.glob("routing_*.txt")):
        rows = ev.load_set(path)
        r = ev.score(rows, lambda p: ev.predict_rules(rules, p))
        m = ev.score(rows, lambda p: ev.predict_rules(model, p))
        f = frozen.get(path.stem, {}).get("first_run_accuracy", "n/a")
        lines.append(f"| {path.stem} | {meta.get(path.stem, {}).get('kind', '?')} | {len(rows)} | {f} | {r['accuracy']:.1%} | {m['accuracy']:.1%} |")
    lines += ["", "Only `blind` sets that were never trained on say anything about new prompts. `tuned` and `training` rows are optimistic by construction.", "",
              "Behaviour suites (first run frozen in evaluation/first_run.json):", ""]
    for k, v in sorted(frozen.items()):
        if k.startswith("behavior:"):
            lines.append(f"- {k[9:]}: first run {v['first_run_accuracy']:.1%} (n={v['n']})")
    (ROOT / "docs" / "STATUS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
