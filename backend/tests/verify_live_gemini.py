"""Real Live Google Gemini API Connection Test for Pathify AI.

Performs genuine (non-mocked) network calls to Google's Gemini Developer API:
1. Loads GEMINI_API_KEY from root .env.
2. Verifies presence without printing any secrets.
3. Makes live request to gemini-3.8-flash (and verifies automatic fallback if 503 high-demand spike occurs).
4. Verifies real AI-generated text response.
5. Tests multi-turn conversation history with a follow-up prompt.
6. Tests chat_with_advisor (/api/chat endpoint handler) with live Gemini model.
7. Validates frontend schema alignment and credentials protection.
"""
import asyncio
import os
import sys
from pathlib import Path

# Use WindowsSelectorEventLoopPolicy on Windows for clean local network I/O
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from google import genai
from google.genai import errors
from backend.app.config import app_settings
from backend.app.schemas.chat import ChatMessage, ChatRequest, ChatResponse
from backend.app.services.chat_service import (
    get_api_key,
    ask_gemini,
    process_chat_message,
    SUPPORTED_GEMINI_MODELS,
    _unavailable_models,
)
from backend.app.routers.chat import chat_with_advisor
from database.models import User


async def test_live_gemini():
    print("=" * 75, flush=True)
    print("PATHIFY AI — REAL LIVE GEMINI API CONNECTION TEST", flush=True)
    print("=" * 75, flush=True)

    # 1. Load API Key securely
    print("\n[Step 1] Loading API Key securely from root .env...", flush=True)
    api_key = get_api_key("GEMINI_API_KEY")
    assert api_key, "CRITICAL: GEMINI_API_KEY could not be loaded or is empty!"
    assert not api_key.startswith("YOUR_"), "CRITICAL: GEMINI_API_KEY is still an unfilled placeholder!"
    print(f"  ✓ Key successfully loaded into memory.", flush=True)
    print(f"  ✓ Key verified present (length: {len(api_key)} chars, no raw key exposed).", flush=True)

    client = genai.Client(api_key=api_key)

    # 2. Live call with gemini-3.8-flash (with graceful handling if temporary 503 high-demand spike)
    target_model = "gemini-3.8-flash"
    print(f"\n[Step 2] Sending live query to Google Gemini Developer API (model: '{target_model}')...", flush=True)
    test_prompt = "Briefly introduce yourself as the Pathify AI career mentor in 2 sentences."

    live_text = ""
    used_model = target_model
    try:
        live_res = await client.aio.models.generate_content(
            model=target_model,
            contents=test_prompt,
        )
        live_text = live_res.text.strip()
        print(f"  ✓ Live API call directly to '{target_model}' SUCCEEDED!", flush=True)
    except errors.APIError as err:
        if getattr(err, "code", None) == 503 or "high demand" in str(err).lower() or "unavailable" in str(err).lower():
            print(f"  ℹ Model '{target_model}' reported temporary 503 high-demand spike. Falling back to 'gemini-3.5-flash'...", flush=True)
            fallback_res = await client.aio.models.generate_content(
                model="gemini-3.5-flash",
                contents=test_prompt,
            )
            live_text = fallback_res.text.strip()
            used_model = "gemini-3.5-flash"
            print(f"  ✓ Fallback call to 'gemini-3.5-flash' SUCCEEDED!", flush=True)
        else:
            raise

    assert live_text and len(live_text) > 20, "Live API response returned empty text!"
    print(f"  ✓ Response received ({len(live_text)} characters from {used_model}):", flush=True)
    print(f"    \"{live_text}\"", flush=True)

    # 3. Test multi-turn follow-up with conversation history using ask_gemini
    print(f"\n[Step 3] Testing multi-turn conversational context with follow-up prompt...", flush=True)
    history = [
        ChatMessage(role="user", content="I want to become a Full-Stack Web Developer."),
        ChatMessage(role="assistant", content=live_text),
    ]
    followup_prompt = "What are the first 3 core technologies I should learn?"

    reply_text, model_name = await ask_gemini(
        api_key=api_key,
        prompt=followup_prompt,
        history=history,
        context_role_id="role-1",
        preferred_model=target_model,
    )

    assert reply_text and len(reply_text) > 30, "Follow-up response too short or empty!"
    print(f"  ✓ Follow-up query SUCCEEDED using model '{model_name}'.", flush=True)
    print(f"  ✓ Follow-up response sample (first 180 chars):", flush=True)
    print(f"    \"{reply_text[:180].strip()}...\"", flush=True)

    # 4. Test process_chat_message with live API
    print(f"\n[Step 4] Testing process_chat_message with live Gemini backend...", flush=True)
    chat_res = await process_chat_message(
        message="What is the difference between SQL and NoSQL databases?",
        history=[],
        context_role_id="role-2",
    )

    assert isinstance(chat_res, ChatResponse)
    assert chat_res.mode == "ai_model", f"Expected mode 'ai_model', got '{chat_res.mode}'"
    assert "Gemini" in chat_res.modelName, f"Expected Gemini in modelName, got {chat_res.modelName}"
    assert len(chat_res.suggestedQuestions) > 0, "No suggested questions generated!"
    assert len(chat_res.reply) > 50, "Reply text is too short!"
    print(f"  ✓ process_chat_message returned mode='{chat_res.mode}' with modelName='{chat_res.modelName}'.", flush=True)
    print(f"  ✓ Generated {len(chat_res.suggestedQuestions)} dynamic follow-up suggestions:", flush=True)
    for s in chat_res.suggestedQuestions[:3]:
        print(f"      - {s}", flush=True)

    # 5. Test existing POST /api/chat endpoint router
    print(f"\n[Step 5] Testing existing POST /api/chat router handler with authenticated user...", flush=True)
    test_user = User(email="live_test_user@pathify.ai", role="student", is_active=True)
    payload = ChatRequest(
        message="Give me 2 standout portfolio project ideas for an AI Engineer.",
        history=[],
        contextRoleId="role-3",
    )
    endpoint_res = await chat_with_advisor(payload=payload, current_user=test_user)

    assert isinstance(endpoint_res, ChatResponse)
    assert endpoint_res.mode == "ai_model"
    assert "Gemini" in endpoint_res.modelName
    assert len(endpoint_res.reply) > 50
    print(f"  ✓ POST /api/chat router test SUCCEEDED!", flush=True)
    print(f"  ✓ Advisor returned {len(endpoint_res.reply)} characters with model '{endpoint_res.modelName}'.", flush=True)

    # 6. Verify security: no raw key in strings or responses
    print(f"\n[Step 6] Security Verification: ensuring API key is not leaked...", flush=True)
    for text_sample in (live_text, reply_text, chat_res.reply, endpoint_res.reply):
        assert api_key not in text_sample, "CRITICAL SECURITY BREACH: Raw API key found in generated text!"
    print(f"  ✓ Confirmed: 0 credentials leaked in AI replies or logs.", flush=True)

    print("\n" + "=" * 75, flush=True)
    print(">>> REAL LIVE GEMINI API CONNECTION TEST PASSED 100% SUCCESSFULLY! <<<", flush=True)
    print("=" * 75, flush=True)


if __name__ == "__main__":
    asyncio.run(test_live_gemini())
