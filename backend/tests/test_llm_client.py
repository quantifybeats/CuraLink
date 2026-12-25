import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from backend.app.agents import llm_client
from backend.app.main import app
from backend.tests.helpers import as_staff

client = TestClient(app, headers=as_staff())


class FakeProvider:
    def __init__(self, name, model, result=None, error=None):
        self.name, self.model = name, model
        self._result, self._error = result, error
        self.calls = []

    def complete(self, system_instruction, prompt):
        self.calls.append((system_instruction, prompt))
        if self._error:
            raise self._error
        return self._result


@pytest.fixture
def providers(monkeypatch):
    def _set(*items):
        monkeypatch.setattr(llm_client, "_providers", list(items))
        monkeypatch.setattr(llm_client, "_status", {"mode": "unknown", "provider": None, "model": None})
        llm_client.reset_degraded()
        return items
    return _set


def test_first_provider_failure_falls_through_to_second(providers):
    first, second = providers(
        FakeProvider("groq", "m1", error=RuntimeError("boom")),
        FakeProvider("gemini", "m2", result="hello"),
    )
    assert llm_client.generate_llm_content("sys", "hi") == "hello"
    assert len(first.calls) == 1 and len(second.calls) == 1
    assert llm_client.was_degraded() is False


def test_all_providers_fail_raises_and_marks_offline_and_degraded(providers):
    providers(
        FakeProvider("groq", "m1", error=RuntimeError("boom")),
        FakeProvider("gemini", "m2", error=RuntimeError("bang")),
    )
    with pytest.raises(llm_client.LLMUnavailable):
        llm_client.generate_llm_content("sys", "hi")
    assert llm_client.get_status() == {"mode": "offline", "provider": None, "model": None}
    assert llm_client.was_degraded() is True


def test_no_keys_reports_offline(providers):
    providers()
    assert llm_client.get_status()["mode"] == "offline"
    assert llm_client.is_configured() is False
    with pytest.raises(llm_client.LLMUnavailable):
        llm_client.generate_llm_content("sys", "hi")


def test_configured_but_unused_reports_unknown(providers):
    providers(FakeProvider("groq", "m1", result="x"))
    assert llm_client.get_status()["mode"] == "unknown"


def test_success_reports_live_with_provider_and_model(providers):
    providers(FakeProvider("groq", "openai/gpt-oss-120b", result="ok"))
    llm_client.generate_llm_content("sys", "hi")
    assert llm_client.get_status() == {"mode": "live", "provider": "groq", "model": "openai/gpt-oss-120b"}


def test_model_name_comes_from_env():
    built = llm_client.build_providers({"GROQ_API_KEY": "test-key", "GROQ_MODEL": "my-custom-model"})
    assert [(p.name, p.model) for p in built] == [("groq", "my-custom-model")]


def test_provider_order_and_default_models():
    built = llm_client.build_providers({
        "OPENROUTER_API_KEY": "k3", "GEMINI_API_KEY": "k2", "GROQ_API_KEY": "k1",
    })
    assert [(p.name, p.model) for p in built] == [
        ("groq", "openai/gpt-oss-120b"),
        ("gemini", "gemini-2.5-flash"),
        ("openrouter", "google/gemini-2.5-flash"),
    ]


def test_empty_key_is_not_a_provider():
    assert llm_client.build_providers({"GROQ_API_KEY": "", "GEMINI_API_KEY": "  "}) == []


def test_status_endpoint_has_no_secret_or_error_fields(providers):
    providers(FakeProvider("groq", "m1", error=RuntimeError("secret-detail sk-123")))
    with pytest.raises(llm_client.LLMUnavailable):
        llm_client.generate_llm_content("sys", "hi")
    response = client.get("/api/v1/ai/status")
    assert response.status_code == 200
    assert set(response.json().keys()) == {"mode", "provider", "model"}
    assert "secret-detail" not in response.text


def test_anti_jailbreak_prompt_still_appended(providers):
    (provider,) = providers(FakeProvider("groq", "m1", result="ok"))
    llm_client.generate_llm_content("You are a scheduler.", "hi")
    system_sent, _ = provider.calls[0]
    assert system_sent.startswith("You are a scheduler.")
    assert "ANTI-JAILBREAK PROTOCOL" in system_sent


# --- real Provider: retry policy -------------------------------------------

class _Completions:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        message = type("M", (), {"content": outcome})()
        return type("R", (), {"choices": [type("C", (), {"message": message})()]})()


def _fake_openai(outcomes):
    completions = _Completions(outcomes)
    chat = type("Chat", (), {"completions": completions})()
    return type("Client", (), {"chat": chat})(), completions


_REQUEST = httpx.Request("POST", "https://example.invalid/v1/chat/completions")


def _status_error(cls, code):
    return cls("x", response=httpx.Response(code, request=_REQUEST), body=None)


def test_no_second_attempt_on_404():
    fake, completions = _fake_openai([_status_error(openai.NotFoundError, 404), " late "])
    provider = llm_client.Provider("groq", "retired-model", fake)
    with pytest.raises(openai.NotFoundError):
        provider.complete("sys", "hi")
    assert completions.calls == 1


def test_second_attempt_on_timeout_then_success():
    fake, completions = _fake_openai([openai.APITimeoutError(request=_REQUEST), " answer "])
    provider = llm_client.Provider("groq", "m", fake)
    assert provider.complete("sys", "hi") == "answer"
    assert completions.calls == 2


def test_at_most_two_attempts_on_repeated_429():
    err = _status_error(openai.RateLimitError, 429)
    fake, completions = _fake_openai([err, err, "never"])
    provider = llm_client.Provider("groq", "m", fake)
    with pytest.raises(openai.RateLimitError):
        provider.complete("sys", "hi")
    assert completions.calls == 2


def test_empty_model_reply_is_a_failure():
    fake, _ = _fake_openai([None])
    provider = llm_client.Provider("groq", "m", fake)
    with pytest.raises(Exception):
        provider.complete("sys", "hi")
