"""Round 7: Forge safety and rollback, Scout parsing helpers, Athena query building (all offline)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.coding_agent.agent import ForgeAgent, ForgeError
from agents.research_agent.agent import ResearchAgent
from agents.search_agent import agent as scout


class OfflineModel:
    configured = False

    async def complete(self, messages):
        raise AssertionError("offline model must never be called")


class ScriptedModel:
    configured = True

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    async def complete(self, messages):
        self.calls += 1
        return self.replies.pop(0)


def forge(tmp_path, model=None):
    return ForgeAgent(workspace=tmp_path, model=model or OfflineModel())


def call(agent, prompt):
    return asyncio.run(agent(SimpleNamespace(prompt=prompt, context={}), None))


def passing(agent):
    agent._run_tests = lambda quiet=True: "Verification: PASSED\nExit code: 0"
    return agent


def failing(agent):
    agent._run_tests = lambda quiet=True: "Verification: FAILED (exit code 1)\n1 failed"
    return agent


# ---- Forge classification --------------------------------------------------

def test_forge_classify_read_only_constraint_beats_write_verbs():
    c = ForgeAgent._classify
    assert c("Inspect the repository. Do not modify or create files.") == "inspect"
    assert c("fix the router bug") == "implement"
    assert c("why does the planner ignore my date? explain") == "analyze"
    assert c("run the tests and verify") == "test"
    assert c("something vague") == "analyze"


def test_forge_classify_without_writing_is_read_only_but_plain_write_is_not():
    c = ForgeAgent._classify
    assert c("review the codebase without changing any files") == "inspect"
    assert c("write a function that parses dates") == "implement"


# ---- Forge JSON parsing ----------------------------------------------------

def test_parse_json_accepts_fences_preamble_and_bom():
    p = ForgeAgent._parse_json
    assert p('```json\n{"a": 1}\n```') == {"a": 1}
    assert p('Sure! Here you go: {"a": {"b": 2}} Hope it helps') == {"a": {"b": 2}}
    assert p('\ufeff{"x": true}') == {"x": True}


def test_parse_json_rejects_empty_arrays_and_broken_json():
    for bad in ("", "   ", "[1, 2]", "{broken", "no json here"):
        with pytest.raises(ForgeError):
            ForgeAgent._parse_json(bad)
    with pytest.raises(ForgeError):
        ForgeAgent._parse_json(None)


# ---- Forge path safety -----------------------------------------------------

def test_safe_path_rejects_traversal_absolute_null_and_secret_names(tmp_path):
    f = forge(tmp_path)
    for bad in ("../evil.py", "/etc/passwd", "a/../../b.py", "x\x00y", "", "  ", ".env", "config/secrets.json",
                "my_api_key.txt", "node_modules/x.js", ".git/config", "\\\\server\\share\\a.py"):
        with pytest.raises(ForgeError):
            f._safe_path(bad)
    assert f._safe_path("src/new_module.py") == (tmp_path / "src" / "new_module.py").resolve()


def test_safe_path_rejects_symlink_escape(tmp_path):
    outside = tmp_path.parent / "outside_r7"
    outside.mkdir(exist_ok=True)
    (tmp_path / "link").symlink_to(outside)
    with pytest.raises(ForgeError, match="escapes"):
        forge(tmp_path)._safe_path("link/file.py")


def test_safe_path_must_exist_flag(tmp_path):
    f = forge(tmp_path)
    with pytest.raises(ForgeError, match="does not exist"):
        f._safe_path("ghost.py", must_exist=True)
    (tmp_path / "real.py").write_text("x")
    assert f._safe_path("real.py", must_exist=True).name == "real.py"


def test_forge_refuses_missing_workspace(tmp_path):
    with pytest.raises(ForgeError):
        ForgeAgent(workspace=tmp_path / "nope", model=OfflineModel())


# ---- Forge implement flow --------------------------------------------------

def test_implement_writes_verified_files_and_reports_them(tmp_path):
    model = ScriptedModel(json.dumps({"summary": "Adds add()", "files": [{"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"}]}))
    out = call(passing(forge(tmp_path, model)), "implement an add function")
    assert (tmp_path / "calc.py").read_text().startswith("def add") and "calc.py" in out and "PASSED" in out


def test_failed_verification_rolls_back_overwrites_and_new_files(tmp_path):
    (tmp_path / "keep.py").write_text("ORIGINAL")
    model = ScriptedModel(json.dumps({"summary": "s", "files": [
        {"path": "keep.py", "content": "CHANGED"}, {"path": "brand_new.py", "content": "x = 1"}]}))
    with pytest.raises(ForgeError, match="verification did not pass"):
        call(failing(forge(tmp_path, model)), "implement the thing")
    assert (tmp_path / "keep.py").read_text() == "ORIGINAL" and not (tmp_path / "brand_new.py").exists()
    backups = list((tmp_path / ".jarvis_forge_backups").rglob("keep.py"))
    assert backups and backups[0].read_text() == "ORIGINAL"


def test_unknown_verification_result_is_treated_as_failure(tmp_path):
    f = forge(tmp_path, ScriptedModel(json.dumps({"summary": "s", "files": [{"path": "a.py", "content": "1"}]})))
    f._run_tests = lambda quiet=True: "pytest crashed with no exit code"
    with pytest.raises(ForgeError):
        call(f, "implement a")
    assert not (tmp_path / "a.py").exists()


def test_legacy_exit_code_output_is_normalised_to_passed(tmp_path):
    f = forge(tmp_path, ScriptedModel(json.dumps({"summary": "s", "files": [{"path": "a.py", "content": "1"}]})))
    f._run_tests = lambda quiet=True: "Exit code: 0\n1 passed"
    assert "Verification: PASSED" in call(f, "implement a")


def test_first_bad_reply_is_repaired_by_one_retry(tmp_path):
    model = ScriptedModel("not json at all", json.dumps({"summary": "fixed", "files": [{"path": "ok.py", "content": "y = 2"}]}))
    out = call(passing(forge(tmp_path, model)), "implement ok")
    assert model.calls == 2 and (tmp_path / "ok.py").exists() and "fixed" in out


def test_two_bad_replies_change_nothing(tmp_path):
    model = ScriptedModel('{"summary": "", "files": []}', "{}")
    with pytest.raises(ForgeError, match="No files were changed"):
        call(passing(forge(tmp_path, model)), "implement nothing")
    assert list(tmp_path.iterdir()) == []


def test_unsafe_path_in_model_reply_aborts_before_any_write(tmp_path):
    model = ScriptedModel(json.dumps({"summary": "s", "files": [
        {"path": "good.py", "content": "1"}, {"path": "../escape.py", "content": "2"}]}))
    with pytest.raises(ForgeError, match="Unsafe path"):
        call(passing(forge(tmp_path, model)), "implement both")
    assert not (tmp_path / "good.py").exists() and not (tmp_path.parent / "escape.py").exists()


def test_duplicate_oversized_and_too_many_files_are_rejected(tmp_path):
    def attempt(files):
        m = ScriptedModel(json.dumps({"summary": "s", "files": files}))
        return call(passing(forge(tmp_path, m)), "implement x")
    with pytest.raises(ForgeError, match="more than once"):
        attempt([{"path": "a.py", "content": "1"}, {"path": "./a.py", "content": "2"}])
    with pytest.raises(ForgeError, match="too large"):
        attempt([{"path": "big.py", "content": "x" * 1_000_001}])
    with pytest.raises(ForgeError, match="too many"):
        attempt([{"path": f"f{i}.py", "content": "1"} for i in range(21)])
    with pytest.raises(ForgeError, match="Invalid file"):
        attempt([{"path": "a.py", "content": 5}])


def test_cannot_overwrite_a_symlink_or_directory_target(tmp_path):
    (tmp_path / "dir").mkdir()
    m = ScriptedModel(json.dumps({"summary": "s", "files": [{"path": "dir", "content": "x"}]}))
    with pytest.raises(ForgeError, match="Cannot safely overwrite"):
        call(passing(forge(tmp_path, m)), "implement dir")


# ---- Forge offline analysis ------------------------------------------------

def make_repo(tmp_path):
    (tmp_path / "router.py").write_text("class Router:\n    def route(self, text):\n        return text\n\ndef helper():\n    pass\n")
    (tmp_path / "broken.py").write_text("def oops(:\n")
    (tmp_path / "notes.md").write_text("# notes\n")
    (tmp_path / ".env").write_text("SECRET=abc123\n")
    (tmp_path / "creds_token.txt").write_text("tok")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.py").write_text("def dep(): pass\n")


def test_offline_analysis_is_deterministic_and_never_touches_the_model(tmp_path):
    make_repo(tmp_path)
    out = call(forge(tmp_path), "inspect the repository router edge cases")
    assert "router.py" in out and "Router" in out
    assert out == call(forge(tmp_path), "inspect the repository router edge cases")


def test_offline_analysis_never_leaks_secret_files_or_vendored_code(tmp_path):
    make_repo(tmp_path)
    out = call(forge(tmp_path), "analyze everything in this project and explain")
    assert "abc123" not in out and ".env" not in out and "creds_token" not in out and "dep.py" not in out


def test_offline_analysis_survives_syntax_errors_in_other_files(tmp_path):
    make_repo(tmp_path)
    assert "router.py" in call(forge(tmp_path), "explain the router module")


def test_offline_analysis_on_empty_workspace_does_not_crash(tmp_path):
    assert isinstance(call(forge(tmp_path), "inspect the repository"), str)


def test_empty_forge_task_is_rejected(tmp_path):
    with pytest.raises(ForgeError):
        call(forge(tmp_path), "   ")


def test_dict_tasks_use_description_over_prompt(tmp_path):
    (tmp_path / "a.py").write_text("def alpha(): pass\n")
    out = asyncio.run(forge(tmp_path)({"description": "explain alpha", "prompt": "ignored"}, None))
    assert "alpha" in out


# ---- Scout helpers ---------------------------------------------------------

def test_unwrap_result_url_resolves_duckduckgo_redirects_only():
    u = scout._unwrap_result_url
    assert u("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa%3Fb%3D1&rut=x") == "https://example.org/a?b=1"
    assert u("https://example.org/plain") == "https://example.org/plain"
    assert u("//example.org/proto-relative") == "https://example.org/proto-relative"
    assert u("https://duckduckgo.com/l/?nothing=1") == "https://duckduckgo.com/l/?nothing=1"


def test_public_http_url_rejects_userinfo_spaces_and_other_schemes():
    ok = scout._is_public_http_url
    assert ok("https://example.org/path") and ok("http://example.org")
    for bad in ("javascript:alert(1)", "ftp://example.org", "https://user:pw@example.org", "https://", "https://exa mple.org",
                "file:///etc/passwd", "", None):
        assert not ok(bad), bad


def test_normalise_query_strips_wake_word_and_one_command_prefix():
    n = scout._normalise_query
    assert n("Hey Jarvis, search the web for: best SAT prep books!") == "best SAT prep books"
    assert n("search for   peer-reviewed spaced repetition studies") == "peer-reviewed spaced repetition studies"
    assert n("search") == "" and n("Jarvis, look up") == "" and n("") == ""
    assert n("searching for socks") == "searching for socks"


def test_extract_target_separates_subject_from_format_instructions():
    t = scout._extract_search_target
    assert t("Search the web for the official Tavily API docs. Return three links.") == "Tavily API docs"
    assert t("find: python dataclass slots") == "python dataclass slots"
    assert t("random question about cats") == "random question about cats"


def test_scientific_research_detection_and_official_domain_constraint():
    assert scout._looks_like_scientific_research("peer-reviewed studies on sleep")
    assert not scout._looks_like_scientific_research("best pizza near me")
    assert scout._official_domain_constraints("official Tavily documentation") == ["docs.tavily.com"]
    assert scout._official_domain_constraints("tavily pricing gossip") == []


DDG_HTML = """
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2Fone">First &amp; best</a>
<a class="result__snippet">Snippet one</a></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Sponsored</a><a class="result__snippet">ad</a></div>
<div class="result"><a class="result__a" href="https://a.example/one">Duplicate</a><a class="result__snippet">dup</a></div>
<div class="result"><a class="result__a" href="javascript:void(0)">Bad scheme</a></div>
<div class="result"><a class="result__a" href="https://www.b.example/two">Second</a><a class="result__snippet">Snippet two</a></div>
"""


def test_parse_results_drops_ads_duplicates_and_bad_links():
    parsed = scout._parse_results(DDG_HTML, limit=10)
    assert [r["url"] for r in parsed] == ["https://a.example/one", "https://www.b.example/two"]
    assert parsed[1]["domain"] == "b.example" and parsed[0]["title"].startswith("First")


def test_parse_results_honours_limit_and_survives_garbage_html():
    assert len(scout._parse_results(DDG_HTML, limit=1)) == 1
    assert scout._parse_results("<div><<<>>", limit=5) == []


def test_scout_provider_labels():
    assert scout._provider_label("ddg") == scout._provider_label("duckduckgo")
    assert scout._provider_label("") == "unspecified" and scout._provider_label("mystery") == "mystery"


# ---- Athena ---------------------------------------------------------------

def test_athena_queries_for_empty_and_orchestration_only_prompts_are_empty():
    assert ResearchAgent._build_queries("") == [] and ResearchAgent._build_queries("   ") == []
    assert ResearchAgent._build_queries("Make sure delegated workstreams keep going") == []


def test_athena_queries_strip_the_research_verb_and_stay_bounded():
    qs = ResearchAgent._build_queries("Research peer-reviewed studies on spaced repetition, then create a study plan, then write a report")
    assert qs and all(len(q) <= 200 for q in qs)
    assert "spaced repetition" in qs[0].lower() and "study plan" not in qs[0].lower()


def test_athena_primary_source_detection_is_domain_based_not_substring_trick():
    assert ResearchAgent._is_primary_source("tavily search api docs", "https://docs.tavily.com/api")
    assert not ResearchAgent._is_primary_source("tavily search api docs", "https://evil.example/?u=docs.tavily.com")


def test_athena_analyses_supplied_material_without_any_network():
    out = asyncio.run(ResearchAgent()(SimpleNamespace(
        prompt="Analyze this material and list the key points",
        context={"source_material": ["The SAT has two sections. Practice tests raise scores.", "Sleep improves memory consolidation."]},
    ), None))
    assert isinstance(out, dict) and out
