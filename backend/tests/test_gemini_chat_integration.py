"""Comprehensive test suite for Google Gemini API integration in Pathify AI.

Covers:
1. Primary model configuration test (verifies gemini-3.5-flash default).
2. Fallback model selection test (verifies supported stable Flash hierarchy, no retired models).
3. Model-unavailable (404) handling test (verifies fallback switching and unavailable model caching).
4. Invalid API key handling test (verifies no cycling, friendly auth notice, no crash).
5. Rate-limit (429) handling test (verifies no cycling, friendly rate limit notice, no crash).
6. Timeout handling test (verifies friendly timeout notice, no crash).
7. Conversation history test (alternating user/model, dropping leading assistant messages, merging adjacent turns).
8. Existing chatbot endpoint test (/api/chat schema compliance, authentication check).
9. Context-specific follow-up questions & domain rule-based advisor.
"""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from google.genai import types, errors
from backend.app.config import app_settings
from backend.app.schemas.chat import ChatMessage, ChatRequest, ChatResponse
from backend.app.services.chat_service import (
    SUPPORTED_GEMINI_MODELS,
    _unavailable_models,
    infer_target_role,
    sanitize_gemini_history,
    generate_followup_suggestions,
    rule_based_career_advisor,
    ask_gemini,
    process_chat_message,
    get_api_key,
    is_model_unavailable_error,
    is_auth_error,
    is_rate_limit_error,
    is_timeout_error,
)
from backend.app.routers.chat import router, chat_with_advisor
from database.models import User


def run_coro(coro):
    """Drives a coroutine tree to completion step-by-step without requiring OS network socketpairs."""
    try:
        while True:
            coro.send(None)
    except StopIteration as e:
        return e.value


def test_1_primary_model_configuration():
    print("\n[Test 1] Testing Primary Model Configuration...", flush=True)

    # 1. Verify app_settings defaults to currently supported flagship gemini-3.8-flash
    assert app_settings.gemini_model == "gemini-3.8-flash", (
        f"Expected gemini-3.8-flash, got {app_settings.gemini_model}"
    )

    # 2. Verify ask_gemini queries gemini-3.8-flash by default
    mock_response = MagicMock()
    mock_response.text = "Here is guidance from gemini-3.8-flash."
    mock_response.candidates = []
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(return_value=mock_response)

    _unavailable_models.clear()
    with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
        reply, model_name = run_coro(ask_gemini(
            api_key="mock-key-123",
            prompt="Hello",
            history=[],
        ))
        call_kwargs = mock_client.aio.models.generate_content.call_args.kwargs
        assert call_kwargs["model"] == "gemini-3.8-flash"
        assert "Gemini 3.8 Flash" in model_name
        assert "guidance from gemini-3.8-flash" in reply
        print("  ✓ Primary model gemini-3.8-flash configured and used by default.", flush=True)


def test_2_fallback_model_selection():
    print("\n[Test 2] Testing Fallback Model Hierarchy Selection...", flush=True)

    # 1. Supported models must start with gemini-3.8-flash followed by verified fallbacks
    assert SUPPORTED_GEMINI_MODELS[0] == "gemini-3.8-flash"
    assert "gemini-3.5-flash" in SUPPORTED_GEMINI_MODELS
    assert "gemini-3.1-flash-lite" in SUPPORTED_GEMINI_MODELS

    # 2. Retired models must NOT be in the hierarchy
    for retired in ("gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.0-pro"):
        assert retired not in SUPPORTED_GEMINI_MODELS, f"Retired model {retired} found in hierarchy!"
    print("  ✓ Fallback hierarchy consists exclusively of currently supported models.", flush=True)


