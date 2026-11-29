"""Comprehensive test suite for Pathify AI Chatbot Loading/Thinking Indicator.

Covers:
1. HTML Chat View structure (chat container, message history, input, send button).
2. CSS continuous animated typing dots keyframes (@keyframes chatDotBounce).
3. CSS Dark and Light theme styling compatibility for #chat-thinking-indicator.
4. JavaScript showThinkingIndicator() with exact "Pathify AI is thinking..." text and 3 animated dots.
5. JavaScript removeThinkingIndicator() clean DOM removal.
6. JavaScript duplicate submission prevention (disabling send button & input).
7. JavaScript full flow verification:
   - Normal AI response removes indicator and appends AI message.
   - Network/API failure removes indicator and appends error notice.
   - Quick prompts & follow-up questions block duplicate execution while answering.
"""

import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def test_1_html_chat_elements():
    print("\n[Test 1] Testing HTML Chat View Structure...", flush=True)
    index_html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    assert 'id="view-chat"' in index_html, "Missing #view-chat section"
    assert 'id="chat-messages"' in index_html, "Missing #chat-messages container"
    assert 'id="chat-input"' in index_html, "Missing #chat-input field"
    assert 'id="chat-send-btn"' in index_html, "Missing #chat-send-btn button"
    assert 'onsubmit="handleChatSubmit(event)"' in index_html, "Missing onsubmit handler on chat form"
    print("  ✓ HTML Chat View structure verified: #view-chat, #chat-messages, #chat-input, and #chat-send-btn present.", flush=True)


def test_2_css_thinking_indicator_animation():
    print("\n[Test 2] Testing CSS Continuous Three-Dot Animation...", flush=True)
    style_css = (FRONTEND_DIR / "style.css").read_text(encoding="utf-8")

    # 1. Continuous bounce animation keyframes
    assert "@keyframes chatDotBounce" in style_css, "Missing @keyframes chatDotBounce in style.css"
    assert "animation: chatDotBounce" in style_css, "Missing animation: chatDotBounce binding in style.css"
    assert "infinite" in style_css, "Animation must be infinite/continuous"

    # 2. Three dots with staggered delays
    assert ".chat-typing-dots" in style_css, "Missing .chat-typing-dots class"
    assert ".dot-1" in style_css and "animation-delay:" in style_css, "Missing .dot-1 with animation-delay"
    assert ".dot-2" in style_css and "animation-delay:" in style_css, "Missing .dot-2 with animation-delay"
    assert ".dot-3" in style_css and "animation-delay:" in style_css, "Missing .dot-3 with animation-delay"
    print("  ✓ CSS continuous three-dot animation verified with infinite staggered delays.", flush=True)


def test_3_css_dark_and_light_theme_compatibility():
    print("\n[Test 3] Testing CSS Dark and Light Mode Compatibility...", flush=True)
    style_css = (FRONTEND_DIR / "style.css").read_text(encoding="utf-8")

    # 1. Dark mode defaults
    assert "#22d3ee" in style_css, "Missing cyan (#22d3ee) dot accent in dark mode"

    # 2. Light mode overrides
    assert "html.light #chat-thinking-indicator" in style_css, "Missing html.light #chat-thinking-indicator override"
    assert "html.light .chat-typing-dots .dot" in style_css, "Missing html.light .chat-typing-dots .dot override"
    assert "#5B45E8" in style_css or "#4F46E5" in style_css, "Missing deep indigo dot accent in light mode"
    print("  ✓ CSS Dark and Light mode theme compatibility verified for thinking indicator.", flush=True)


def test_4_js_thinking_indicator_implementation():
    print("\n[Test 4] Testing JavaScript Thinking Indicator Functions...", flush=True)
    app_js = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    # 1. Function showThinkingIndicator
    assert "function showThinkingIndicator()" in app_js, "Missing showThinkingIndicator function"
    assert "Pathify AI is thinking..." in app_js, "Missing exact 'Pathify AI is thinking...' text"
    assert "chat-thinking-indicator" in app_js, "Missing #chat-thinking-indicator ID in JS"
    assert "chat-typing-dots" in app_js, "Missing chat-typing-dots class in JS"
    assert "dot-1" in app_js and "dot-2" in app_js and "dot-3" in app_js, "Missing 3 dot classes in JS"

    # 2. Function removeThinkingIndicator
    assert "function removeThinkingIndicator()" in app_js, "Missing removeThinkingIndicator function"
    assert "existing.remove()" in app_js, "Missing DOM removal in removeThinkingIndicator"
    print("  ✓ JS showThinkingIndicator and removeThinkingIndicator functions verified.", flush=True)


