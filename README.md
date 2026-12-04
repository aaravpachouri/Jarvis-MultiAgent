# JARVIS MultiAgent

[![CI](https://github.com/aaravpachouri/Jarvis-MultiAgent/actions/workflows/agent-network-ci.yml/badge.svg)](https://github.com/aaravpachouri/Jarvis-MultiAgent/actions/workflows/agent-network-ci.yml)
![Tests](https://img.shields.io/badge/python%20tests-872%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)

**A command center where ten specialist AI agents work as a team.** You ask for something in plain language. JARVIS works out which specialists are needed, hands each one a clear task, collects the results, and gives you one readable answer. It works fully offline, and uses a language model only if you plug one in.

Built by [Aarav Pachouri](https://github.com/aaravpachouri) as a solo project.

![JARVIS dashboard running locally with all ten agents ready](docs/images/dashboard.png)

*The dashboard running locally from this repo: 10 of 10 agents ready, live activity from the runtime event bus, and the mission console.*

## Contents

- [What it does](#what-it-does)
- [See it work: three demos](#see-it-work-three-demos)
- [The agents](#the-agents)
- [How it fits together](#how-it-fits-together)
- [Offline mode vs model-backed mode](#offline-mode-vs-model-backed-mode)
- [Quick start](#quick-start)
- [Tests and CI](#tests-and-ci)
- [Design choices](#design-choices)
- [Docs](#docs)
- [Known limits](#known-limits)

## What it does

Ask JARVIS for something like *"Make me a 6-day study plan for my SAT on December 5"* or *"Research spaced repetition, plan a study schedule, and draft a report."* It then:

1. **Routes** the request to the right specialist by matching capabilities, not by hard-coded rules per agent.
2. **Splits** compound requests into a dependency-aware workflow, so independent steps run in parallel and dependent steps wait for their inputs.
3. **Delegates** each step as a typed task with an ID, a parent and a timeout. Agents can hand work to each other.
4. **Reports honestly.** An agent shows `ready` only if a real handler is registered. If a step fails, the steps that depended on it are marked blocked, not faked. If a source search came back partial, the answer says so.
5. **Answers once.** Results are merged into one short, readable response: study plans grouped by day with a "Start here" line, note recall that shows the actual notes, research that leads with the best sources and a plain note on how far to trust them.

## See it work: three demos

Each clip is 30 to 35 seconds of a real terminal session against this repo, with no model key set. Click a picture to open the video.

### 1. A complex multi-agent mission

Planner builds the mission graph, then Forge inspects the whole codebase: 226 files scanned, a verified symbol index of the Python source, and a clear statement of what it did not do (no files changed, no commands run).

[![Demo 1: complex mission](docs/demo/01-complex-mission.png)](docs/demo/01-complex-mission.mp4)

### 2. Memory and planning in one session

Memory saves a reminder and recalls it by topic, showing the saved note itself. Planner then turns "6-day SAT plan, exam on December 5" into steps grouped by due day, with a short effort word on each step and a watch-out list.

[![Demo 2: memory and planner](docs/demo/02-memory-and-planner.png)](docs/demo/02-memory-and-planner.mp4)

### 3. Research, plan, report: three agents in sequence

Athena researches a topic through Scout's search, Planner builds a plan from the sources it found, and Scribe drafts the report. The answer is short: top sources, how far to trust them, the plan, the draft. The plan keeps the deadline from your request and groups steps by day. The recording shows two live runs: the first with "6-day study plan for my SAT on December 5", the second with the "peer-reviewed studies" wording, which gives loosely related scholarly sources. When search returns nothing, Jarvis says no sources were found and does not invent a plan (covered by tests; the earlier recording showed it live).

[![Demo 3: research, plan, report](docs/demo/03-research-plan-report.png)](docs/demo/03-research-plan-report.mp4)

> **About these recordings.** Demos 1 and 2 were recorded on 1 December 2026 against `main` at commit `25cf966`; demo 3 was re-recorded the same day against `main` at commit `4175c13` (round 9). All offline, no model key. Demo 3 uses live search, so sources are web results and scholarly records, and the answer says they were not opened or verified. The technical-details section of each answer is cut from the recording for length; it prints in a real run.

## The agents

| Agent | Job |
| --- | --- |
| **JARVIS** | The front door. Classifies requests, routes, delegates and writes the final answer. |
| **Scout** | Web and source search. |
| **Athena** | Research and evidence. Keeps source and provenance, flags partial coverage, pulls relevant lines from supplied text. |
| **Forge** | Code analysis, inside a bounded workspace. Verifies its writes and can roll back a failed change. |
| **Planner** | Turns goals into dated, dependency-aware plans with effort sizes and a critical path. |
| **Scribe** | Documents and email drafts. Output is always marked as a draft. |
| **Atlas** | Systems and API integration plans. Plans only. |
| **Launch** | Deployment preflight checks. Checks only. |
| **Quant** | Market research. Never places trades. |
| **Memory & Notes** | Saves and recalls notes and reminders locally. |

## How it fits together

```text
request -> JARVIS (router) -> specialist agents -> typed results -> one answer -> dashboard
              |                     |
        capability routing     delegation, timeouts,
        from agent manifests   per-agent concurrency, event bus
```

| Layer | Path | Role |
| --- | --- | --- |
| Contracts | `core/contracts.py` | Typed tasks, results and events. Every task carries task, parent and correlation IDs. |
| Registry and router | `core/registry.py`, `core/router.py` | Agents are discovered from `agents/*/manifest.json`. Adding one needs no router change. |
| Runtime | `core/runtime.py` | Async handlers with bounded concurrency, per-task timeouts, delegation and recovery. |
| Workflow | `core/workflow.py` | Dependency graph. Independent steps run together. Steps behind a failed step are marked blocked. |
| Policy and hardening | `core/policy.py`, `core/hardening.py` | Input limits, permission checks, output limits. |
| Observability | `core/event_bus.py`, `core/observability.py` | In-process events and a metadata-only audit log. Prompts and results are not logged. |
| Presentation | `core/presentation.py` | Turns raw agent results into the short, readable answer. |
| Dashboard | `dashboard_server.py`, `dashboard/` | Live mission console. Mission records go to SQLite. |

Each agent is a folder with a `manifest.json`, an `agent.py` and `instructions.md`. Full detail in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Offline mode vs model-backed mode

JARVIS is built to be useful with no API key, and to say plainly when it is not using a model.

| | Offline (default, no key) | Model-backed (Gemini, then Groq, then local Ollama) |
| --- | --- | --- |
| Routing and workflows | Yes | Yes |
| Planner | Yes, deterministic dated plans | Same engine |
| Memory & Notes | Yes, local files | Same |
| Forge | Deterministic workspace analysis and symbol index | Adds semantic code review |
| Athena | Offline analysis of supplied context, source tracking | Adds model synthesis |
| Open-ended chat | Limited | Yes |

Honest status: every test and every demo here ran in offline mode. The model-backed path is wired in and gated behind a provider key, but the 872 tests do not exercise a live model, and the demos do not show one. Treat model-backed output quality as unmeasured until you try it with your own key.

## Quick start

Requires Python 3.12+.

```bash
git clone https://github.com/aaravpachouri/Jarvis-MultiAgent.git
cd Jarvis-MultiAgent
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env          # optional: add a model provider key

python main.py list                                         # the ten agents and whether each is ready
python main.py route "Write a step by step plan for launching a website"
python main.py run "Make me a 6-day study plan for my SAT on December 5, 2026."
python main.py run "Remind me to submit my recommendation form tomorrow at 6pm."
python dashboard_server.py                                  # dashboard at http://127.0.0.1:8765
```

## Tests and CI

```bash
python -m pytest -q                       # 872 Python tests
node --test dashboard/tests/*.test.cjs    # dashboard tests
```

- **872 Python tests**, all passing on `main`. They cover routing, the runtime and workflow engine (including failed and blocked steps), memory search, planner dates, log recovery, and agent-to-agent handoffs. All run offline with no model key.
- **CI** runs the suite on Ubuntu and Windows on every push and pull request ([workflow](.github/workflows/agent-network-ci.yml)). Windows runs have caught real bugs, such as timestamp ties in note ordering.
- The test suite was grown in rounds, each one adding harder cases and fixing what they found. The round-by-round story is in the [development log](docs/DEVELOPMENT_LOG.md).

## Self-learning

A small learned routing advisor fills in when keyword rules and the chat model both come up empty, and a nightly job measures the system and proposes better weights as gated pull requests (never merged automatically). Honest numbers, set kinds and gates: [docs/SELF_LEARNING.md](docs/SELF_LEARNING.md) and [docs/STATUS.md](docs/STATUS.md).

## Design choices

- **Capability routing over hard-coding.** Agents declare what they can do. The router matches requests to capabilities.
- **Truthful status.** Not-yet-built work is reported as not built.
- **Safe by design.** Quant never places trades. Atlas and Launch only produce plans. Forge verifies and can roll back its writes. Web pages and documents are treated as untrusted input. See [SECURITY.md](SECURITY.md).
- **Small, typed contracts** between agents, so a failure in one step is contained and visible.

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Security and limits](SECURITY.md)
- [Athena research evaluation](docs/ATHENA_RESEARCH_LAB.md)
- [Quant desk](docs/QUANT_DESK.md) and [live data setup](docs/QUANT_LIVE_SETUP.md)
- [Verification reports](docs/VERIFICATION_REPORT.md)
- [Full development log, phase by phase](docs/DEVELOPMENT_LOG.md)

## Known limits

- Single backend instance. Mission state is SQLite, so a multi-instance deployment needs a real database and queue.
- The dashboard uses one shared access key, not per-user accounts. It is not a multi-user product.
- The public dashboard link shows "waiting for runtime" unless a local runtime is connected. That is by design.
- Voice mode needs a local microphone, and its default speech-to-text sends audio to Google's web recognizer.
- Market data is research only and is not guaranteed real-time.
- An agent delegating to itself with all its concurrency slots in use waits until its timeout.
- Planner returns no plan for February 29 in a non-leap year.

## License

[MIT](LICENSE)
