"""Shared test setup. Runs before any test module imports the app."""
import os
import tempfile
from urllib.parse import urlsplit

# Tests must never reach a real LLM provider. load_dotenv() does not override
# variables that are already set, so empty values here win over backend/.env.
for _key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
    os.environ[_key] = ""

# Tests only ever use a throwaway database: a temporary SQLite file, or a local
# Postgres named in TEST_DATABASE_URL. A DATABASE_URL in the shell is ignored, so
# a test run can never write to the real database.
_test_url = os.environ.get("TEST_DATABASE_URL", "").strip()
if _test_url and urlsplit(_test_url).hostname not in ("localhost", "127.0.0.1", "::1"):
    raise RuntimeError("TEST_DATABASE_URL must point to a database on this machine.")
os.environ["DATABASE_URL"] = _test_url or f"sqlite:///{tempfile.mktemp(suffix='.db')}"
os.environ.pop("VERCEL", None)
os.environ["AI_REQUESTS_PER_MINUTE"] = "0"  # the limit has its own test
os.environ.pop("DB_SCHEMA", None)

if _test_url:
    # Start every run from an empty schema.
    from sqlalchemy import create_engine, text
    _engine = create_engine(_test_url)
    with _engine.begin() as _conn:
        _conn.execute(text("DROP SCHEMA public CASCADE"))
        _conn.execute(text("CREATE SCHEMA public"))
        _conn.execute(text("DROP SCHEMA IF EXISTS curalink CASCADE"))
    _engine.dispose()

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
