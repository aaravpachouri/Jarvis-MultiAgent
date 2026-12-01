"""Round 7: runtime, delegation, policy and event-bus scenarios (offline)."""
from __future__ import annotations

import asyncio
import json

import pytest

from core.contracts import (
    AgentMessage, AgentNetworkError, AgentNotFoundError, AgentSpec, DelegationLimitError,
    DuplicateAgentError, NoCapableAgentError, TaskEvent, TaskRequest, TaskResult, TaskStatus,
)
from core.event_bus import EventBus
from core.runtime import AgentRuntime
from tests.r7_helpers import drain, echo, req, runtime_with, spec


# ---- contracts -------------------------------------------------------------

def test_agent_id_is_lowercased_and_validated():
    assert spec("  Alpha.One  ".strip().lower()).agent_id == "alpha.one"
    with pytest.raises(ValueError):
        AgentSpec(agent_id="9bad", name="n", role="r", description="d", capabilities=("a",))


def test_capabilities_are_deduplicated_and_cleaned():
    s = spec("dup.caps", caps=(" A.B ", "a.b", "", "C"))
    assert s.capabilities == ("a.b", "c")


def test_agent_without_capabilities_is_rejected():
    with pytest.raises(ValueError):
        spec("no.caps", caps=("  ", ""))


@pytest.mark.parametrize("bad", [dict(max_concurrency=0), dict(timeout_seconds=0), dict(timeout_seconds=-3)])
def test_agent_spec_numeric_guards(bad):
    with pytest.raises(ValueError):
        spec("guard.me", **bad)


def test_task_request_rejects_blank_prompt_and_bad_priority():
    with pytest.raises(ValueError):
        TaskRequest(prompt="   ")
    with pytest.raises(ValueError):
        TaskRequest(prompt="ok", priority=101)
    with pytest.raises(ValueError):
        TaskRequest(prompt="ok", timeout_seconds=0)
    with pytest.raises(ValueError):
        TaskRequest(prompt="ok", delegation_depth=-1)


def test_task_request_normalizes_target_and_copies_context():
    ctx = {"k": 1}
    r = TaskRequest(prompt="p", target_agent_id="  Some.Agent ", context=ctx)
    ctx["k"] = 2
    assert r.target_agent_id == "some.agent" and r.context["k"] == 1


def test_task_result_to_dict_round_trips_through_json():
    r = TaskResult(task_id="t", agent_id="a", status=TaskStatus.TIMED_OUT, error="slow", artifacts=("f.txt",))
    data = json.loads(json.dumps(r.to_dict()))
    assert data["status"] == "timed_out" and data["artifacts"] == ["f.txt"] and not r.succeeded


def test_agent_message_requires_type_and_sender():
    with pytest.raises(ValueError):
        AgentMessage(message_type=" ", from_agent_id="a", payload={})
    with pytest.raises(ValueError):
        AgentMessage(message_type="t", from_agent_id=" ", payload={})
    assert AgentMessage(message_type="t", from_agent_id=" A ", to_agent_id=" B ", payload={}).to_agent_id == "b"


# ---- registration / discovery ---------------------------------------------

async def test_duplicate_registration_leaves_original_handler_in_place():
    async def first(t, c): return "first"
    async def second(t, c): return "second"
    rt = runtime_with((spec("dup.agent"), first))
    with pytest.raises(DuplicateAgentError):
        rt.register_agent(spec("dup.agent"), second)
    assert (await rt.run_task(req(target_agent_id="dup.agent"))).output == "first"


async def test_replace_swaps_handler_and_keeps_single_identity():
    async def v1(t, c): return "v1"
    async def v2(t, c): return "v2"
    rt = runtime_with((spec("swap.me"), v1))
    rt.register_agent(spec("swap.me", description="new"), v2, replace=True)
    assert len(rt.registry) == 1
    assert (await rt.run_task(req(target_agent_id="swap.me"))).output == "v2"