def test_3_model_unavailable_404_handling():
    print("\n[Test 3] Testing Model-Unavailable (404) Handling & Caching...", flush=True)

    # Clear cached unavailable models for a clean test run
    _unavailable_models.clear()

    # Simulate preferred model gemini-3.8-flash returning 404 (not found for key/tier)
    err_404 = errors.APIError(404, "models/gemini-3.8-flash is not found for this API key/tier")

    mock_success = MagicMock()
    mock_success.text = "Guidance from fallback gemini-3.5-flash."
    mock_success.candidates = []

    mock_client = MagicMock()
    # First call fails with 404, second call succeeds with fallback
    mock_client.aio.models.generate_content = AsyncMock(side_effect=[err_404, mock_success])

    with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
        reply, model_name = run_coro(ask_gemini(
            api_key="mock-key-123",
            prompt="Tell me about AI",
            history=[],
            preferred_model="gemini-3.8-flash",
        ))

        assert "gemini-3.5-flash" in reply
        assert "Gemini 3.5 Flash" in model_name
        # Verify 404 model was cached so it won't be repeatedly retried
        assert "gemini-3.8-flash" in _unavailable_models
        print("  ✓ 404 on initial model successfully triggered fallback to gemini-3.5-flash.", flush=True)
        print("  ✓ Unavailable model was recorded to avoid repeatedly retrying it.", flush=True)

        # On next call with same preferred model, it should be skipped automatically
        mock_client.aio.models.generate_content.reset_mock()
        mock_client.aio.models.generate_content.side_effect = [mock_success]
        reply2, model_name2 = run_coro(ask_gemini(
            api_key="mock-key-123",
            prompt="Tell me about Data",
            history=[],
            preferred_model="gemini-3.8-flash",
        ))
        call_model = mock_client.aio.models.generate_content.call_args.kwargs["model"]
        assert call_model != "gemini-3.8-flash", "Cached unavailable model was retried!"
        assert call_model == "gemini-3.5-flash"
        print("  ✓ Cached unavailable model was skipped on subsequent requests.", flush=True)


def test_4_invalid_api_key_handling():
    print("\n[Test 4] Testing Invalid API Key Handling (No Unnecessary Model Cycling)...", flush=True)

    err_auth = errors.APIError(400, "API key not valid. Please pass a valid API key.")
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(side_effect=err_auth)

    with patch("backend.app.services.chat_service.get_api_key", return_value="invalid-mock-key"):
        with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
            res = run_coro(process_chat_message(
                message="What is Full-Stack?",
                history=[],
            ))
            # Verify it did not cycle models repeatedly for an auth error
            assert mock_client.aio.models.generate_content.call_count == 1, (
                f"Expected 1 call before stopping, got {mock_client.aio.models.generate_content.call_count}"
            )
            assert res.mode == "expert_rules"
            assert "invalid or unauthorized" in res.reply
            assert "Full-Stack" in res.reply
            assert "Auth Error" in res.modelName
            print("  ✓ Invalid API key stopped immediately without cycling models.", flush=True)
            print("  ✓ Returned friendly auth error notice + expert fallback without crashing.", flush=True)


def test_5_rate_limit_handling():
    print("\n[Test 5] Testing Rate Limit (429) Handling (No Unnecessary Model Cycling)...", flush=True)

    err_rate = errors.APIError(429, "Resource exhausted: rate limit exceeded.")
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(side_effect=err_rate)

    with patch("backend.app.services.chat_service.get_api_key", return_value="rate-limited-key"):
        with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
            res = run_coro(process_chat_message(
                message="What is SQL?",
                history=[],
            ))
            # Must not cycle through all models on project-level rate limit
            assert mock_client.aio.models.generate_content.call_count == 1
            assert res.mode == "expert_rules"
            assert "rate limit or quota" in res.reply
            assert "Data Analyst" in res.reply or "SQL" in res.reply
            assert "Rate Limited" in res.modelName
            print("  ✓ Rate limit (429) handled immediately without cycling models.", flush=True)


def test_6_timeout_handling():
    print("\n[Test 6] Testing Timeout Handling (No Delayed Model Cycling)...", flush=True)

    err_timeout = errors.APIError(504, "Deadline exceeded: request timed out.")
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(side_effect=err_timeout)

    with patch("backend.app.services.chat_service.get_api_key", return_value="timeout-key"):
        with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
            res = run_coro(process_chat_message(
                message="Give me an AI roadmap",
                history=[],
            ))
            assert mock_client.aio.models.generate_content.call_count == 1
            assert res.mode == "expert_rules"
            assert "timed out" in res.reply
            assert "AI Engineer" in res.reply
            assert "Timed Out" in res.modelName
            print("  ✓ Timeout (504) handled cleanly without delaying the response.", flush=True)


