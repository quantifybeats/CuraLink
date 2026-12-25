"""Shared test setup. Runs before any test module imports the app."""
import os
import tempfile

# Tests must never reach a real LLM provider. load_dotenv() does not override
# variables that are already set, so empty values here win over backend/.env.
for _key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
    os.environ[_key] = ""

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mktemp(suffix='.db')}")
