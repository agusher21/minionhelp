"""Tests for MinionHelp that need no model key."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from minionhelp import auth  # noqa: E402
from minionhelp.agent import Answer, Citation, ensure_config, make_tools  # noqa: E402
from minionhelp.approval import parse_approval_decision  # noqa: E402
from minionhelp.docs_store import DocsStore  # noqa: E402


# --- auth: proxy sanitiser -------------------------------------------------

def test_sanitize_proxy_drops_bracketed_ipv6(monkeypatch):
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1,[::1],*[::1],198.19.0.1,fd8b:4f84:7d32:99::1")
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    applied = auth.sanitize_proxy_env()
    assert applied["no_proxy"] == "localhost,127.0.0.1,198.19.0.1,fd8b:4f84:7d32:99::1"
    assert applied["NO_PROXY"] == "localhost"
    # bare IPv6 addresses survive; bracketed/wildcarded ones do not
    assert "::1" in applied["no_proxy"]
    assert "[::1]" not in applied["no_proxy"]
    assert "*[::1]" not in applied["no_proxy"]


def test_sanitize_proxy_empty_is_noop(monkeypatch):
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    assert auth.sanitize_proxy_env() == {}


def test_get_surrogate_parses_access_token(monkeypatch):
    payload = json.dumps({"credentials": [
        {"name": "other", "surrogate": "hsurr:xxx"},
        {"name": "access_token", "surrogate": "hsurr:abc123"},
    ]}).encode()
    response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(payload) + payload

    class FakeSocket:
        def __init__(self, *a, **k):
            self._buf = response
        def settimeout(self, t): pass
        def connect(self, path): self._path = path
        def sendall(self, data): pass
        def recv(self, n):
            chunk, self._buf = self._buf[:n], self._buf[n:]
            return chunk
        def close(self): pass

    monkeypatch.setattr("socket.socket", FakeSocket)
    assert auth.get_surrogate("custom.groq") == "hsurr:abc123"


def test_get_surrogate_rejects_missing_token(monkeypatch):
    payload = json.dumps({"credentials": []}).encode()
    response = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(payload) + payload

    class FakeSocket:
        def __init__(self, *a, **k):
            self._buf = response
        def settimeout(self, t): pass
        def connect(self, path): pass
        def sendall(self, data): pass
        def recv(self, n):
            chunk, self._buf = self._buf[:n], self._buf[n:]
            return chunk
        def close(self): pass

    monkeypatch.setattr("socket.socket", FakeSocket)
    with pytest.raises(RuntimeError, match="no usable surrogate"):
        auth.get_surrogate("custom.groq")


# --- approval decisions ----------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("yes", True), ("YES", True), (" y ", True), ("proceed", True),
    ("go", True), ("confirm", True), ("sure", True),
    ("no", False), ("n", False), ("", False), ("maybe", False),
    (None, False), ("stop", False),
])
def test_parse_approval_decision(text, expected):
    assert parse_approval_decision(text) is expected


# --- docs store ------------------------------------------------------------

@pytest.fixture(scope="module")
def store():
    return DocsStore()


def test_search_finds_cortensor_provider_page(store):
    hits = store.search("configure Cortensor provider API key")
    assert hits, "expected at least one hit"
    assert any("cortensor" in h["url"] for h in hits)
    assert all(h["score"] > 0 for h in hits)
    assert all(h["snippet"] for h in hits)


def test_search_finds_quickstart(store):
    hits = store.search("quickstart tool using agent")
    assert hits
    assert any("quickstart" in h["id"] for h in hits)


def test_search_empty_query(store):
    assert store.search("") == []
    assert store.search("the and of") == []


def test_search_results_ranked(store):
    hits = store.search("openminion agent session memory")
    scores = [h["score"] for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_versions_mentioned_includes_installed(store):
    versions = store.versions_mentioned()
    assert "0.1.25" in versions


def test_snapshot_has_manifest_pages(store):
    pages = store._load()
    assert len(pages) >= 40
    assert all(p["url"].startswith("http") for p in pages)


# --- Answer model ----------------------------------------------------------

def test_answer_model_valid():
    ans = Answer(
        answer="Use openminion config init.",
        citations=[Citation(url="https://example.com/docs", quote="run config init")],
        confidence=0.9,
        open_questions=["Is Portal required?"],
    )
    assert ans.confidence == 0.9
    assert ans.citations[0].verified is False


def test_answer_model_rejects_bad_confidence():
    with pytest.raises(Exception):
        Answer(answer="x", confidence=1.5)


def test_answer_model_defaults():
    ans = Answer(answer="x")
    assert ans.citations == []
    assert ans.open_questions == []
    assert ans.confidence == 0.0


# --- tools (no model) ------------------------------------------------------

@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    store = DocsStore()
    return make_tools(store, Path("/tmp/minionhelp-test-config.json"))


def test_search_docs_tool_returns_json(tools):
    import json as _json
    out = _json.loads(tools["search_docs"]("configure Groq provider"))
    assert out["hits"], "expected hits for a Groq config question"
    assert out["hits"][0]["url"].startswith("http")


def test_check_version_tool_reports_installed(tools):
    import json as _json
    out = _json.loads(tools["check_version"]())
    assert out["installed"] == "0.1.25"
    assert "0.1.25" in out["versions_mentioned_in_docs"]


def test_check_config_never_prints_key_values(tools, monkeypatch):
    import json as _json
    monkeypatch.setenv("GROQ_API_KEY", "sk-SECRET-VALUE-12345")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-SECRET-67890")
    out = _json.loads(tools["check_config"]())
    text = _json.dumps(out)
    assert "sk-SECRET-VALUE-12345" not in text
    assert "sk-or-SECRET-67890" not in text
    assert out["keys"]["GROQ_API_KEY"] == "set"
    assert out["keys"]["OPENROUTER_API_KEY"] == "set"
    assert out["keys"]["CORTENSOR_API_KEY"] == "unset"


def test_draft_issue_tool_is_draft_only(tools):
    out = tools["draft_issue"]("Probe title", "Probe body")
    assert "DRAFT" in out and "NOT FILED" in out
    assert "Probe title" in out and "Probe body" in out


# --- config ensure ---------------------------------------------------------

def test_ensure_config_creates_project_config(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENMINION_HOME", raising=False)
    config_path = ensure_config("groq", project_root=tmp_path)
    assert config_path.exists()
    data = json.loads(config_path.read_text())
    assert data["agents"]["openminion"]["provider"] == "groq"
    # The config names the env var (api_key_env) but holds no key value.
    assert data["providers"]["groq"]["api_key"] == ""
    assert data["providers"]["groq"]["api_key_env"] == "GROQ_API_KEY"


def test_ensure_config_patches_provider_and_model(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENMINION_HOME", raising=False)
    config_path = ensure_config("groq", "openai/gpt-oss-120b", project_root=tmp_path)
    data = json.loads(config_path.read_text())
    assert data["agents"]["openminion"]["provider"] == "groq"
    assert data["providers"]["groq"]["model"] == "openai/gpt-oss-120b"
    # The brain's own turn clock (default 300s) must follow the timeout
    # the operator asked for, or it kills the turn first.
    assert data["runtime"]["brain_turn_timeout_seconds"] == 300
    config_path = ensure_config("groq", "openai/gpt-oss-120b", 600,
                                project_root=tmp_path)
    data = json.loads(config_path.read_text())
    assert data["runtime"]["brain_turn_timeout_seconds"] == 600
    # Switching provider patches the same config (SDK reads the provider
    # from the default agent entry, not from Agent(model=...)).
    config_path = ensure_config(
        "openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free",
        project_root=tmp_path,
    )
    data = json.loads(config_path.read_text())
    assert data["agents"]["openminion"]["provider"] == "openrouter"
    assert data["providers"]["openrouter"]["model"] == (
        "nvidia/nemotron-3-ultra-550b-a55b:free"
    )


def test_ensure_config_sandbase_patches_custom_endpoint(tmp_path, monkeypatch):
    # Switching to sandbase must point the config at the custom
    # OpenAI-compatible endpoint (adapter "openai", SandBase base URL),
    # not at a provider id the SDK does not know.
    monkeypatch.delenv("OPENMINION_HOME", raising=False)
    config_path = ensure_config("groq", project_root=tmp_path)
    config_path = ensure_config(
        "sandbase", "deepseek/deepseek-v4.1-flash:free",
        project_root=tmp_path,
    )
    data = json.loads(config_path.read_text())
    assert data["agents"]["openminion"]["provider"] == "openai"
    prov = data["providers"]["openai"]
    assert prov["base_url"] == "https://api.sandbase.ai/v1"
    assert prov["api_key_env"] == "OPENAI_COMPATIBLE_API_KEY"
    assert prov["model"] == "deepseek/deepseek-v4.1-flash:free"
    assert prov["api_key"] == "", "config must hold no key value"
    conn = data["agents"]["openminion"]["model_connections"][
        "custom-openai-compatible"]
    assert conn["default"] is True
    assert conn["provider"] == "openai"
    assert conn["models"] == ["deepseek/deepseek-v4.1-flash:free"]
    assert conn["provider_config_overrides"]["base_url"] == (
        "https://api.sandbase.ai/v1")
    # Switching back to groq restores the native provider.
    config_path = ensure_config("groq", project_root=tmp_path)
    data = json.loads(config_path.read_text())
    assert data["agents"]["openminion"]["provider"] == "groq"


# --- markdown fallback -----------------------------------------------------

def test_is_canned_clarify():
    from minionhelp.agent import CANNED_CLARIFY, is_canned_clarify
    assert is_canned_clarify(CANNED_CLARIFY)
    assert is_canned_clarify("openminion: " + CANNED_CLARIFY)
    assert not is_canned_clarify("Use `openminion config init` to fix it.")
    assert not is_canned_clarify("")


def test_answer_from_markdown_builds_citations_from_call_log():
    from minionhelp.agent import answer_from_markdown
    log = [
        {"tool": "fetch_doc", "url": "https://example.com/a",
         "text": "Cortensor provider setup uses CORTENSOR_API_KEY."},
        {"tool": "search_docs", "query": "cortensor",
         "hits": [{"url": "https://example.com/b", "snippet": "Providers page"}]},
        {"tool": "fetch_doc", "url": "https://example.com/a",
         "text": "duplicate url, must dedupe"},
    ]
    ans = answer_from_markdown(
        "openminion: # Setup\nUse the Cortensor provider.", log)
    assert ans is not None
    assert ans.answer.startswith("# Setup")
    assert "openminion:" not in ans.answer
    assert len(ans.citations) == 2
    assert ans.citations[0].url == "https://example.com/a"
    assert ans.confidence == 0.5
    assert any("fell back" in q for q in ans.open_questions)


def test_answer_from_markdown_returns_none_for_canned():
    from minionhelp.agent import CANNED_CLARIFY, answer_from_markdown
    assert answer_from_markdown(CANNED_CLARIFY, []) is None
    assert answer_from_markdown("openminion: " + CANNED_CLARIFY, []) is None
    assert answer_from_markdown("", []) is None
    # A brain stop notice is not an answer either.
    assert answer_from_markdown(
        "Stopped: turn time limit reached (300s/300s). Continue in a new "
        "turn to resume, or narrow the scope.", []) is None


def test_answer_from_markdown_prefers_fetch_quotes_and_caps_at_three():
    from minionhelp.agent import answer_from_markdown
    log = [
        {"tool": "search_docs", "query": "x",
         "hits": [{"url": f"https://example.com/s{i}",
                   "snippet": f"search snippet {i}"} for i in range(5)]},
        {"tool": "fetch_doc", "url": "https://example.com/f",
         "text": "Source: https://example.com/f\nReal fetched content here."},
    ]
    ans = answer_from_markdown("Some markdown answer.", log)
    assert ans is not None
    assert len(ans.citations) == 3
    # fetch_doc quote first, with the Source: header line stripped.
    assert ans.citations[0].url == "https://example.com/f"
    assert ans.citations[0].quote.startswith("Real fetched content")
    assert "Source:" not in ans.citations[0].quote


def test_call_log_records_search_and_fetch(tools):
    from minionhelp.agent import CALL_LOG, clear_call_log
    clear_call_log()
    tools["search_docs"]("configure Groq provider")
    assert CALL_LOG and CALL_LOG[-1]["tool"] == "search_docs"
    assert CALL_LOG[-1]["hits"], "search log must carry the hits"


# --- approval prompt -------------------------------------------------------

def _load_cli():
    """Load the minionhelp.py CLI script by path (the minionhelp/ package
    shadows it under a plain import)."""
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "minionhelp.py"
    spec = importlib.util.spec_from_file_location("minionhelp_cli", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_approval_auto_approves_handoff_delegates(monkeypatch):
    cli = _load_cli()
    # The brain names the delegate tool after the Handoff ("citation_checker"),
    # not "transfer_to_...". Both shapes auto-approve without touching stdin.
    calls = []
    monkeypatch.setattr("builtins.input", lambda _: calls.append(1) or "no")
    assert cli._approval_prompt("citation_checker", {}, "id-1") is True
    assert cli._approval_prompt("transfer_to_citation_checker", {}, "id-2") is True
    assert calls == [], "delegate approval must not prompt the operator"


def test_approval_prompts_and_denies_on_no(monkeypatch):
    cli = _load_cli()
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert cli._approval_prompt("draft_issue", {"title": "x"}, "id-3") is False


def test_ask_attempt_users_gives_two_retries():
    cli = _load_cli()
    assert cli.ask_attempt_users("demo-q1") == (
        "demo-q1", "demo-q1-r1", "demo-q1-r2")