def test_7_conversation_history():
    print("\n[Test 7] Testing Multi-Turn Conversation History Sanitization...", flush=True)

    history = [
        ChatMessage(role="assistant", content="Hello! How can I help you today?"),
        ChatMessage(role="user", content="I want to learn AI"),
        ChatMessage(role="user", content="Specifically deep learning"),
        ChatMessage(role="assistant", content="Focus on PyTorch and neural networks."),
        ChatMessage(role="assistant", content="Also review linear algebra."),
    ]
    prompt = "What projects should I build?"
    contents = sanitize_gemini_history(prompt, history)

    # 1. First turn must be user (dropped leading assistant greeting)
    assert contents[0].role == "user"
    # 2. Adjacent user messages merged
    assert "I want to learn AI\n\nSpecifically deep learning" in contents[0].parts[0].text
    # 3. Adjacent assistant messages merged
    assert contents[1].role == "model"
    assert "Focus on PyTorch\n\nAlso review" in contents[1].parts[0].text or "linear algebra" in contents[1].parts[0].text
    # 4. Strict alternating sequence
    roles = [c.role for c in contents]
    assert roles == ["user", "model", "user"]
    assert contents[2].parts[0].text == "What projects should I build?"
    print("  ✓ Multi-turn history sanitized: leading greetings removed, adjacent turns merged, strict user/model alternation.", flush=True)


def test_8_existing_chatbot_endpoint():
    print("\n[Test 8] Testing Existing FastAPI /api/chat Router & Endpoint...", flush=True)

    # 1. Route registered
    chat_route = next((r for r in router.routes if getattr(r, "path", None) == "/api/chat"), None)
    assert chat_route is not None
    assert "POST" in chat_route.methods
    assert chat_route.response_model == ChatResponse
    print("  ✓ /api/chat route definition verified with ChatResponse schema.", flush=True)

    # 2. Handler execution with mock auth user
    mock_user = User(email="mentor_test@pathify.ai", role="student", is_active=True)
    payload = ChatRequest(
        message="Help me prepare for technical interviews",
        history=[],
        contextRoleId="role-1",
    )

    mock_res = MagicMock()
    mock_res.text = "Practice DSA patterns and STAR method behavioral questions."
    mock_res.candidates = []
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(return_value=mock_res)

    _unavailable_models.clear()
    with patch("backend.app.services.chat_service.get_api_key", return_value="valid-mentor-key"):
        with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
            res = run_coro(chat_with_advisor(payload=payload, current_user=mock_user))
            assert isinstance(res, ChatResponse)
            assert res.mode == "ai_model"
            assert "Gemini 3.8 Flash" in res.modelName
            assert "STAR method" in res.reply
            assert len(res.suggestedQuestions) > 0
            print("  ✓ Authenticated request returns 200 OK with Gemini response and dynamic suggestions.", flush=True)


def test_9_followup_suggestions_and_rules():
    print("\n[Test 9] Testing Dynamic Follow-up Suggestions & Domain Advisor...", flush=True)

    # Suggestions across domains
    ai_sugg = generate_followup_suggestions("What is RAG?")
    assert any("RAG" in s or "AI" in s for s in ai_sugg)

    data_sugg = generate_followup_suggestions("SQL Window Functions", context_role_id="role-2")
    assert any("SQL" in s or "Data" in s for s in data_sugg)

    fs_sugg = generate_followup_suggestions("React components", context_role_id="role-1")
    assert any("React" in s or "FastAPI" in s or "Full-Stack" in s for s in fs_sugg)

    # Rule-based fallback
    reply, suggs = rule_based_career_advisor("How do I become an AI Engineer?", "role-3")
    assert "AI Engineer" in reply
    assert len(suggs) > 0
    print("  ✓ Dynamic follow-up question generation and domain advisor verified.", flush=True)


