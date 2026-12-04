# Status (generated, do not edit by hand)

Routing: does a prompt reach the right specialist, or correctly stay unrouted (small talk)?

| set | kind | n | first run (rules, frozen) | rules now | rules + learned fallback now |
|---|---|---|---|---|---|
| routing_blind_01 | tuned | 190 | 0.5842 | 58.4% | 93.7% |
| routing_blind_02 | heldout | 165 | 0.4848 | 48.5% | 73.9% |
| routing_train_01 | training | 254 | 0.4921 | 49.2% | 90.5% |

Only `blind` sets that were never trained on say anything about new prompts. `tuned` and `training` rows are optimistic by construction.

Behaviour suites (first run frozen in evaluation/first_run.json):

- memory_intents_01: first run 53.4% (n=58)
- memory_intents_02: first run 100.0% (n=39)
