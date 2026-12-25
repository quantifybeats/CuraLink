"""Shared test setup. Runs before any test module imports the app."""
import os
import tempfile

# Tests must never reach a real LLM provider. load_dotenv() does not override
# variables that are already set, so empty values here win over backend/.env.
for _key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
    os.environ[_key] = ""

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mktemp(suffix='.db')}")

import pytest


class _FakeLLM:
    """Stands in for the provider chain. See the `llm` fixture."""

    def __init__(self, monkeypatch):
        from backend.app.agents import llm_client
        self._llm_client = llm_client
        self._monkeypatch = monkeypatch
        self.calls = []  # (system_instruction, prompt) for every call that reached a provider
        monkeypatch.setattr(llm_client, "_status", {"mode": "unknown", "provider": None, "model": None})
        llm_client.reset_degraded()

    def _install(self, complete):
        fake = self

        class _Provider:
            name, model = "fake", "fake-model"

            def complete(self, system_instruction, prompt):
                fake.calls.append((system_instruction, prompt))
                return complete(system_instruction, prompt)

        self._monkeypatch.setattr(self._llm_client, "_providers", [_Provider()])

    def answers(self, reply):
        """reply: a string, or a function (system_instruction, prompt) -> string."""
        self._install(reply if callable(reply) else (lambda _system, _prompt: reply))

    def fails(self):
        def _boom(_system, _prompt):
            raise RuntimeError("provider down")
        self._install(_boom)

    def off(self):
        self._monkeypatch.setattr(self._llm_client, "_providers", [])


@pytest.fixture
def llm(monkeypatch):
    """Control the LLM in a test: llm.answers(...), llm.fails(), llm.off(); inspect llm.calls."""
    return _FakeLLM(monkeypatch)