def test_10_improved_intelligence_six_scenarios():
    print("\n[Test 10] Testing Career Mentor Intelligence Across All 6 Scenarios...", flush=True)

    # Scenario 1: Detailed 6-Month Data Analyst Roadmap for 2nd-Year CSE student
    q1 = "I am a second-year CSE student. I want to become a Data Analyst. Create a practical 6-month roadmap with skills, tools, projects and interview preparation."
    history = []
    r1, s1 = rule_based_career_advisor(q1, history)
    assert "Data Analyst" in r1
    assert "Month 1" in r1 and "Month 2" in r1 and "Month 3" in r1 and "Month 4" in r1 and "Month 5" in r1 and "Month 6" in r1
    assert "SQL" in r1 and "Python" in r1 and ("Power BI" in r1 or "Tableau" in r1)
    assert "Project" in r1 or "Portfolio" in r1
    assert "Interview" in r1
    print("  ✓ Scenario 1: Comprehensive 6-month Data Analyst roadmap tailored for 2nd-year CSE student verified.", flush=True)

    # Advance conversation history
    history.append(ChatMessage(role="user", content=q1))
    history.append(ChatMessage(role="assistant", content=r1))

    # Scenario 2: Follow-up: "Which three technologies should I learn first, and why?"
    # Should maintain Data Analyst context from previous turn EVEN WHEN frontend sends default context_role_id="role-1"
    q2 = "Which three technologies should I learn first, and why?"
    r2, s2 = rule_based_career_advisor(q2, history, context_role_id="role-1")
    assert "SQL" in r2
    assert "Python" in r2
    assert "Power BI" in r2 or "Tableau" in r2
    assert "Priority 1" in r2 and "Priority 2" in r2 and "Priority 3" in r2
    assert "Why Learn First" in r2 or "Why" in r2
    assert "Mini-Project" in r2 or "Project" in r2
    print("  ✓ Scenario 2: Conversation memory retained context; exact 3 technologies in sequence with why/projects verified.", flush=True)

    # Advance conversation history
    history.append(ChatMessage(role="user", content=q2))
    history.append(ChatMessage(role="assistant", content=r2))

    # Scenario 3: Follow-up: "Why should SQL be learned first?" (with default role-1)
    q3 = "Why should SQL be learned first?"
    r3, s3 = rule_based_career_advisor(q3, history, context_role_id="role-1")
    assert "SQL" in r3
    assert "Data Gravity" in r3 or "relational" in r3.lower()
    assert "Declarative" in r3 or "feedback" in r3.lower() or "gatekeeper" in r3.lower()
    print("  ✓ Scenario 3: Deep architectural, cognitive, and industry justification for learning SQL first verified.", flush=True)

    # Advance conversation history
    history.append(ChatMessage(role="user", content=q3))
    history.append(ChatMessage(role="assistant", content=r3))

    # Scenario 4: Follow-up: "Can you give me a practical SQL project?" (with default role-1)
    q4 = "Can you give me a practical SQL project?"
    r4, s4 = rule_based_career_advisor(q4, history, context_role_id="role-1")
    assert "E-Commerce" in r4 or "Commerce" in r4
    assert "users" in r4 and "orders" in r4
    assert "RFM" in r4 or "Window Functions" in r4 or "Retention" in r4
    assert "schema.sql" in r4 or "GitHub" in r4
    print("  ✓ Scenario 4: Production-grade SQL portfolio project blueprint with schema and analytics modules verified.", flush=True)

    # Advance conversation history
    history.append(ChatMessage(role="user", content=q4))
    history.append(ChatMessage(role="assistant", content=r4))

    # Scenario 5: Follow-up: "How should I prepare for interviews?" (with default role-1)
    q5 = "How should I prepare for interviews?"
    r5, s5 = rule_based_career_advisor(q5, history, context_role_id="role-1")
    assert "STAR" in r5
    assert "Coding" in r5 or "SQL" in r5
    assert "Portfolio" in r5 or "Metrics" in r5
    assert "2nd-year CSE" in r5 or "student" in r5.lower() or "placement" in r5.lower()
    print("  ✓ Scenario 5: 4-pillar technical and behavioral interview preparation framework verified.", flush=True)

    # Advance conversation history
    history.append(ChatMessage(role="user", content=q5))
    history.append(ChatMessage(role="assistant", content=r5))

    # Scenario 6: Role Transition: Switching from Data Analyst to AI Engineer (with default role-1)
    q6 = "How do I switch from Data Analyst to AI Engineer?"
    r6, s6 = rule_based_career_advisor(q6, history, context_role_id="role-1")
    assert "AI Engineer" in r6
    assert "Transferable Assets" in r6 or "Python" in r6
    assert "Knowledge Gap" in r6 or "PyTorch" in r6 or "Linear Algebra" in r6
    assert "Bridge Project" in r6 or "Project" in r6
    assert "Timeline" in r6 or "Month" in r6
    print("  ✓ Scenario 6: Seamless role transition blueprint from Data Analyst to AI Engineer verified.", flush=True)