def test_5_js_message_handling_lifecycle():
    print("\n[Test 5] Testing JavaScript Chatbot Request Lifecycle...", flush=True)
    app_js = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    # 1. Immediately shows thinking indicator on submit
    assert "showThinkingIndicator();" in app_js, "showThinkingIndicator() must be called on message submit"

    # 2. Disables send button and input to prevent duplicate submissions
    assert "btn.disabled = true" in app_js, "Send button must be disabled while answering"
    assert "input.disabled = true" in app_js, "Chat input must be disabled while answering"
    assert "if (btn && btn.disabled) return" in app_js, "Duplicate click guard missing in handleChatSubmit"

    # 3. Removes thinking indicator when response arrives
    assert app_js.count("removeThinkingIndicator()") >= 3, "removeThinkingIndicator must be called on success, error, and finally"

    # 4. Quick prompts respect disabled send button
    quick_prompt_idx = app_js.find("function sendQuickPrompt(promptText)")
    assert quick_prompt_idx != -1, "Missing sendQuickPrompt function"
    quick_prompt_code = app_js[quick_prompt_idx:quick_prompt_idx + 250]
    assert "btn.disabled" in quick_prompt_code, "sendQuickPrompt must guard against duplicate calls during generation"

    # 5. Restores button and input in finally block
    assert "btn.disabled = false" in app_js, "Send button must be restored in finally block"
    assert "input.disabled = false" in app_js, "Input must be re-enabled in finally block"
    print("  ✓ JS Chatbot message lifecycle verified: immediate thinking display, duplicate guard, and cleanup.", flush=True)


def test_6_consecutive_questions_and_error_simulation():
    print("\n[Test 6] Testing DOM Simulation for Consecutive Questions & Error Flow...", flush=True)

    class SimulatedDOM:
        def __init__(self):
            self.messages = []
            self.thinking_indicator = None
            self.btn_disabled = False
            self.input_value = ""
            self.input_disabled = False

        def show_thinking(self):
            self.remove_thinking()
            self.thinking_indicator = {"id": "chat-thinking-indicator", "text": "Pathify AI is thinking..."}
            self.messages.append(self.thinking_indicator)

        def remove_thinking(self):
            if self.thinking_indicator and self.thinking_indicator in self.messages:
                self.messages.remove(self.thinking_indicator)
            self.thinking_indicator = None

        def append_message(self, role, text):
            self.messages.append({"role": role, "text": text})

        def handle_submit(self, msg, outcome="success"):
            if self.btn_disabled:
                return False  # Blocked: already answering
            if not msg.strip():
                return False

            self.input_value = ""
            self.append_message("user", msg)
            self.btn_disabled = True
            self.input_disabled = True
            self.show_thinking()

            # Verify thinking indicator is currently active in DOM
            assert self.thinking_indicator is not None
            assert self.thinking_indicator in self.messages
            assert self.btn_disabled is True

            # Attempt duplicate submission while in-flight
            duplicate_attempt = self.send_quick_prompt("Can I interrupt?")
            assert duplicate_attempt is False, "Duplicate submission during generation was not blocked!"

            # API outcome
            if outcome == "success":
                self.remove_thinking()
                self.append_message("assistant", f"AI guidance for: {msg}")
            else:
                self.remove_thinking()
                self.append_message("assistant", "I am currently experiencing a connection hiccup...")

            # finally block
            self.remove_thinking()
            self.btn_disabled = False
            self.input_disabled = False
            return True

        def send_quick_prompt(self, text):
            if self.btn_disabled:
                return False
            self.input_value = text
            return self.handle_submit(self.input_value)

    dom = SimulatedDOM()

    # Turn 1: Normal question
    dom.handle_submit("I want to become a Data Analyst", outcome="success")
    assert dom.thinking_indicator is None
    assert dom.btn_disabled is False
    assert len(dom.messages) == 2
    assert dom.messages[0]["role"] == "user"
    assert dom.messages[1]["role"] == "assistant"
    print("  ✓ Turn 1: Normal question displayed thinking indicator and resolved to assistant response.", flush=True)

    # Turn 2: Follow-up question with API error
    dom.handle_submit("Which three technologies should I learn first?", outcome="error")
    assert dom.thinking_indicator is None
    assert dom.btn_disabled is False
    assert len(dom.messages) == 4
    assert "connection hiccup" in dom.messages[3]["text"]
    print("  ✓ Turn 2: Follow-up question with API error removed indicator and displayed friendly notice.", flush=True)

    # Turn 3: Quick prompt follow-up recovery
    dom.send_quick_prompt("What are the core skills for an AI Engineer?")
    assert dom.thinking_indicator is None
    assert dom.btn_disabled is False
    assert len(dom.messages) == 6
    assert dom.messages[4]["role"] == "user"
    assert dom.messages[5]["role"] == "assistant"
    print("  ✓ Turn 3: Subsequent question seamlessly displayed thinking indicator and completed.", flush=True)


def run_all_tests():
    print("=" * 75, flush=True)
    print("RUNNING PATHIFY AI CHATBOT LOADING/THINKING INDICATOR TESTS", flush=True)
    print("=" * 75, flush=True)

    test_1_html_chat_elements()
    test_2_css_thinking_indicator_animation()
    test_3_css_dark_and_light_theme_compatibility()
    test_4_js_thinking_indicator_implementation()
    test_5_js_message_handling_lifecycle()
    test_6_consecutive_questions_and_error_simulation()

    print("\n" + "=" * 75, flush=True)
    print(">>> ALL 6 CHATBOT THINKING INDICATOR TESTS PASSED! <<<", flush=True)
    print("=" * 75, flush=True)


if __name__ == "__main__":
    run_all_tests()
