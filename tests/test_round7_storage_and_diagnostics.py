"""Round 7: mission store, observability, hardening audit and env loading."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path

import pytest

from core import env as env_module
from core.bootstrap import create_runtime
from core.contracts import AgentSpec
from core.hardening import _is_placeholder, _parse_env_file, build_hardening_report, render_report
from core.mission_store import MissionStore, RESTART_ERROR
from core.observability import build_diagnostics, read_task_history, render_diagnostics
from core.policy import manifest_policy_issues
from tests.r7_helpers import req, spec


def job(task_id, status="queued", **kw):
    base = {"task_id": task_id, "agent_id": "planning.planner", "status": status, "prompt": "p",
            "accepted_at": f"2026-12-01T10:00:{int(task_id[-2:]):02d}" if task_id[-2:].isdigit() else "2026-12-01T10:00:00"}
    base.update(kw)
    return base


@pytest.fixture
def store(tmp_path, monkeypatch):
    for name in ("JARVIS_DATABASE_URL", "JARVIS_SUPABASE_FUNCTION_URL", "JARVIS_SUPABASE_FUNCTION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return MissionStore(tmp_path / "m" / "missions.sqlite3", max_retained=3)


# ---- mission store ---------------------------------------------------------

def test_store_defaults_to_sqlite_and_creates_private_file(store):
    assert store.backend == "sqlite" and store.health() == {"ok": True, "backend": "sqlite"}
    if os.name != "nt":  # POSIX permission bits are not meaningful on Windows
        assert (store.path.stat().st_mode & 0o077) == 0


def test_upsert_requires_identity_fields(store):
    for bad in ({}, {"task_id": "t"}, {"task_id": "t", "agent_id": "a"}, {"task_id": " ", "agent_id": "a", "status": "x"}):
        with pytest.raises(ValueError):
            store.upsert(bad)


def test_upsert_round_trips_nested_result_and_lowercases_status(store):
    store.upsert(job("t01", "SUCCEEDED", result={"steps": [1, {"a": None}], "text": "héllo"}, error=""))
    got = store.get("t01")
    assert got["status"] == "succeeded" and got["result"] == {"steps": [1, {"a": None}], "text": "héllo"} and got["error"] is None


def test_upsert_twice_updates_in_place(store):
    store.upsert(job("t01", "running"))
    store.upsert(job("t01", "succeeded", finished_at="2026-12-01T10:05:00"))
    assert len(store.list_recent()) == 1 and store.get("t01")["finished_at"] == "2026-12-01T10:05:00"


def test_prompt_is_truncated_to_500_chars(store):
    store.upsert(job("t01", prompt="x" * 900))
    assert len(store.get("t01")["prompt"]) == 500


def test_unserializable_result_values_are_stringified_not_fatal(store):
    store.upsert(job("t01", "succeeded", result={"when": Path("/tmp/x"), "s": {1, 2}.__class__}))
    assert store.get("t01")["result"]["when"] == str(Path("/tmp/x"))


def test_get_unknown_and_delete_unknown_are_quiet(store):
    assert store.get("nope") is None
    store.delete("nope")


def test_list_recent_orders_by_acceptance_and_honours_limit(store):
    for i in (1, 3, 2):
        store.upsert(job(f"t0{i}", "running"))
    assert [j["task_id"] for j in store.list_recent()] == ["t03", "t02", "t01"]
    ordered = [j["accepted_at"] for j in store.list_recent()]
    assert ordered == sorted(ordered, reverse=True) and len(store.list_recent(2)) == 2 and store.list_recent(0) == []


def test_prune_keeps_only_newest_terminal_jobs_but_never_drops_active_ones(store):
    store.upsert(job("t00", "running"))
    for i in range(1, 7):
        store.upsert(job(f"t0{i}", "succeeded"))
    ids = {j["task_id"] for j in store.list_recent()}
    assert "t00" in ids and len([i for i in ids if i != "t00"]) == 3


def test_recover_interrupted_marks_unfinished_and_leaves_terminal_alone(store):
    store.upsert(job("t01", "queued"))
    store.upsert(job("t02", "running"))
    store.upsert(job("t03", "failed", error="real error"))
    recovered = {j["task_id"]: j for j in store.recover_interrupted()}
    assert recovered["t01"]["status"] == recovered["t02"]["status"] == "interrupted"
    assert recovered["t01"]["error"] == RESTART_ERROR and recovered["t03"]["error"] == "real error"
    assert store.recover_interrupted()  # idempotent


def test_interrupted_jobs_count_as_terminal_for_retention(store):
    for i in range(1, 6):
        store.upsert(job(f"t0{i}", "running"))
    store.recover_interrupted()
    store.upsert(job("t06", "succeeded"))
    assert len(store.list_recent()) == 3


def test_updated_job_is_not_pruned_before_older_untouched_ones(store):
    for i in range(1, 4):
        store.upsert(job(f"t0{i}", "succeeded"))
    store.upsert(job("t01", "succeeded", error="re-run note"))  # touched most recently
    store.upsert(job("t04", "succeeded"))
    kept = {j["task_id"] for j in store.list_recent()}
    assert len(kept) == 3 and "t04" in kept


def test_concurrent_writers_do_not_corrupt_the_database(store):
    def writer(n):
        for i in range(10):
            store.upsert(job(f"w{n}-{i:02d}", "running"))
    ts = [threading.Thread(target=writer, args=(n,)) for n in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    with sqlite3.connect(store.path) as con:
        assert con.execute("SELECT count(*) FROM mission_jobs").fetchone()[0] == 50
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_half_configured_supabase_gateway_is_refused(tmp_path, monkeypatch):
    for name in ("JARVIS_DATABASE_URL", "JARVIS_SUPABASE_FUNCTION_URL", "JARVIS_SUPABASE_FUNCTION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="configured together"):
        MissionStore(tmp_path / "x.db", supabase_function_url="https://example.invalid/fn")
    with pytest.raises(RuntimeError, match="configured together"):
        MissionStore(tmp_path / "x.db", supabase_function_token="tok")


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps the sqlite file locked, so it cannot be replaced")
def test_health_reports_failure_type_without_leaking_path(store):
    store.path.unlink()
    store.path.mkdir()
    out = store.health()
    assert out["ok"] is False and out["error_type"] and "missions" not in json.dumps(out)


def test_max_retained_is_clamped_to_at_least_one(tmp_path, monkeypatch):
    monkeypatch.delenv("JARVIS_DATABASE_URL", raising=False)
    s = MissionStore(tmp_path / "c.db", max_retained=0)
    s.upsert(job("t01", "succeeded"))
    s.upsert(job("t02", "succeeded"))
    assert len(s.list_recent()) == 1


# ---- observability ---------------------------------------------------------

def test_task_history_skips_malformed_lines_and_counts_statuses(tmp_path):
    p = tmp_path / "h.jsonl"
    lines = [json.dumps({"event": "task.started", "status": "running"}), "not json", "",
             json.dumps({"event": "task.succeeded", "status": "succeeded", "task_id": "1"}),
             json.dumps({"event": "task.failed", "status": "failed", "task_id": "2"}),
             json.dumps(["list"]), json.dumps({"event": 5}),
             json.dumps({"event": "task.failed", "status": "failed", "task_id": "3"})]
    p.write_text("\n".join(lines) + "\n")
    out = read_task_history(p, limit=2)
    assert out["malformed_lines"] == 3 and out["event_count"] == 4 and out["terminal_event_count"] == 3
    assert out["status_counts"] == {"failed": 2, "succeeded": 1} and [t["task_id"] for t in out["recent_tasks"]] == ["2", "3"]


def test_task_history_missing_file_and_zero_limit(tmp_path):
    assert read_task_history(tmp_path / "none.jsonl")["event_count"] == 0
    p = tmp_path / "h.jsonl"
    p.write_text(json.dumps({"event": "task.succeeded", "status": "succeeded"}) + "\n")
    assert read_task_history(p, limit=0)["recent_tasks"] == []


def test_task_history_invalid_utf8_counts_as_malformed_not_a_crash(tmp_path):
    p = tmp_path / "h.jsonl"
    p.write_bytes(b'{"event":"task.succeeded","status":"succeeded"}\n\xff\xfe\n')
    out = read_task_history(p)
    assert out["terminal_event_count"] == 1 and out["malformed_lines"] == 1


def test_diagnostics_report_matches_a_real_runtime_after_tasks(tmp_path):
    import asyncio
    rt = create_runtime(registry_path=tmp_path / "reg.json")
    rt.audit_log_path = tmp_path / "audit.jsonl"

    async def go():
        await rt.run_task(req("make a plan then ship it", target_agent_id="planning.planner"))
        await rt.run_task(req("x", target_agent_id="deployment.launch", capabilities=("deployment.plan",)))
    asyncio.run(go())
    report = build_diagnostics(rt)
    assert report["runtime"]["executable_agents"] == len(rt.executable_agent_ids())
    assert report["task_history"]["terminal_event_count"] == 2
    text = render_diagnostics(report)
    assert "JARVIS ECOSYSTEM DIAGNOSTICS" in text and "RECENT TASKS" in text


def test_diagnostics_without_history_path_says_not_configured(tmp_path):
    rt = create_runtime(registry_path=tmp_path / "reg.json")
    rt.audit_log_path = None
    assert "(not configured)" in render_diagnostics(build_diagnostics(rt))


# ---- hardening / env -------------------------------------------------------

def test_env_parser_handles_export_quotes_comments_and_bom(tmp_path):
    p = tmp_path / ".env"
    p.write_text('\ufeff# c\nexport A="one"\nB=\'two\'\nBAD KEY=x\nC=3=4\n\nD\n', encoding="utf-8")
    assert _parse_env_file(p) == {"A": "one", "B": "two", "C": "3=4"}
    assert _parse_env_file(tmp_path / "missing") == {}


def test_placeholder_detection():
    assert all(_is_placeholder(v) for v in ("", "  ", "your_key_here", "CHANGEME", "<insert key>", "xxx", "none"))
    assert not _is_placeholder("sk-live-abc123")


def test_load_project_env_never_overrides_existing_process_env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("R7_KEEP=from_file\nR7_NEW=fresh\n")
    monkeypatch.setenv("R7_KEEP", "from_shell")
    monkeypatch.delenv("R7_NEW", raising=False)
    env_module.load_project_env(tmp_path)
    assert os.environ["R7_KEEP"] == "from_shell" and os.environ["R7_NEW"] == "fresh"
    monkeypatch.delenv("R7_NEW", raising=False)
    env_module.load_project_env(tmp_path / "no-such-dir")


def test_hardening_report_never_prints_secret_values(tmp_path):
    root = tmp_path / "proj"
    shutil_root = Path(__file__).resolve().parents[1]
    import shutil
    shutil.copytree(shutil_root / "agents", root / "agents", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(shutil_root / "core", root / "core", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "data").mkdir()
    (root / ".gitignore").write_text(".env\n.env.*\n")
    (root / ".env").write_text("TAVILY_API_KEY=your_key_here\nGROQ_API_KEY=gsk_realLookingSecret_9999999999\n")
    report = build_hardening_report(root)
    dumped = json.dumps(report) + render_report(report)
    assert "gsk_realLooking" not in dumped and report["env_values_exposed"] is False
    assert any("TAVILY_API_KEY" in w for w in report["warnings"]) and not any("GROQ" in w for w in report["warnings"])


def test_hardening_flags_unprotected_env_and_real_secret_in_example(tmp_path):
    import shutil
    src = Path(__file__).resolve().parents[1]
    root = tmp_path / "p"
    shutil.copytree(src / "agents", root / "agents", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(src / "core", root / "core", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "data").mkdir()
    (root / ".env").write_text("X=1\n")
    (root / ".env.example").write_text("OPENAI_API_KEY=sk-thisLooksLikeARealKey1234567890\n")
    report = build_hardening_report(root)
    assert report["status"] == "failed"
    assert any("does not clearly exclude" in e for e in report["errors"])
    assert any("OPENAI_API_KEY" in e for e in report["errors"])


def test_manifest_policy_requires_matching_approval_for_sensitive_capabilities():
    bad = spec("risky.agent", caps=("trading.live_order", "deployment.release"), requires_approval_for=("live_order",))
    issues = manifest_policy_issues(bad)
    assert len(issues) == 1 and "production_release" in issues[0]
    conflicting = spec("odd.agent", caps=("a",), metadata={"profile_only": True, "execution_mode": "active"})
    assert "conflicts" in manifest_policy_issues(conflicting)[0]
    assert manifest_policy_issues(spec("fine.agent")) == []


def test_every_checked_in_manifest_passes_policy_audit():
    from core.bootstrap import discover_manifests
    problems = [i for _, s in discover_manifests() for i in manifest_policy_issues(s)]
    assert problems == []