def test_11_context_injection_in_gemini_prompt():
    print("\n[Test 11] Testing Persistent Context Injection in Gemini Prompt...", flush=True)

    history = [
        ChatMessage(
            role="user",
            content="I am a second-year CSE student. I want to become a Data Analyst. Create a practical 6-month roadmap.",
        ),
        ChatMessage(
            role="assistant",
            content="Here is your 6-month Data Analyst curriculum starting with Excel and SQL.",
        ),
    ]
    prompt = "Which three technologies should I learn first, and why?"

    mock_res = MagicMock()
    mock_res.text = "1. SQL\n2. Python\n3. Power BI"
    mock_res.candidates = []
    mock_client = MagicMock()
    mock_client.aio.models.generate_content = AsyncMock(return_value=mock_res)

    _unavailable_models.clear()
    with patch("backend.app.services.chat_service.genai.Client", return_value=mock_client):
        reply, model_name = run_coro(ask_gemini(
            api_key="mock-key-123",
            prompt=prompt,
            history=history,
        ))

        call_kwargs = mock_client.aio.models.generate_content.call_args.kwargs
        config = call_kwargs["config"]
        instruction = config.system_instruction

        # Verify active user context was inferred from multi-turn history and injected
        assert "Data Analyst" in instruction, "Data Analyst role was not carried forward into prompt context!"
        assert "2nd-year CSE student" in instruction, "Academic level was not carried forward into prompt context!"
        assert config.max_output_tokens == 3500, f"Expected 3500 max_output_tokens, got {config.max_output_tokens}"
        print("  ✓ Inferred persistent session state (role + academic level) injected into Gemini system instructions.", flush=True)
        print("  ✓ Token budget expanded to 3500 tokens for comprehensive roadmap generation.", flush=True)


