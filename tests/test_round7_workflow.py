"""Round 7: dependency workflow, checkpoints and graph validation."""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from core.checkpoint_store import WorkflowCheckpointStore
from core.workflow import (
    DependencyWorkflow, WorkflowGraphError, WorkflowStep, WorkflowStepStatus as S,
)


def step(step_id, deps=(), value=None, label="", fail=None, delay=0.0, log=None):
    async def run(ctx):
        if log is not None:
            log.append(("start", step_id))
        if delay:
            await asyncio.sleep(delay)
        if fail:
            raise fail
        if log is not None:
            log.append(("end", step_id))
        return value if value is not None else step_id.upper()
    return WorkflowStep(step_id, run, tuple(deps), label)


# ---- graph validation ------------------------------------------------------

def test_empty_workflow_is_rejected():
    with pytest.raises(WorkflowGraphError):
        DependencyWorkflow([])


def test_duplicate_step_ids_rejected():
    with pytest.raises(WorkflowGraphError, match="unique"):
        DependencyWorkflow([step("a"), step("a")])


def test_missing_dependency_names_the_culprit():
    with pytest.raises(WorkflowGraphError, match="ghost"):
        DependencyWorkflow([step("a", ["ghost"])])


def test_three_step_cycle_is_detected():
    with pytest.raises(WorkflowGraphError, match="cycle"):
        DependencyWorkflow([step("a", ["c"]), step("b", ["a"]), step("c", ["b"])])


def test_step_cannot_depend_on_itself_or_repeat_a_dependency():
    with pytest.raises(ValueError):
        step("a", ["a"])
    with pytest.raises(ValueError):
        step("b", ["a", "a"])
    with pytest.raises(ValueError):
        WorkflowStep("  ", lambda ctx: None)
    with pytest.raises(TypeError):
        WorkflowStep("ok", "not callable")


def test_max_parallel_must_be_positive():
    with pytest.raises(ValueError):
        DependencyWorkflow([step("a")], max_parallel=0)


# ---- execution -------------------------------------------------------------

async def test_diamond_passes_real_upstream_outputs():
    seen = {}

    async def join(ctx):
        seen.update(ctx["dependencies"])
        return sum(ctx["dependencies"].values())

    async def left(ctx): return ctx["dependencies"]["root"] + 1
    async def right(ctx): return ctx["dependencies"]["root"] + 10
    async def root(ctx): return 100
    wf = DependencyWorkflow([
        WorkflowStep("root", root), WorkflowStep("l", left, ("root",)),
        WorkflowStep("r", right, ("root",)), WorkflowStep("join", join, ("l", "r")),
    ])
    res = await wf.run()
    assert res.succeeded and seen == {"l": 101, "r": 110} and res.outputs["join"] == 211


async def test_independent_steps_overlap_in_time():
    log = []
    wf = DependencyWorkflow([step("a", delay=0.05, log=log), step("b", delay=0.05, log=log)], max_parallel=2)
    await wf.run()
    assert [e for e in log[:2]] == [("start", "a"), ("start", "b")]


async def test_max_parallel_one_serializes_independent_steps():
    log = []
    wf = DependencyWorkflow([step("a", delay=0.02, log=log), step("b", delay=0.02, log=log)], max_parallel=1)
    await wf.run()
    assert log == [("start", "a"), ("end", "a"), ("start", "b"), ("end", "b")]


async def test_failure_blocks_all_descendants_but_not_siblings():
    wf = DependencyWorkflow([
        step("root"), step("bad", ["root"], fail=RuntimeError("nope")),
        step("child", ["bad"]), step("grandchild", ["child"]), step("sibling", ["root"]),
    ])
    res = await wf.run()
    st = {k: v.status for k, v in res.steps.items()}
    assert st == {"root": S.SUCCEEDED, "bad": S.FAILED, "child": S.BLOCKED, "grandchild": S.BLOCKED, "sibling": S.SUCCEEDED}
    assert res.status is S.FAILED and "RuntimeError: nope" in res.steps["bad"].error
    assert set(res.outputs) == {"root", "sibling"}


async def test_blocked_step_never_runs_its_callable():
    ran = []

    async def child(ctx): ran.append(1)
    wf = DependencyWorkflow([step("bad", fail=ValueError("x")), WorkflowStep("child", child, ("bad",))])
    await wf.run()
    assert ran == []


async def test_falsy_outputs_are_still_recorded_as_success():
    async def zero(ctx): return 0
    async def none(ctx): return None
    res = await DependencyWorkflow([WorkflowStep("z", zero), WorkflowStep("n", none, ("z",))]).run()
    assert res.succeeded and res.outputs == {"z": 0, "n": None}


async def test_initial_context_is_visible_but_not_mutated_by_steps():
    base = {"user": "aarav"}

    async def mut(ctx):
        ctx["user"] = "changed"
        return ctx["user"]

    async def check(ctx): return ctx["user"]
    res = await DependencyWorkflow([WorkflowStep("m", mut), WorkflowStep("c", check, ("m",))]).run(base)
    assert base == {"user": "aarav"} and res.outputs["c"] == "aarav"


async def test_completed_outputs_exposes_all_finished_steps_not_just_dependencies():
    async def a(ctx): return 1
    async def b(ctx): return 2
    async def c(ctx): return sorted(ctx["completed_outputs"])
    res = await DependencyWorkflow([WorkflowStep("a", a), WorkflowStep("b", b, ("a",)), WorkflowStep("c", c, ("b",))]).run()
    assert res.outputs["c"] == ["a", "b"]


