"""T-234: OpenCode Go key order and request headers (no network, no real keys)."""
from reality_engine import llm_go


def test_go_key_prefers_key_2_then_falls_back_to_key_1(monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY_2", "k2")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "k1")
    assert llm_go.go_key() == "k2"
    assert llm_go.go_key_env() == "OPENCODE_GO_API_KEY_2"
    monkeypatch.delenv("OPENCODE_GO_API_KEY_2")
    assert llm_go.go_key() == "k1"
    assert llm_go.go_key_env() == "OPENCODE_GO_API_KEY"
    monkeypatch.delenv("OPENCODE_GO_API_KEY")
    assert llm_go.go_key() == ""
    assert llm_go.go_key_env() == "OPENCODE_GO_API_KEY_2"


def test_go_key_reads_a_given_mapping():
    assert llm_go.go_key({"OPENCODE_GO_API_KEY": "k1", "OPENCODE_GO_API_KEY_2": "k2"}) == "k2"
    assert llm_go.go_key({"OPENCODE_GO_API_KEY": "k1", "OPENCODE_GO_API_KEY_2": ""}) == "k1"


def test_resolve_key_maps_go_names_to_key_2_and_leaves_others():
    env = {"OPENCODE_GO_API_KEY": "k1", "OPENCODE_GO_API_KEY_2": "k2", "KILO_API_KEY": "kilo"}
    assert llm_go.resolve_key("OPENCODE_GO_API_KEY", env) == "k2"
    assert llm_go.resolve_key("OPENCODE_GO_API_KEY_2", env) == "k2"
    assert llm_go.resolve_key(None, env) == "k2"
    assert llm_go.resolve_key("KILO_API_KEY", env) == "kilo"


def test_go_headers_fields(monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY_2", "k2")
    h = llm_go.go_headers()
    assert h["Authorization"] == "Bearer k2"
    assert h["Content-Type"] == "application/json"
    assert h["User-Agent"] == "reality-engine/1.0"
    assert h["x-opencode-session"].startswith("re-")
    assert llm_go.go_headers()["x-opencode-session"] == h["x-opencode-session"]   # stable per process


def test_go_headers_take_session_and_key():
    h = llm_go.go_headers("sess-1", "kx")
    assert h["Authorization"] == "Bearer kx"
    assert h["x-opencode-session"] == "sess-1"


def test_is_go_url():
    assert llm_go.is_go_url("https://opencode.ai/zen/go/v1/chat/completions")
    assert llm_go.is_go_url("https://opencode.ai/inference/go/openai/v1")
    assert not llm_go.is_go_url("https://opencode.ai/zen/v1/chat/completions")
    assert not llm_go.is_go_url("https://api.kilo.ai/api/gateway")
    assert not llm_go.is_go_url(None)