async def test_cannot_replace_or_unregister_a_busy_agent():
    gate = asyncio.Event()
    async def slow(t, c):
        await gate.wait()
        return "done"
    rt = runtime_with((spec("busy.one"), slow))
    task = asyncio.create_task(rt.run_task(req(target_agent_id="busy.one")))
    await asyncio.sleep(0.02)
    assert rt.agent_status("busy.one").value == "busy"
    with pytest.raises(AgentNetworkError):
        rt.unregister_agent("busy.one")
    with pytest.raises(AgentNetworkError):
        rt.register_agent(spec("busy.one"), echo, replace=True)
    gate.set()
    assert (await task).succeeded
    rt.unregister_agent("busy.one")
    assert not rt.has_handler("busy.one")


async def test_profile_only_identity_is_discoverable_but_not_executable():
    rt = runtime_with((spec("live.agent", caps=("shared.cap",)), echo))
    rt.registry.register(spec("ghost.agent", caps=("shared.cap",)))
    assert {s.agent_id for s in rt.discover(("shared.cap",))} == {"live.agent", "ghost.agent"}
    assert [s.agent_id for s in rt.discover_executable(("shared.cap",))] == ["live.agent"]
    assert rt.agent_status("ghost.agent").value == "registered"
    with pytest.raises(AgentNotFoundError):
        await rt.run_task(req(target_agent_id="ghost.agent"))


async def test_disabled_agent_is_excluded_from_dispatch_and_reports_disabled():
    rt = runtime_with((spec("off.agent", enabled=False), echo), (spec("on.agent"), echo))
    assert rt.agent_status("off.agent").value == "disabled"
    r = await rt.run_task(req(capabilities=("x.do",)))
    assert r.agent_id == "on.agent"
    with pytest.raises(AgentNotFoundError):
        await rt.run_task(req(target_agent_id="off.agent"))


async def test_no_capable_agent_error_lists_available_capabilities():
    rt = runtime_with((spec("only.one", caps=("alpha.cap", "beta.cap")), echo))
    with pytest.raises(NoCapableAgentError) as exc:
        await rt.run_task(req(capabilities=("gamma.cap",)))
    assert "alpha.cap" in str(exc.value) and "beta.cap" in str(exc.value)


async def test_match_all_vs_match_any_discovery():
    rt = runtime_with((spec("a.a", caps=("c1", "c2")), echo), (spec("b.b", caps=("c2", "c3")), echo))
    assert [s.agent_id for s in rt.discover(("c1", "c2"))] == ["a.a"]
    assert {s.agent_id for s in rt.discover(("c1", "c3"), match_all=False)} == {"a.a", "b.b"}
    assert rt.discover(("c9",)) == [] and rt.discover(()) == []
    assert [s.agent_id for s in rt.discover(("c2",), limit=1)] == ["a.a"]


async def test_dispatch_prefers_less_loaded_agent():
    gate = asyncio.Event()
    async def slow(t, c):
        await gate.wait()
        return "slow"
    async def quick(t, c): return "quick"
    rt = runtime_with((spec("aaa.busy", max_concurrency=2), slow), (spec("zzz.idle", max_concurrency=2), quick))
    blocker = asyncio.create_task(rt.run_task(req(target_agent_id="aaa.busy")))
    await asyncio.sleep(0.02)
    r = await rt.run_task(req(capabilities=("x.do",)))
    assert r.agent_id == "zzz.idle"
    gate.set()
    await blocker


# ---- task outcomes ---------------------------------------------------------

async def test_sync_handler_runs_off_loop_and_succeeds():
    import threading
    seen = {}
    def sync_handler(t, c):
        seen["thread"] = threading.current_thread().name
        return {"ok": True}
    rt = runtime_with((spec("sync.agent"), sync_handler))
    r = await rt.run_task(req(target_agent_id="sync.agent"))
    assert r.succeeded and r.output == {"ok": True} and seen["thread"] != threading.main_thread().name


async def test_handler_exception_becomes_failed_result_with_lineage():
    async def boom(t, c): raise KeyError("missing")
    rt = runtime_with((spec("boom.agent"), boom))
    r = await rt.run_task(req(target_agent_id="boom.agent", requested_by="tester"))
    assert r.status is TaskStatus.FAILED and "KeyError" in r.error
    assert r.metadata["requested_by"] == "tester" and r.metadata["delegation_depth"] == 0


