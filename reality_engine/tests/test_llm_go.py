"""T-234/T-253: OpenCode Go key choice, one retry on 401/403, and request headers (no network, no real keys)."""
import pytest

from reality_engine import llm_go


@pytest.fixture(autouse=True)
def _fresh_memory():
    llm_go.reset_memory()
    yield
    llm_go.reset_memory()


class _Resp:
    def __init__(self, status):
        self.status_code = status


def _fake_post(statuses_by_key, calls):
    def post(url, headers, json, timeout):
        key = headers["Authorization"].split(" ", 1)[1]
        calls.append(key)
        return _Resp(statuses_by_key[key])
    return post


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


def test_resolve_key_maps_go_names_to_the_key_in_use_and_leaves_others():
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


ENV = {"OPENCODE_GO_API_KEY_2": "k2", "OPENCODE_GO_API_KEY": "k1"}


def test_go_post_retries_once_with_the_other_key_and_remembers_it():
    calls = []
    r = llm_go.go_post("https://opencode.ai/zen/go/v1/chat/completions", json={}, env=ENV,
                       post=_fake_post({"k2": 401, "k1": 200}, calls))
    assert r.status_code == 200 and calls == ["k2", "k1"]
    assert llm_go.go_key_env(ENV) == "OPENCODE_GO_API_KEY" and llm_go.go_key(ENV) == "k1"
    calls.clear()                                       # the next call goes straight to the key that answered
    llm_go.go_post("https://opencode.ai/zen/go/v1/x", json={}, env=ENV, post=_fake_post({"k2": 401, "k1": 200}, calls))
    assert calls == ["k1"]


def test_go_post_403_on_both_keys_tries_each_once_only():
    calls = []
    r = llm_go.go_post("u", json={}, env=ENV, post=_fake_post({"k2": 403, "k1": 403}, calls))
    assert r.status_code == 403 and calls == ["k2", "k1"]


def test_go_post_does_not_retry_other_errors_or_a_lone_key():
    calls = []
    assert llm_go.go_post("u", json={}, env=ENV, post=_fake_post({"k2": 429, "k1": 200}, calls)).status_code == 429
    assert calls == ["k2"]
    calls.clear()
    lone = {"OPENCODE_GO_API_KEY": "k1"}
    assert llm_go.go_post("u", json={}, env=lone, post=_fake_post({"k1": 401}, calls)).status_code == 401
    assert calls == ["k1"]
    calls.clear()
    same = {"OPENCODE_GO_API_KEY_2": "k1", "OPENCODE_GO_API_KEY": "k1"}   # one key under two names: no pointless retry
    llm_go.go_post("u", json={}, env=same, post=_fake_post({"k1": 401}, calls))
    assert calls == ["k1"]


def test_memory_expires_and_holds_names_only(monkeypatch):
    llm_go.note_status("OPENCODE_GO_API_KEY", 200)
    assert llm_go.go_key_env(ENV) == "OPENCODE_GO_API_KEY"
    assert "k1" not in repr(llm_go._MEMORY) and "k2" not in repr(llm_go._MEMORY)   # never a key value
    real = llm_go.time.time
    monkeypatch.setattr(llm_go.time, "time", lambda: real() + llm_go.KEY_MEMORY_SECONDS + 1)
    assert llm_go.go_key_env(ENV) == "OPENCODE_GO_API_KEY_2"                         # back to the plain order


def test_refused_key_is_used_last_while_remembered():
    llm_go.note_status("OPENCODE_GO_API_KEY_2", 401)
    assert llm_go.go_key(ENV) == "k1"
    assert llm_go.resolve_key("OPENCODE_GO_API_KEY_2", ENV) == "k1"
    assert llm_go.go_key({"OPENCODE_GO_API_KEY_2": "k2"}) == "k2"     # the only key set is still used
    llm_go.note_status("KILO_API_KEY", 401)                            # other names are ignored
    assert set(llm_go._MEMORY["refused"]) == {"OPENCODE_GO_API_KEY_2"}


def test_a_caller_holding_a_key_value_moves_to_the_key_that_answers():
    llm_go.reset_memory()
    env = {"OPENCODE_GO_API_KEY": "k1", "OPENCODE_GO_API_KEY_2": "k2"}
    assert llm_go.current_key("k2", env) == "k2"
    llm_go.note_key("k2", 401, env)
    assert llm_go.current_key("k2", env) == "k1"
    assert llm_go.current_key("not-a-go-key", env) == "not-a-go-key"
    llm_go.reset_memory()