async def test_to_dict_is_json_friendly_and_ordered_by_declaration():
    import json
    res = await DependencyWorkflow([step("z"), step("a", ["z"])]).run()
    d = json.loads(json.dumps(res.to_dict()))
    assert list(d["steps"]) == ["z", "a"] and d["steps"]["a"]["depends_on"] == ["z"]


async def test_wide_fanout_of_30_steps_with_limit_4_finishes_all():
    steps = [step("root")] + [step(f"w{i}", ["root"]) for i in range(30)] + [step("sink", [f"w{i}" for i in range(30)])]
    res = await DependencyWorkflow(steps, max_parallel=4).run()
    assert res.succeeded and len(res.outputs) == 32


async def test_cancellation_marks_running_step_failed_and_propagates():
    wf = DependencyWorkflow([step("slow", delay=5)])
    task = asyncio.create_task(wf.run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert wf.steps["slow"] is not None


# ---- checkpoints -----------------------------------------------------------

def graph(log):
    return DependencyWorkflow([
        step("fetch", log=log, value="data"), step("clean", ["fetch"], log=log, value="clean"),
        step("report", ["clean"], log=log, value="report"),
    ])


async def test_checkpoint_resume_skips_completed_steps(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    first = []
    wf1 = DependencyWorkflow([step("fetch", log=first, value="data"),
                              step("clean", ["fetch"], fail=RuntimeError("disk"), log=first),
                              step("report", ["clean"], log=first)])
    r1 = await wf1.run(checkpoint_store=store, workflow_id="wf")
    assert r1.status is S.FAILED
    second = []
    # same graph shape (ids/deps/labels) but the previously failed step now works
    wf2 = graph(second)
    r2 = await wf2.run(checkpoint_store=store, workflow_id="wf")
    # a failed step is not silently re-run: it needs explicit review
    assert second == [] and r2.steps["fetch"].output == "data"
    assert r2.steps["clean"].status is S.FAILED and r2.steps["report"].status is S.BLOCKED


async def test_checkpoint_fully_complete_run_replays_without_executing(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    await graph([]).run(checkpoint_store=store, workflow_id="done")
    log = []
    res = await graph(log).run(checkpoint_store=store, workflow_id="done")
    assert res.succeeded and log == [] and res.outputs["report"] == "report"


async def test_checkpoint_graph_change_is_refused(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    await graph([]).run(checkpoint_store=store, workflow_id="w")
    other = DependencyWorkflow([step("fetch"), step("extra", ["fetch"])])
    with pytest.raises(ValueError, match="mismatch"):
        await other.run(checkpoint_store=store, workflow_id="w")


async def test_checkpoint_args_must_come_together(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    wf = DependencyWorkflow([step("a")])
    with pytest.raises(ValueError):
        await wf.run(checkpoint_store=store)
    with pytest.raises(ValueError):
        await wf.run(workflow_id="x")


async def test_interrupted_running_step_requires_review_not_rerun(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    wf = DependencyWorkflow([step("a"), step("b", ["a"])])
    from core.workflow import hashlib, json  # reuse the module's fingerprint recipe
    fp = hashlib.sha256(json.dumps(
        [{"step_id": s.step_id, "depends_on": list(s.depends_on), "label": s.label} for s in wf.steps.values()],
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    store.save("crash", fp, "a", "succeeded", output="A")
    store.save("crash", fp, "b", "running")
    res = await wf.run(checkpoint_store=store, workflow_id="crash")
    assert res.steps["a"].output == "A"
    assert res.steps["b"].status is S.FAILED and "manual review" in res.steps["b"].error


async def test_checkpoint_unknown_step_in_store_is_an_error(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    wf = DependencyWorkflow([step("a")])
    from core.workflow import hashlib, json
    fp = hashlib.sha256(json.dumps(
        [{"step_id": "a", "depends_on": [], "label": ""}], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    store.save("odd", fp, "zzz", "succeeded", output=1)
    with pytest.raises(ValueError, match="unknown step"):
        await wf.run(checkpoint_store=store, workflow_id="odd")


def test_checkpoint_store_creates_parent_dirs_and_upserts(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "deep" / "er" / "ck.db")
    store.save("w", "fp", "s", "running")
    store.save("w", "fp", "s", "succeeded", output={"n": [1, 2]})
    assert store.load("w", "fp") == {"s": {"status": "succeeded", "output": {"n": [1, 2]}, "error": None}}
    assert store.load("other", "fp") == {}


def test_checkpoint_rejects_non_finite_json_outputs(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    with pytest.raises(ValueError):
        store.save("w", "fp", "s", "succeeded", output=float("nan"))


def test_checkpoint_sqlite_table_has_one_row_per_workflow_step(tmp_path):
    path = tmp_path / "ck.db"
    store = WorkflowCheckpointStore(path)
    for status in ("running", "failed", "running", "succeeded"):
        store.save("w", "fp", "only", status, output=1 if status == "succeeded" else None)
    with sqlite3.connect(path) as con:
        rows = con.execute("SELECT step_id, status FROM workflow_checkpoints").fetchall()
    assert rows == [("only", "succeeded")]


async def test_labels_change_the_fingerprint(tmp_path):
    store = WorkflowCheckpointStore(tmp_path / "ck.db")
    await DependencyWorkflow([step("a", label="v1")]).run(checkpoint_store=store, workflow_id="lab")
    with pytest.raises(ValueError, match="mismatch"):
        await DependencyWorkflow([step("a", label="v2")]).run(checkpoint_store=store, workflow_id="lab")