async def test_timeout_marks_timed_out_and_frees_the_concurrency_slot():
    async def hang(t, c): await asyncio.sleep(5)
    rt = runtime_with((spec("hang.agent", max_concurrency=1), hang))
    r = await rt.run_task(req(target_agent_id="hang.agent", timeout_seconds=0.05))
    assert r.status is TaskStatus.TIMED_OUT
    assert rt.agent_status("hang.agent").value == "ready"
    r2 = await rt.run_task(req(target_agent_id="hang.agent", timeout_seconds=0.05))
    assert r2.status is TaskStatus.TIMED_OUT


async def test_structured_error_envelope_is_a_failure_not_a_success():
    async def envelope(t, c):
        return {"error_code": "RATE_LIMIT", "error": "slow down", "retryable": True, "summary": "limited"}
    rt = runtime_with((spec("env.agent"), envelope))
    r = await rt.run_task(req(target_agent_id="env.agent"))
    assert r.status is TaskStatus.FAILED and r.metadata["retryable"] is True and r.output["error_code"] == "RATE_LIMIT"


async def test_plain_dict_with_error_but_no_code_is_still_success():
    async def soft(t, c): return {"error": "none really", "ok": True}
    rt = runtime_with((spec("soft.agent"), soft))
    assert (await rt.run_task(req(target_agent_id="soft.agent"))).succeeded


async def test_handler_returning_task_result_is_rebound_to_this_task():
    async def custom(t, c):
        return TaskResult(task_id="wrong", agent_id="wrong", status=TaskStatus.FAILED, error="own failure")
    rt = runtime_with((spec("custom.agent"), custom))
    request = req(target_agent_id="custom.agent")
    r = await rt.run_task(request)
    assert r.task_id == request.task_id and r.agent_id == "custom.agent" and r.status is TaskStatus.FAILED


async def test_cancelled_task_is_recorded_and_cancellation_propagates():
    async def hang(t, c): await asyncio.sleep(10)
    rt = runtime_with((spec("cancel.agent"), hang))
    request = req(target_agent_id="cancel.agent")
    task = asyncio.create_task(rt.run_task(request))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rt.get_task_result(request.task_id).status is TaskStatus.CANCELLED


async def test_result_cache_is_bounded_but_keeps_newest():
    rt = runtime_with((spec("cache.agent"), echo))
    rt.MAX_RETAINED_TASK_RESULTS = 5
    ids = []
    for i in range(9):
        r = req(f"p{i}", target_agent_id="cache.agent")
        ids.append(r.task_id)
        await rt.run_task(r)
    assert rt.get_task_result(ids[0]) is None and rt.get_task_result(ids[-1]).output == "echo:p8"
    assert len(rt._task_results) == 5


# ---- policy ----------------------------------------------------------------

async def test_unapproved_sensitive_capability_is_blocked_before_handler_runs():
    calls = []
    async def handler(t, c): calls.append(1)
    s = spec("pub.agent", caps=("external_publish",))
    rt = runtime_with((s, handler))
    r = await rt.run_task(req(capabilities=("external_publish",)))
    assert r.status is TaskStatus.FAILED and r.metadata["policy_denied"] and not calls
    assert r.metadata["missing_approvals"] == ["external_publish"]


async def test_approval_in_context_unlocks_the_exact_action_only():
    async def handler(t, c): return "published"
    s = spec("pub2.agent", caps=("external_publish", "filesystem.write"))
    rt = runtime_with((s, handler))
    ok = await rt.run_task(req(capabilities=("external_publish",), context={"approved_actions": ["external_publish"]}))
    assert ok.succeeded
    both = await rt.run_task(req(capabilities=("external_publish", "filesystem.write"),
                                 context={"approved_actions": ["external_publish"]}))
    assert both.metadata["missing_approvals"] == ["filesystem.write"]