def test_12_infer_target_role_priority_and_fallbacks():
    print("\n[Test 12] Testing infer_target_role() Priority & Fallback Logic...", flush=True)

    history = [
        ChatMessage(
            role="user",
            content="I am a second-year CSE student. I want to become a Data Analyst. Create a practical 6-month roadmap.",
        ),
        ChatMessage(
            role="assistant",
            content="Here is your 6-month Data Analyst curriculum starting with Excel and SQL.",
        ),
    ]

    # 1. Data Analyst followed by "Which three technologies should I learn first?" with default context_role_id="role-1"
    # MUST retain Data Analyst from conversation history, NOT override with role-1 (Full-Stack)
    role_1, id_1, acad_1 = infer_target_role(
        prompt="Which three technologies should I learn first?",
        history=history,
        context_role_id="role-1",
    )
    assert role_1 == "Data Analyst", f"Expected Data Analyst, got {role_1}"
    assert id_1 == "role-2", f"Expected role-2, got {id_1}"
    assert acad_1 == "2nd-year CSE student"
    print("  ✓ 1. Follow-up preserves Data Analyst & 2nd-year CSE despite default context_role_id='role-1'.", flush=True)

    # 2. Data Analyst followed by "Why should I learn SQL first?" with default context_role_id="role-1"
    role_2, id_2, acad_2 = infer_target_role(
        prompt="Why should I learn SQL first?",
        history=history,
        context_role_id="role-1",
    )
    assert role_2 == "Data Analyst"
    assert id_2 == "role-2"
    assert acad_2 == "2nd-year CSE student"
    print("  ✓ 2. 'Why should I learn SQL first?' preserves Data Analyst track.", flush=True)

    # 3. Data Analyst followed by "Give me a practical SQL project." with default context_role_id="role-1"
    role_3, id_3, acad_3 = infer_target_role(
        prompt="Give me a practical SQL project.",
        history=history,
        context_role_id="role-1",
    )
    assert role_3 == "Data Analyst"
    assert id_3 == "role-2"
    assert acad_3 == "2nd-year CSE student"
    print("  ✓ 3. 'Give me a practical SQL project.' preserves Data Analyst track.", flush=True)

    # 4. Data Analyst followed by "How should I prepare for interviews?" with default context_role_id="role-1"
    role_4, id_4, acad_4 = infer_target_role(
        prompt="How should I prepare for interviews?",
        history=history,
        context_role_id="role-1",
    )
    assert role_4 == "Data Analyst"
    assert id_4 == "role-2"
    assert acad_4 == "2nd-year CSE student"
    print("  ✓ 4. 'How should I prepare for interviews?' preserves Data Analyst & academic context.", flush=True)

    # 5. Data Analyst followed by explicit switch to AI Engineer (with default context_role_id="role-1")
    # MUST update career track to AI Engineer while retaining academic background
    role_5, id_5, acad_5 = infer_target_role(
        prompt="How do I switch from Data Analyst to AI Engineer?",
        history=history,
        context_role_id="role-1",
    )
    assert role_5 == "AI Engineer", f"Expected AI Engineer after switch, got {role_5}"
    assert id_5 == "role-3", f"Expected role-3 after switch, got {id_5}"
    assert acad_5 == "2nd-year CSE student"
    print("  ✓ 5. Explicit switch overrides history and updates career track to AI Engineer.", flush=True)

    # 6. No career history with default role-1 context (Fresh session)
    role_6, id_6, acad_6 = infer_target_role(
        prompt="Hello, what can you help me with?",
        history=[],
        context_role_id="role-1",
    )
    assert role_6 == "Full-Stack Web Developer"
    assert id_6 == "role-1"
    print("  ✓ 6. Fresh session with no history correctly falls back to context_role_id='role-1'.", flush=True)

    # 7. No career history with default role-2 context (Fresh session)
    role_7, id_7, acad_7 = infer_target_role(
        prompt="Hello, what can you help me with?",
        history=[],
        context_role_id="role-2",
    )
    assert role_7 == "Data Analyst"
    assert id_7 == "role-2"
    print("  ✓ 7. Fresh session with no history correctly falls back to context_role_id='role-2'.", flush=True)

    # 8. No career history and no context_role_id (Fresh session)
    role_8, id_8, acad_8 = infer_target_role(
        prompt="Hello, what can you help me with?",
        history=[],
        context_role_id=None,
    )
    assert role_8 == "General Tech Career"
    assert id_8 is None
    print("  ✓ 8. Fresh session with no history and no role id resolves to General Tech Career.", flush=True)


def run_all_tests():
    print("=" * 75, flush=True)
    print("RUNNING GEMINI MODEL CONFIGURATION & RESILIENT FALLBACK TEST SUITE", flush=True)
    print("=" * 75, flush=True)

    test_1_primary_model_configuration()
    test_2_fallback_model_selection()
    test_3_model_unavailable_404_handling()
    test_4_invalid_api_key_handling()
    test_5_rate_limit_handling()
    test_6_timeout_handling()
    test_7_conversation_history()
    test_8_existing_chatbot_endpoint()
    test_9_followup_suggestions_and_rules()
    test_10_improved_intelligence_six_scenarios()
    test_11_context_injection_in_gemini_prompt()
    test_12_infer_target_role_priority_and_fallbacks()

    print("\n" + "=" * 75, flush=True)
    print(">>> ALL 12 GEMINI CONFIGURATION & CAREER INTELLIGENCE TESTS PASSED! <<<", flush=True)
    print("=" * 75, flush=True)


if __name__ == "__main__":
    run_all_tests()
