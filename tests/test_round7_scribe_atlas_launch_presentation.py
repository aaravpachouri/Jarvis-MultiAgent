"""Round 7: Scribe, Atlas, Launch, presentation helpers and cross-agent end-to-end runs."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.atlas_agent.agent import AtlasAgent
from agents.deployment_agent.agent import DeploymentAgent
from agents.documentation_agent.agent import DocumentationAgent
from core import presentation as pr
from core.bootstrap import create_runtime
from core.contracts import TaskRequest, TaskStatus


def run(agent, prompt, ctx=None, context=None):
    return asyncio.run(agent(SimpleNamespace(prompt=prompt, context=ctx or {}), context))


# ---- Scribe ---------------------------------------------------------------

def test_scribe_email_uses_supplied_fields_and_never_invents_a_topic():
    out = run(DocumentationAgent(), "write an email", {"recipient": "Ms. Rao", "subject": "Recommendation form",
                                                        "body": "Could you submit it by Friday?", "sender": "Aarav"})
    text = out["content"]
    assert text.startswith("To: Ms. Rao\nSubject: Recommendation form") and "Could you submit it by Friday?" in text
    assert "Best regards,\nAarav" in text and out["missing_context"] == []


def test_scribe_email_topic_comes_only_from_an_explicit_about_clause():
    a = run(DocumentationAgent(), "Draft an email to my coach about moving practice to Thursday")["content"]
    assert "moving practice to Thursday" in a
    b = run(DocumentationAgent(), "Draft an email to my coach")
    assert "[topic/purpose]" in b["content"] and b["missing_context"] == ["purpose_or_body_or_key_points"]


def test_scribe_ignores_overlong_or_bracket_topics():
    long_topic = "x " * 100
    out = run(DocumentationAgent(), f"email my teacher about {long_topic}")
    assert "[topic/purpose]" in out["content"]
    out2 = run(DocumentationAgent(), "email my teacher about [fill in]")
    assert "[topic/purpose]" in out2["content"]


def test_scribe_meeting_notes_render_attendees_decisions_and_checkbox_actions():
    out = run(DocumentationAgent(), "write meeting notes", {
        "summary": "Weekly sync", "date": "2026-12-01", "attendees": ["Aarav", "Neha"],
        "decisions": ["Ship Friday"], "action_items": ["Neha books room", "Aarav tests"], "key_points": ["Budget fine"]})
    t = out["content"]
    assert "**Date:** 2026-12-01" in t and "- Aarav" in t and "- Ship Friday" in t and "- [ ] Neha books room" in t
    assert out["document_type"] == "meeting notes" and out["missing_context"] == []


def test_scribe_document_type_detection_picks_the_right_template():
    d = DocumentationAgent._document_type
    assert d("write release notes for v2") == "release notes"
    assert d("draft a changelog") == "changelog"
    assert d("write the API reference for /users") == "api reference"
    assert d("status report for the team") == "report"
    assert d("anything else at all") != "email"


def test_scribe_readme_lists_missing_context_instead_of_inventing_sections():
    out = run(DocumentationAgent(), "write a README", {"project_summary": "A multi-agent assistant"})
    assert "A multi-agent assistant" in out["content"]
    assert {"features", "usage_examples"} <= set(out["missing_context"])
    assert "Independent fact-check performed: No." in out["content"]


def test_scribe_never_claims_it_wrote_files_unless_persist_authorized():
    out = run(DocumentationAgent(), "write a status report", {"summary": "s", "key_points": ["k"]})
    assert out["draft_only"] is True and out["written_files"] == [] and out["commands_executed"] == []


def test_scribe_rejects_blank_prompt_and_non_mapping_context():
    with pytest.raises(ValueError):
        run(DocumentationAgent(), "  ")
    with pytest.raises(TypeError):
        asyncio.run(DocumentationAgent()(SimpleNamespace(prompt="write a report", context=["x"]), None))


def test_scribe_persist_failure_is_reported_as_draft_not_success(tmp_path):
    out = run(DocumentationAgent(), "write a status report", {"summary": "s", "key_points": ["k"], "persist_report": True})
    assert out["file_written"] is False and out["draft_only"] is True and "persist_error" in out


# ---- Atlas ----------------------------------------------------------------

def test_atlas_without_inputs_asks_for_them_and_makes_no_external_calls():
    out = run(AtlasAgent(), "integrate Stripe with my app")
    assert out["status"] == "needs_input" and len(out["evidence_gaps"]) == 4
    assert out["execution"]["external_api_calls"] == 0 and out["execution"]["credentials_accessed"] is False


def test_atlas_with_full_context_has_no_gaps_and_keeps_inputs_in_order():
    out = run(AtlasAgent(), "sync orders between Shop and Ledger", {
        "systems": ["Shop", "Ledger"], "integrations": ["POST /orders"], "available_adapters": ["http-adapter"],
        "success_criteria": ["no duplicate invoices"], "constraints": ["no PII in logs"]})
    assert out["evidence_gaps"] == [] and out["systems"] == ["Shop", "Ledger"] and out["status"] != "needs_input"


def test_atlas_nested_context_block_is_merged_and_blank_prompt_rejected():
    out = run(AtlasAgent(), "connect two services", {"atlas": {"systems": ["A", "B"]}})
    assert out["systems"] == ["A", "B"]
    with pytest.raises(ValueError):
        run(AtlasAgent(), " ")
    with pytest.raises(TypeError):
        asyncio.run(AtlasAgent()(SimpleNamespace(prompt="x", context="oops"), None))


def test_atlas_caps_list_sizes_at_40():
    out = run(AtlasAgent(), "integrate everything", {"systems": [f"S{i}" for i in range(100)]})
    assert len(out["systems"]) == 40


# ---- Launch (deployment preflight) ---------------------------------------

def launch_ctx(root: Path):
    (root / "data").mkdir(exist_ok=True)
    return SimpleNamespace(runtime=SimpleNamespace(audit_log_path=root / "data" / "task_history.jsonl"))


def test_launch_without_a_workspace_returns_needs_workspace():
    out = run(DeploymentAgent(), "deploy it", context=SimpleNamespace(runtime=SimpleNamespace(audit_log_path=None)))
    assert out["status"] == "needs_workspace" and out["deployment_performed"] is False


def test_launch_empty_project_is_blocked_with_no_recognized_config(tmp_path):
    out = run(DeploymentAgent(), "deploy this to production", context=launch_ctx(tmp_path))
    assert out["status"] == "blocked" and "No recognized deployment" in out["blockers"][0]


def test_launch_reads_package_scripts_and_flags_missing_build(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"name": "site", "scripts": {"test": "jest", "postinstall": "evil.sh"}}))
    out = run(DeploymentAgent(), "release the site", context=launch_ctx(tmp_path))
    assert out["package_metadata"]["scripts"] == {"test": "jest"}  # unrelated scripts are not echoed
    assert any("no detected build script" in b for b in out["blockers"]) and out["status"] == "blocked"


def test_launch_ready_for_review_with_build_script_and_never_executes_anything(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "vite build", "test": "vitest"}}))
    (tmp_path / "vercel.json").write_text("{}")
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("on: push")
    out = run(DeploymentAgent(), "deploy to vercel", context=launch_ctx(tmp_path))
    assert out["status"] == "ready_for_review" and out["executed_commands"] == [] and out["approval_required_before_release"]
    assert any("Vercel" in r for r in out["recommendations"]) and any(e["path"] == ".github/workflows" and e["items"] == ["ci.yml"] for e in out["evidence"])
    assert len(out["plan"]) == 6 and "approval" in out["plan"][4]["task"].lower()


def test_launch_broken_package_json_is_a_warning_not_a_crash(tmp_path):
    (tmp_path / "package.json").write_text("{not json")
    out = run(DeploymentAgent(), "deploy", context=launch_ctx(tmp_path))
    item = next(e for e in out["evidence"] if e["path"] == "package.json")
    assert "parse_warning" in item


def test_launch_skips_oversized_config_and_symlinks_pointing_outside(tmp_path):
    (tmp_path / "Dockerfile").write_text("A" * 300_000)
    outside = tmp_path.parent / "outside_launch.txt"
    outside.write_text("secret")
    (tmp_path / "Procfile").symlink_to(outside)
    out = run(DeploymentAgent(), "deploy", context=launch_ctx(tmp_path))
    assert out["evidence"] == [] and out["status"] == "blocked"


def test_launch_docker_without_platform_file_asks_to_confirm_target(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM python:3.12")
    out = run(DeploymentAgent(), "deploy", context=launch_ctx(tmp_path))
    assert any("container platform" in r for r in out["recommendations"])


def test_launch_truncates_long_requests_and_requires_a_prompt(tmp_path):
    (tmp_path / "Procfile").write_text("web: x")
    out = run(DeploymentAgent(), "deploy " + "y" * 900, context=launch_ctx(tmp_path))
    assert len(out["request"]) == 500
    with pytest.raises(ValueError):
        run(DeploymentAgent(), "", context=launch_ctx(tmp_path))


# ---- presentation ---------------------------------------------------------

def test_friendly_date_handles_timestamps_and_junk():
    assert pr.friendly_date("2026-12-05T10:30:00+00:00") == "Sat 5 Dec"
    assert pr.friendly_date(None) == "" and pr.friendly_date("2026-13-45") == "2026-13-45"


def test_format_plan_caps_risks_hides_generic_deliverables_and_numbers_steps():
    out = {"goal": "G", "steps": [{"title": "Do A for: G", "effort": "large", "due_by": "2026-12-02",
                                    "deliverable": "Recorded verification results and unresolved gaps"},
                                   {"title": "Do B", "effort": "small", "due_by": "2026-12-02", "deliverable": "A report"}],
           "risks": ["r1", "r2", "r3", "r4"], "next_action": {"title": "Do A for: G"}}
    t = pr.format_plan(out)
    assert "Start here: Do A" in t and "1. Do A (long)" in t and "2. Do B (short)" in t
    assert "Done when: A report" in t and "Recorded verification" not in t and "r4" not in t
    assert t.count("By Wed 2 Dec") == 1


def test_format_plan_without_steps_or_goal_still_renders():
    t = pr.format_plan({})
    assert t.startswith("Your plan") and "0 steps" in t


def test_format_notes_truncates_after_ten_and_shows_remainder():
    notes = [{"content": f"n{i}", "created_at": "2026-12-01T00:00:00"} for i in range(13)]
    t = pr.format_notes({"summary": "Found 13", "notes": notes})
    assert "n9" in t and "n10" not in t and "...and 3 more." in t


def test_format_scribe_translates_field_names_to_plain_requests():
    raw = "Hi\n\n---\nDraft only: x\nMissing context: `source_material_or_key_points`, `custom_field`.\n"
    t = pr.format_scribe(raw)
    assert "the notes or key points to include" in t and "custom field" in t and "`" not in t


def test_format_research_caps_visible_sources_at_five_and_keeps_full_text_at_the_end():
    items = "\n".join(f"{i}. Title {i}\n   URL: https://e.org/{i}\n   Search snippet (discovery only): Sentence {i}. More." for i in range(1, 8))
    raw = f"Athena research brief: topic\n\n{items}\n"
    t = pr.format_research(raw)
    head = t.split("Technical details")[0]
    assert head.count("https://e.org/") == 5 and "2 more sources" in head and raw.strip() in t


def test_format_research_leaves_unrecognised_text_alone():
    assert pr.format_research("just a sentence") == "just a sentence"


def test_friendly_failure_adds_hint_only_for_network_like_problems():
    assert "What to try" in pr.friendly_failure("Scout", "failed", "Connection reset by peer")
    assert "What to try" not in pr.friendly_failure("Forge", "failed", "KeyError: 'x'")
    assert "failed" in pr.friendly_failure("Forge", "failed", "")


# ---- cross-agent end-to-end ------------------------------------------------

def boot(tmp_path):
    rt = create_runtime(registry_path=tmp_path / "reg.json")
    rt.audit_log_path = tmp_path / "audit.jsonl"
    rt._handlers["memory.notes"].store_path = tmp_path / "notes.json"
    return rt


def test_notes_planner_and_scribe_chain_through_the_real_runtime(tmp_path):
    rt = boot(tmp_path)

    async def go():
        a = await rt.run_task(TaskRequest(prompt="remember that the SAT is on Dec 5", target_agent_id="memory.notes"))
        b = await rt.run_task(TaskRequest(prompt="Make a 3 day study plan for the SAT on 2026-12-05", target_agent_id="planning.planner"))
        c = await rt.run_task(TaskRequest(prompt="write an email", target_agent_id="documentation.scribe",
                                          context={"subject": "Plan", "body": f"Goal: {b.output['goal']}"}))
        d = await rt.run_task(TaskRequest(prompt="what did I note about the SAT", target_agent_id="memory.notes"))
        return a, b, c, d
    a, b, c, d = asyncio.run(go())
    assert all(r.status is TaskStatus.SUCCEEDED for r in (a, b, c, d))
    assert b.output["deadline"] == "2026-12-05" and len(b.output["steps"]) == 5
    assert "Goal: Make a 3 day study plan" in c.output["content"] and d.output["count"] == 1


def test_profile_only_agent_fails_loudly_and_audit_log_lists_both_runs(tmp_path):
    rt = boot(tmp_path)
    rt.registry.register(__import__("tests.r7_helpers", fromlist=["spec"]).spec("ghost.profile"))

    async def go():
        ok = await rt.run_task(TaskRequest(prompt="make a plan then ship", target_agent_id="planning.planner"))
        try:
            await rt.run_task(TaskRequest(prompt="x", target_agent_id="ghost.profile"))
        except Exception as exc:
            return ok, type(exc).__name__
    ok, err = asyncio.run(go())
    assert ok.succeeded and err == "AgentNotFoundError"
    events = [json.loads(l)["event"] for l in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert events == ["task.started", "task.succeeded"]


def test_policy_blocked_scribe_write_never_reaches_the_handler(tmp_path):
    rt = boot(tmp_path)
    r = asyncio.run(rt.run_task(TaskRequest(prompt="write a status report", context={"requested_actions": ["filesystem.write"]},
                                            target_agent_id="documentation.scribe")))
    assert r.status is TaskStatus.FAILED and r.metadata["missing_approvals"] == ["filesystem.write"] and r.output is None