async def test_requested_actions_gate_even_without_capability_field():
    s = spec("gate.agent", caps=("anything",), requires_approval_for=("data.write",))
    rt = runtime_with((s, echo))
    blocked = await rt.run_task(req(target_agent_id="gate.agent", context={"requested_actions": ["data.write"]}))
    assert blocked.metadata["missing_approvals"] == ["data.write"]
    allowed = await rt.run_task(req(target_agent_id="gate.agent",
                                    context={"requested_actions": ["data.write"], "approved_actions": ["DATA.WRITE"]}))
    assert allowed.succeeded


async def test_explicit_target_cannot_bypass_capability_contract():
    rt = runtime_with((spec("narrow.agent", caps=("only.this",)), echo))
    r = await rt.run_task(req(target_agent_id="narrow.agent", capabilities=("something.else",)))
    assert r.metadata["policy_denied"] and "something.else" in r.error


async def test_malformed_approval_context_is_treated_as_no_approval():
    s = spec("mal.agent", caps=("trading.live_order",))
    rt = runtime_with((s, echo))
    r = await rt.run_task(req(capabilities=("trading.live_order",), context={"approved_actions": {"live_order": True}}))
    assert r.status is TaskStatus.FAILED


async def test_user_exclusion_in_prompt_blocks_that_agent():
    rt = runtime_with((spec("coding.forge", name="Forge"), echo), (spec("planning.planner", name="Planner"), echo))
    r = await rt.run_task(req("Plan the launch but do not use Forge", target_agent_id="coding.forge"))
    assert r.metadata["policy_denied"] and "excluded" in r.error.lower()
    ok = await rt.run_task(req("Plan the launch but do not use Forge", target_agent_id="planning.planner"))
    assert ok.succeeded


# ---- delegation ------------------------------------------------------------

async def test_delegation_carries_lineage_and_context_to_child():
    seen = {}
    async def child(t, c):
        seen.update(parent=t.parent_task_id, depth=t.delegation_depth, corr=t.correlation_id, who=t.requested_by,
                    shared=t.context.get("shared"))
        return "child-ok"
    async def parent(t, c):
        r = await c.delegate("child work", agent_id="child.agent", context={"shared": "yes"})
        return r.output
    rt = runtime_with((spec("parent.agent"), parent), (spec("child.agent"), child))
    top = req(target_agent_id="parent.agent")
    r = await rt.run_task(top)
    assert r.output == "child-ok"
    assert seen == {"parent": top.task_id, "depth": 1, "corr": top.correlation_id, "who": "parent.agent", "shared": "yes"}


async def test_delegation_depth_limit_stops_runaway_recursion():
    depths = []
    async def recurse(t, c):
        depths.append(t.delegation_depth)
        r = await c.delegate("again", agent_id="rec.agent")
        return r.output
    rt = runtime_with((spec("rec.agent", max_concurrency=8), recurse), max_delegation_depth=3)
    r = await rt.run_task(req(target_agent_id="rec.agent"))
    # depth 3 is refused: the handler at depth 3 raises DelegationLimitError, which fails only that level
    assert depths == [0, 1, 2, 3]
    deepest = [x for x in rt._task_results.values() if x.metadata["delegation_depth"] == 3][0]
    assert deepest.status is TaskStatus.FAILED and "Delegation depth" in deepest.error
    assert r.succeeded


async def test_child_failure_is_visible_to_parent_not_swallowed():
    async def bad(t, c): raise RuntimeError("child exploded")
    async def parent(t, c):
        r = await c.delegate("x", agent_id="bad.child")
        return {"child_status": r.status.value, "child_error": r.error}
    rt = runtime_with((spec("par.agent"), parent), (spec("bad.child"), bad))
    r = await rt.run_task(req(target_agent_id="par.agent"))
    assert r.succeeded and r.output["child_status"] == "failed" and "child exploded" in r.output["child_error"]


