"""Shared builders for the round 7 test files."""
from __future__ import annotations

import asyncio

from core.contracts import AgentSpec, TaskRequest, TaskResult, TaskStatus
from core.runtime import AgentRuntime


def spec(agent_id: str, caps=("x.do",), **kw) -> AgentSpec:
    return AgentSpec(agent_id=agent_id, name=kw.pop("name", agent_id.title()), role=kw.pop("role", "tester"),
                     description=kw.pop("description", "test agent"), capabilities=tuple(caps), **kw)


def runtime_with(*pairs, **rt_kwargs) -> AgentRuntime:
    rt = AgentRuntime(**rt_kwargs)
    for s, handler in pairs:
        rt.register_agent(s, handler)
    return rt


def req(prompt="do it", **kw) -> TaskRequest:
    return TaskRequest(prompt=prompt, **kw)


async def echo(task, ctx):
    return f"echo:{task.prompt}"


def drain(sub):
    items = []
    while True:
        try:
            items.append(sub.get_nowait())
        except asyncio.QueueEmpty:
            return items
