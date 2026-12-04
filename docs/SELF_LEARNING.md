# Self-learning, honestly

"Self-learning" here means one narrow, measurable thing: a small **routing advisor** that learns from labelled prompts, plus a nightly job that measures the system, reports its failures, and proposes a better advisor as a pull request. It does not rewrite agents, change Quant, or merge anything.

## What learns

`core/learned_router.py`: word and word-pair logistic regression, pure-Python inference (about 0.1 ms), weights in `core/model/routing_weights.json`.

- Used **only when no keyword rule matched** and **no chat model answered** (the front door tries a working model first).
- Never overrides or re-ranks a keyword match.
- Never routes to Quant or the JARVIS front door. Small talk is a trained class and stays unrouted.
- Needs 80% confidence (85% for Memory & Notes, because a wrong guess there saves a note nobody asked for).
- If the weights file is missing the advisor is simply off.

## The nightly loop (`.github/workflows/self-learn.yml`, about 03:07 IST)

1. Scores keyword rules and the published model on every labelled set in `evaluation/sets/` and `evaluation/inbox/`.
2. First score of each set is written once to `evaluation/first_run.json` and never overwritten.
3. Generates a fresh seeded synthetic set (clearly labelled synthetic) as held-out data.
4. Keeps one GitHub issue ("Self-learning: current failure patterns") up to date.
5. Trains a candidate and opens a pull request **only if** all gates pass:
   - beats the published model on fresh held-out data by a real margin (at least 2%, minimum 3 prompts), never trained on;
   - adds zero small-talk false routes in leave-one-set-out checks;
   - never routes to Quant or the front door;
   - the full test suite and behaviour suites pass.
6. Also opens a bookkeeping PR when a new inbox file needs its first-run score frozen.

It never merges. Needs "Allow GitHub Actions to create and approve pull requests" in repo Actions settings.

## Teaching it

Drop a file in `evaluation/inbox/` (`agent.id|prompt` per line, `none|...` for small talk). It is scored once as held-out, frozen, then trained on. Real prompts that went wrong are worth much more than synthetic ones.

## What the numbers do and do not say

See `docs/STATUS.md` (generated). Sets written by the same assistant that wrote the rules and the model are not independent evidence. Set kinds: `blind` (first-run clean), `tuned` (used to fix things afterwards), `training`, `heldout` (never trained on; the cleanest generalisation number). Synthetic nightly sets measure regressions, not real-world accuracy.

## Other suites

`python -m evaluation.behavior_eval` runs agent behaviour checks (currently Memory & Notes intent handling) with the same first-run freezing.