async def test_delegate_to_excluded_agent_is_denied_without_running_it():
    ran = []
    async def forge(t, c): ran.append(1); return "ran"
    async def parent(t, c):
        r = await c.delegate("write code", agent_id="coding.forge")
        return r.metadata
    rt = runtime_with((spec("coding.forge", name="Forge"), forge), (spec("lead.agent"), parent))
    r = await rt.run_task(req("Build it, without Forge", target_agent_id="lead.agent"))
    assert r.output["policy_denied"] is True and not ran


async def test_retry_requires_retry_safe_flag_and_runs_until_success():
    attempts = []
    async def flaky(t, c):
        attempts.append(t.context["recovery"]["attempt"])
        if len(attempts) < 3:
            raise ConnectionError("blip")
        return "finally"
    async def parent(t, c):
        with pytest.raises(ValueError):
            await c.delegate("x", agent_id="flaky.agent", max_attempts=2)
        r = await c.delegate("x", agent_id="flaky.agent", max_attempts=3, retry_safe=True)
        return r.output
    rt = runtime_with((spec("flaky.agent"), flaky), (spec("retry.parent"), parent))
    r = await rt.run_task(req(target_agent_id="retry.parent"))
    assert r.output == "finally" and attempts == [1, 2, 3]


async def test_timeouts_are_never_retried_even_when_retry_safe():
    attempts = []
    async def slow(t, c):
        attempts.append(1)
        await asyncio.sleep(1)
    async def parent(t, c):
        r = await c.delegate("x", agent_id="slow.child", max_attempts=3, retry_safe=True, timeout_seconds=0.05)
        return r.status.value
    rt = runtime_with((spec("slow.child"), slow), (spec("slow.parent"), parent))
    r = await rt.run_task(req(target_agent_id="slow.parent"))
    assert r.output == "timed_out" and len(attempts) == 1


async def test_capability_fallback_only_when_opted_in():
    async def broken(t, c): raise RuntimeError("down")
    async def backup(t, c): return "from-backup"
    async def parent(t, c):
        no_fb = await c.delegate("x", capabilities=("svc.run",), agent_id="primary.svc")
        fb = await c.delegate("x", capabilities=("svc.run",), agent_id="primary.svc", allow_fallback=True)
        return no_fb.status.value, fb.agent_id, fb.output
    rt = runtime_with((spec("primary.svc", caps=("svc.run",)), broken),
                      (spec("backup.svc", caps=("svc.run",)), backup), (spec("fb.parent"), parent))
    r = await rt.run_task(req(target_agent_id="fb.parent"))
    assert r.output == ("failed", "backup.svc", "from-backup")


async def test_delegate_many_preserves_order_and_runs_concurrently():
    order = []
    async def worker(t, c):
        n = int(t.prompt)
        await asyncio.sleep(0.15 - n * 0.04)
        order.append(n)
        return n * 10
    async def parent(t, c):
        results = await c.delegate_many([{"prompt": str(i), "agent_id": "w.agent"} for i in range(3)])
        return [r.output for r in results]
    rt = runtime_with((spec("w.agent", max_concurrency=3), worker), (spec("fan.parent"), parent))
    r = await rt.run_task(req(target_agent_id="fan.parent"))
    assert r.output == [0, 10, 20] and order == [2, 1, 0]


async def test_delegate_many_rejects_blank_prompt_and_empty_list_is_empty():
    async def parent(t, c):
        assert await c.delegate_many([]) == []
        with pytest.raises(ValueError):
            await c.delegate_many([{"prompt": " ", "agent_id": "w2.agent"}])
        return "checked"
    rt = runtime_with((spec("w2.agent"), echo), (spec("fan2.parent"), parent))
    assert (await rt.run_task(req(target_agent_id="fan2.parent"))).output == "checked"


# ---- messaging and events --------------------------------------------------

async def test_inbox_message_round_trip_between_agents():
    async def listener(t, c):
        m = await c.receive_message(timeout=1)
        return m.payload["n"] + 1
    rt = runtime_with((spec("listen.agent"), listener), (spec("send.agent"), echo))
    task = asyncio.create_task(rt.run_task(req(target_agent_id="listen.agent")))
    await asyncio.sleep(0.02)
    await rt.send_message(AgentMessage("ping", "send.agent", {"n": 41}, to_agent_id="listen.agent"))
    assert (await task).output == 42


