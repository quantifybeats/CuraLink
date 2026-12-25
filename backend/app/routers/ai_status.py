from fastapi import APIRouter

from backend.app.agents import llm_client

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/status")
def ai_status():
    """Whether the AI providers are answering. Safe to show to anyone: no keys, no error text."""
    return llm_client.get_status()