async def test_message_to_unknown_agent_fails_and_full_inbox_is_reported():
    rt = runtime_with((spec("inbox.agent"), echo))
    with pytest.raises(AgentNotFoundError):
        await rt.send_message(AgentMessage("m", "a", {}, to_agent_id="nobody.here"))
    for i in range(128):
        await rt.send_message(AgentMessage("m", "a", {"i": i}, to_agent_id="inbox.agent"))
    with pytest.raises(AgentNetworkError):
        await rt.send_message(AgentMessage("m", "a", {}, to_agent_id="inbox.agent"))


async def test_receive_timeout_raises_instead_of_hanging():
    rt = runtime_with((spec("quiet.agent"), echo))
    with pytest.raises(asyncio.TimeoutError):
        await rt.receive_message("quiet.agent", timeout=0.05)


async def test_lifecycle_events_are_published_in_order():
    rt = runtime_with((spec("ev.agent"), echo))
    sub = rt.bus.subscribe()
    await rt.run_task(req(target_agent_id="ev.agent"))
    kinds = [getattr(i, "event_type", None) or i.message_type for i in drain(sub)]
    assert kinds.index("task.started") < kinds.index("task.succeeded")


def test_event_bus_filters_and_drops_oldest_when_full():
    bus = EventBus(default_queue_size=2)
    only_a = bus.subscribe({"a"})
    everything = bus.subscribe(queue_size=2)
    for i, kind in enumerate(["a", "b", "a", "b", "a"]):
        bus.publish(TaskEvent(kind, f"t{i}"))
    assert [e.task_id for e in drain(only_a)] == ["t2", "t4"]
    assert [e.task_id for e in drain(everything)] == ["t3", "t4"] and everything.dropped_count == 3


def test_event_bus_unsubscribe_closes_and_stops_delivery():
    bus = EventBus()
    sub = bus.subscribe()
    assert bus.subscriber_count == 1
    bus.unsubscribe(sub)
    assert bus.publish(TaskEvent("a", "t")) == 0 and sub.closed and bus.subscriber_count == 0
    with pytest.raises(ValueError):
        EventBus(default_queue_size=0)


async def test_action_scope_emits_started_and_failed_with_error_type_only():
    async def doomed(t, c):
        with c.action("risky op with $ymbols!", action_type="bogus", metadata={"secret": "no", "count": 3}):
            raise OSError("path /home/secret")
    rt = runtime_with((spec("act.agent"), doomed))
    sub = rt.bus.subscribe({"agent.action.started", "agent.action.failed"})
    await rt.run_task(req(target_agent_id="act.agent"))
    started, failed = drain(sub)
    assert started.payload["action_type"] == "tool" and started.payload["count"] == 3 and "secret" not in started.payload
    assert failed.payload["error_type"] == "OSError" and "path" not in json.dumps(failed.payload)
    assert "$" not in started.payload["action_name"]


async def test_audit_log_never_contains_prompt_or_error_text(tmp_path):
    async def boom(t, c): raise RuntimeError("TOPSECRET-error-text")
    log = tmp_path / "audit" / "log.jsonl"
    rt = runtime_with((spec("aud.agent"), boom), audit_log_path=log)
    await rt.run_task(req("TOPSECRET-prompt", target_agent_id="aud.agent"))
    text = log.read_text()
    assert "TOPSECRET" not in text
    lines = [json.loads(l) for l in text.splitlines()]
    assert [l["event"] for l in lines] == ["task.started", "task.failed"] and lines[-1]["error_type"] == "RuntimeError"


async def test_audit_write_failure_counts_but_does_not_fail_the_task(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    rt = runtime_with((spec("aud2.agent"), echo), audit_log_path=blocker / "sub" / "log.jsonl")
    r = await rt.run_task(req(target_agent_id="aud2.agent"))
    assert r.succeeded and rt.audit_errors >= 1
