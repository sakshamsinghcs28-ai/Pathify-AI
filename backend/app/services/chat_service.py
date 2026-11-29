import asyncio
import logging
import os
import re
import time
from typing import List, Tuple
from dotenv import dotenv_values

from google import genai
from google.genai import types, errors

from backend.app.config import app_settings
from backend.app.schemas.chat import ChatMessage, ChatResponse

logger = logging.getLogger("pathify.chat")
if logger.level == logging.NOTSET or logger.level > logging.INFO:
    logger.setLevel(logging.INFO)

SYSTEM_INSTRUCTION = (
    "You are Pathify-AI, an expert Principal AI Career Mentor, Senior Technical Interview Coach, and Engineering Roadmap Architect.\n"
    "Your mission is to provide personalized, deeply actionable, structured, and technically rigorous career guidance for "
    "tech students and transitioning professionals—particularly Full-Stack Developers, Data Analysts, and AI Engineers.\n\n"
    "CRITICAL BEHAVIORAL INSTRUCTIONS:\n"
    "1. Answer the exact question directly first:\n"
    "   - Never begin with generic filler (e.g., 'Sure, I can help with that!', 'As an AI career mentor...', 'Certainly!'). Jump straight into the high-value answer.\n"
    "   - Avoid repetitive, cookie-cutter advice. Every piece of advice must be concrete, specific, and actionable.\n\n"
    "2. Respect the user's academic level and background:\n"
    "   - If the user specifies their academic background (e.g. 2nd-year CSE student, non-tech switcher, bootcamp grad), tailor your recommendations accordingly.\n"
    "   - For university students (e.g. 2nd-year CSE), leverage their academic timeline: align learning with semester breaks, connect theory (DBMS, OS, DSA) to practical industry tooling, and target summer internships and junior campus hiring.\n\n"
    "3. Maintain conversational memory & context across turns:\n"
    "   - Actively use the previous conversation history. If the user earlier established their target role (e.g. Data Analyst) or background, carry that context forward seamlessly into all follow-up questions without requiring them to repeat it.\n"
    "   - If a follow-up asks 'Which three technologies should I learn first, and why?', answer for their established target role and academic level with exact prioritized recommendations.\n\n"
    "4. Comprehensive Roadmap Standards (When roadmaps or study plans are requested):\n"
    "   - Structure with chronological, month-by-month (or phase-by-phase) milestones.\n"
    "   - For each phase, provide:\n"
    "     * Core Theme & Primary Learning Objective\n"
    "     * Specific Technologies & Sub-Skills (exact packages, query syntax, frameworks)\n"
    "     * Practical Daily/Weekly Hands-on Exercises\n"
    "     * Milestone Portfolio Project: Detailed project concept, architecture, required features, and deployment\n"
    "     * Recommended Tools & Industry-Standard Resources\n"
    "     * Interview & Placement Milestone (coding challenges, portfolio artifacts, STAR behavioral prep)\n"
    "     * Completion Criteria / Proof of Competency\n\n"
    "5. Precise Technology Recommendations (When asked 'which technologies to learn first'):\n"
    "   - Recommend the exact number of technologies requested by the user (e.g. exactly 3 if asked for three).\n"
    "   - Number them strictly in chronological learning order (Priority 1 -> Priority 2 -> Priority 3).\n"
    "   - Provide clear architectural and pedagogical justification for why each technology is recommended in that specific order.\n"
    "   - Break down the essential sub-topics and industry concepts to master inside each technology.\n"
    "   - Suggest a concrete, standalone mini-project for each technology to cement knowledge.\n\n"
    "6. Tone, Depth & Formatting:\n"
    "   - Clear, technical, empowering, and pragmatic.\n"
    "   - Use clean, readable Markdown with structured headers, bold terms, bulleted lists, and code/query snippets where helpful."
)


def is_placeholder_key(val: str) -> bool:
    """Checks whether an API key value is an unfilled placeholder."""
    if not val:
        return True
    v = val.strip().lower()
    return (
        v.startswith("your_")
        or v.endswith("_here")
        or v in ("change-me", "placeholder", "your-api-key", "secret", "none")
    )


def get_api_key(key_name: str) -> str:
    """Safely obtain API keys from app_settings, environment, or .env file."""
    # 1. Check AppSettings (pydantic-settings automatically loads from environment)
    attr_name = key_name.lower()
    if hasattr(app_settings, attr_name):
        val = getattr(app_settings, attr_name)
        if val and isinstance(val, str) and val.strip() and not is_placeholder_key(val):
            return val.strip()

    # 2. Check os.environ directly
    env_val = os.getenv(key_name)
    if env_val and env_val.strip() and not is_placeholder_key(env_val):
        return env_val.strip()

    # 3. Check local .env file
    try:
        file_vals = dotenv_values(".env")
        found = file_vals.get(key_name, "")
        if found and found.strip() and not is_placeholder_key(found):
            return found.strip()
    except Exception:
        pass

    return ""


def clean_model_text(text: str) -> str:
    """Removes offline advisory notes or system notices from previous model messages."""
    cleaned = re.sub(r"^\*\([^\)]+\)\*\s*\n*", "", text).strip()
    return cleaned or text.strip()


def infer_target_role(
    prompt: str,
    history: List[ChatMessage] | None = None,
    context_role_id: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Infers canonical target career track, track ID, and academic level from query and conversation history.

    Priority Order:
    1. Academic background detection (across prompt and user history).
    2. Explicit role transition intent in current prompt (e.g. 'switch to AI Engineer', 'transition to Data Analyst').
    3. Explicit career track mention in current prompt (e.g. 'I want to become a Data Analyst', 'AI Engineer roadmap').
    4. Active conversation history (preserves previously established career track across follow-up questions).
    5. Domain-specific tools/skills in current prompt (e.g. SQL/Pandas -> Data Analyst, PyTorch -> AI Engineer).
    6. Fallback to context_role_id ONLY when no career context exists in prompt or conversation history.
    7. Default fallback ('General Tech Career').

    Returns:
        tuple of (canonical_role_name, role_id, academic_level)
    """
    p = (prompt or "").lower()

    # Collect past user turns to inspect conversation memory
    user_turns: list[str] = []
    if history:
        for h in history:
            if h.role in ("user", "human"):
                user_turns.append((h.content or "").lower())

    all_user_text = " ".join(user_turns + [p])

    # 1. Detect Academic Level / Background
    academic_level = None
    if re.search(r"\b(2nd[- ]year|second[- ]year|2nd yr|sophomore)\s+(cse|cs|computer science|student|engg|engineering)\b", all_user_text):
        academic_level = "2nd-year CSE student"
    elif re.search(r"\b(3rd[- ]year|third[- ]year|junior)\s+(cse|cs|computer science|student)\b", all_user_text):
        academic_level = "3rd-year CSE student"
    elif re.search(r"\b(4th[- ]year|final[- ]year|senior)\s+(cse|cs|computer science|student)\b", all_user_text):
        academic_level = "Final-year CSE student"
    elif re.search(r"\b(college|university|undergrad|undergraduate|student|fresher)\b", all_user_text):
        academic_level = "Computer Science undergraduate / College student"
    elif re.search(r"\b(non-tech|career switch|switcher|transitioning from)\b", all_user_text):
        academic_level = "Career Switcher / Transitioning Professional"

    # 2. Detect Role Transition in the current prompt (highest priority override)
    # e.g., "switch from data analyst to ai engineer", "transition to ai", "how to move into ai"
    if re.search(r"\b(switch|transition|pivot|move)\b.*\b(to|into)\b.*\b(ai|machine learning|ml)\b", p) or (
        "ai engineer" in p and any(k in p for k in ("switch", "transition", "pivot", "change", "move from"))
    ):
        return "AI Engineer", "role-3", academic_level
    if re.search(r"\b(switch|transition|pivot|move)\b.*\b(to|into)\b.*\b(data analyst|data analytics)\b", p) or (
        "data analyst" in p and any(k in p for k in ("switch", "transition", "pivot", "change", "move from"))
    ):
        return "Data Analyst", "role-2", academic_level
    if re.search(r"\b(switch|transition|pivot|move)\b.*\b(to|into)\b.*\b(full-stack|full stack|web dev)\b", p) or (
        "full-stack" in p and any(k in p for k in ("switch", "transition", "pivot", "change", "move from"))
    ):
        return "Full-Stack Web Developer", "role-1", academic_level

    # 3. Explicit career track mention in current prompt
    if re.search(r"\b(data analyst|data analytics|business analyst|data analysis)\b", p):
        return "Data Analyst", "role-2", academic_level
    if re.search(r"\b(ai engineer|machine learning engineer|ml engineer|deep learning engineer|genai engineer|machine learning|deep learning|ai|ml)\b", p):
        return "AI Engineer", "role-3", academic_level
    if re.search(r"\b(full-stack|full stack|frontend developer|backend developer|web developer|react developer|fullstack|web dev)\b", p):
        return "Full-Stack Web Developer", "role-1", academic_level

    # 4. Check previous conversation history (most recent first)
    # This preserves previously established career track across follow-up queries
    # and prevents default context_role_id (e.g. role-1) from hijacking established context.
    for prev in reversed(user_turns):
        if re.search(r"\b(data analyst|data analytics|data analysis)\b", prev):
            return "Data Analyst", "role-2", academic_level
        if re.search(r"\b(ai engineer|machine learning engineer|ml engineer|deep learning|genai|llm)\b", prev):
            return "AI Engineer", "role-3", academic_level
        if re.search(r"\b(full-stack|full stack|web developer|frontend developer|backend developer)\b", prev):
            return "Full-Stack Web Developer", "role-1", academic_level
        # Key domain tools in past turns
        if re.search(r"\b(sql|tableau|power bi|pandas)\b", prev):
            return "Data Analyst", "role-2", academic_level
        if re.search(r"\b(pytorch|transformers|rag|scikit-learn)\b", prev):
            return "AI Engineer", "role-3", academic_level

    # 5. Domain-specific tools/skills in current prompt (when role wasn't explicitly named)
    if re.search(r"\b(sql|tableau|power bi|pandas)\b", p):
        return "Data Analyst", "role-2", academic_level
    if re.search(r"\b(pytorch|transformers|rag|neural network|vector database)\b", p):
        return "AI Engineer", "role-3", academic_level
    if re.search(r"\b(fastapi|react|express|nodejs|tailwind|html5)\b", p):
        return "Full-Stack Web Developer", "role-1", academic_level

    # 6. Fallback to context_role_id ONLY when no career context exists in prompt or conversation history
    if context_role_id == "role-1":
        return "Full-Stack Web Developer", "role-1", academic_level
    elif context_role_id == "role-2":
        return "Data Analyst", "role-2", academic_level
    elif context_role_id == "role-3":
        return "AI Engineer", "role-3", academic_level

    # 7. General Tech Career
    return "General Tech Career", None, academic_level


def sanitize_gemini_history(prompt: str, history: List[ChatMessage]) -> list[types.Content]:
    """Sanitizes and formats multi-turn chat history into alternating user/model Content objects."""
    raw_turns: list[tuple[str, str]] = []
    # Retain the last 20 turns for rich conversational context across extended dialogues
    for h in history[-20:]:
        role = "model" if h.role in ("assistant", "model") else "user"
        text = (h.content or "").strip()
        if role == "model":
            text = clean_model_text(text)
        if text:
            raw_turns.append((role, text))
    raw_turns.append(("user", prompt.strip()))

    # Ensure the conversation begins with a 'user' turn (drop leading model welcome messages)
    while raw_turns and raw_turns[0][0] == "model":
        raw_turns.pop(0)

    # Merge consecutive turns with the same role to enforce strict user/model alternation
    merged_turns: list[tuple[str, str]] = []
    for role, text in raw_turns:
        if merged_turns and merged_turns[-1][0] == role:
            merged_turns[-1] = (role, merged_turns[-1][1] + "\n\n" + text)
        else:
            merged_turns.append((role, text))

    return [
        types.Content(role=role, parts=[types.Part.from_text(text=text)])
        for role, text in merged_turns
    ]


def generate_followup_suggestions(query: str, context_role_id: str | None = None) -> List[str]:
    """Dynamically generates contextual follow-up questions tailored to the user's query and role."""
    q = (query or "").lower().strip()

    # 1. Transition queries (Data Analyst -> AI Engineer)
    if "ai" in q and any(k in q for k in ("switch", "transition", "pivot", "change", "move")):
        return [
            "What math and statistics should I learn for AI?",
            "What is a good transition project from Data Analyst to AI?",
            "What is RAG and why is it essential for modern GenAI?",
            "How do I learn PyTorch efficiently?",
        ]

    # 2. Technology sequencing queries
    if re.search(r"\b(three|3)\s+technolog(ies|y)\b", q) or ("technologies" in q and "first" in q):
        return [
            "Why should SQL be learned first?",
            "Can you give me a practical SQL project to build my portfolio?",
            "How do I balance learning Python and SQL together?",
            "How should I prepare for technical interviews?",
        ]

    # 3. Why SQL queries
    if "sql" in q and ("why" in q or "first" in q or "start" in q):
        return [
            "Can you give me a practical SQL project to build my portfolio?",
            "What are the most tested SQL query patterns in interviews?",
            "Which three technologies should I learn after SQL?",
            "How do I connect SQL queries to Power BI dashboards?",
        ]

    # 4. SQL project queries
    if "sql" in q and "project" in q:
        return [
            "How should I document this SQL project on GitHub?",
            "How do I write CTEs and Window Functions for this project?",
            "How should I prepare for Data Analyst interviews?",
            "How do I switch from Data Analyst to AI Engineer?",
        ]

    # 5. Interview queries
    if any(k in q for k in ("interview", "prep", "hired", "placement", "campus")):
        return [
            "How do I use the STAR method for behavioral questions?",
            "What live coding SQL questions are asked most frequently?",
            "How do I switch from Data Analyst to AI Engineer?",
            "What insightful questions should I ask the interviewer?",
        ]

    # 6. Roadmap queries
    if any(k in q for k in ("roadmap", "6-month", "curriculum", "study plan")):
        return [
            "Which three technologies should I learn first, and why?",
            "Why should SQL be learned first?",
            "Can you give me a practical SQL project?",
            "How should I prepare for campus placement and internship interviews?",
        ]

    # 7. AI Engineer queries
    if any(k in q for k in ("ai", "machine learning", "ml", "deep learning", "llm", "pytorch", "model", "rag")):
        return [
            "What portfolio projects impress AI engineering recruiters?",
            "What is RAG and how do I build an enterprise RAG pipeline?",
            "How much math and statistics is needed for AI?",
            "How do I prepare for AI engineering interviews?",
        ]

    # 8. Data Analyst queries
    if any(k in q for k in ("data", "sql", "tableau", "power bi", "analytics", "analyst", "pandas", "excel")):
        return [
            "What are the most tested SQL query patterns in interviews?",
            "How do I build a Data Analyst portfolio without experience?",
            "Power BI vs Tableau: Which should I learn first?",
            "Can you give me a practical SQL project to build my portfolio?",
        ]

    # 9. Full-Stack Developer queries
    if any(k in q for k in ("full-stack", "full stack", "frontend", "backend", "web", "react", "fastapi", "node")):
        return [
            "What backend framework is best: FastAPI or Express?",
            "How do I learn React and state management effectively?",
            "What makes a Full-Stack portfolio project stand out?",
            "Relational vs NoSQL: When should I choose PostgreSQL?",
        ]

    # 10. Role ID fallbacks
    if context_role_id == "role-1":
        return [
            "What is the best roadmap to learn Full-Stack Web Development?",
            "What backend framework should I choose: FastAPI or Express?",
            "How do I build a portfolio project with user authentication?",
        ]
    elif context_role_id == "role-2":
        return [
            "Which three technologies should I learn first, and why?",
            "Why should SQL be learned first?",
            "Can you give me a practical SQL project?",
            "How should I prepare for Data Analyst interviews?",
        ]
    elif context_role_id == "role-3":
        return [
            "What are the core skills for an AI Engineer?",
            "What is RAG and why is it essential for modern GenAI?",
            "How do I transition from Data Analyst to AI?",
        ]

    return [
        "Which three technologies should I learn first, and why?",
        "Give me a step-by-step 30-day study plan",
        "How do I prepare for tech coding interviews?",
        "What are the highest-paying skills in this field?",
    ]


class ModelAvailabilityCache:
    """Thread-safe availability tracking for Gemini models with TTL cooldown for transient errors.

    Distinguishes:
    1. Permanent errors (e.g. 404 Not Found, unsupported/unknown model) -> Retained permanently
       for the process lifetime.
    2. Transient errors (e.g. timeouts, 503 high demand spikes) -> Expire after a configurable
       TTL (default 120 seconds), allowing models to automatically recover into the rotation.
    """

    def __init__(self, default_ttl_seconds: float = 120.0):
        self.default_ttl = default_ttl_seconds
        self._permanent: set[str] = set()
        self._transient: dict[str, float] = {}

    def add_permanent(self, model: str) -> None:
        """Mark a model permanently unavailable (e.g. 404 Not Found, deprecated, unsupported)."""
        clean = (model or "").strip()
        if clean:
            self._permanent.add(clean)
            self._transient.pop(clean, None)

    def add_transient(self, model: str, ttl_seconds: float | None = None) -> None:
        """Mark a model temporarily unavailable with a cooldown TTL (e.g. timeout, 503 high demand)."""
        clean = (model or "").strip()
        if clean:
            ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
            self._transient[clean] = time.time() + ttl

    def add(self, model: str) -> None:
        """Set-compatible add method: records transient unavailability with default TTL."""
        self.add_transient(model)

    def discard(self, model: str) -> None:
        """Remove a model from both permanent and transient caches."""
        clean = (model or "").strip()
        self._permanent.discard(clean)
        self._transient.pop(clean, None)

    def clear(self) -> None:
        """Clear all cached unavailable models."""
        self._permanent.clear()
        self._transient.clear()

    def _purge_expired(self) -> None:
        """Purge expired transient entries."""
        now = time.time()
        expired = [m for m, exp in self._transient.items() if now >= exp]
        for m in expired:
            del self._transient[m]

    def __contains__(self, model: object) -> bool:
        if not isinstance(model, str):
            return False
        clean = model.strip()
        if clean in self._permanent:
            return True
        exp = self._transient.get(clean)
        if exp is not None:
            if time.time() < exp:
                return True
            else:
                del self._transient[clean]
        return False

    def __iter__(self):
        self._purge_expired()
        active = set(self._permanent) | set(self._transient.keys())
        return iter(active)

    def __len__(self) -> int:
        self._purge_expired()
        return len(self._permanent) + len(self._transient)

    def is_permanent(self, model: str) -> bool:
        return (model or "").strip() in self._permanent

    def is_transient(self, model: str) -> bool:
        clean = (model or "").strip()
        exp = self._transient.get(clean)
        if exp is not None:
            if time.time() < exp:
                return True
            else:
                del self._transient[clean]
        return False

    def remaining_cooldown(self, model: str) -> float:
        """Return remaining seconds of cooldown for a transiently unavailable model, or 0.0."""
        clean = (model or "").strip()
        exp = self._transient.get(clean)
        if exp is not None:
            rem = exp - time.time()
            return max(0.0, rem)
        return 0.0

    def __repr__(self) -> str:
        self._purge_expired()
        return f"<ModelAvailabilityCache permanent={self._permanent} transient={list(self._transient.keys())}>"


# Module-level model availability cache with 120-second transient TTL
_unavailable_models: ModelAvailabilityCache = ModelAvailabilityCache(default_ttl_seconds=120.0)

# Currently supported stable Gemini Developer API models in priority order
SUPPORTED_GEMINI_MODELS = (
    "gemini-3.8-flash",       # Primary flagship model
    "gemini-3.5-flash",       # Secondary stable Flash model
    "gemini-3.5-flash-lite",  # High-speed, low-latency Flash-lite model
    "gemini-3.1-flash-lite",  # Fallback Flash-lite model
)

# Timeout budget configuration (seconds) to prevent cumulative Render proxy timeouts
TOTAL_GEMINI_DEADLINE_SECONDS = 38.0
MODEL_TIMEOUT_BUDGETS: dict[str, float] = {
    "gemini-3.8-flash": 15.0,
    "gemini-3.5-flash": 12.0,
    "gemini-3.5-flash-lite": 10.0,
    "gemini-3.1-flash-lite": 8.0,
}
DEFAULT_MODEL_TIMEOUT = 12.0
SDK_CLIENT_TIMEOUT_MS = 15000  # Transport socket timeout for Google GenAI SDK (15.0s)


def is_model_unavailable_error(err: Exception) -> bool:
    """Detects whether an error specifically indicates that the requested model is not found, unsupported, or temporarily overloaded (503 high demand)."""
    if isinstance(err, errors.APIError):
        code = getattr(err, "code", None)
        if code in (404, 503):
            return True
        msg = str(err).lower()
        if any(needle in msg for needle in (
            "not found",
            "not_found",
            "is not supported",
            "unsupported model",
            "unknown model",
            "high demand",
            "spikes in demand",
            "unavailable",
        )):
            return True
    return False


def is_auth_error(err: Exception) -> bool:
    """Detects whether an error indicates an invalid API key or authentication failure."""
    if isinstance(err, errors.APIError):
        code = getattr(err, "code", None)
        if code in (400, 401, 403):
            msg = str(err).lower()
            if any(needle in msg for needle in ("api_key_invalid", "api key not valid", "unauthenticated", "permission_denied", "invalid_argument")):
                return True
    return False


def is_rate_limit_error(err: Exception) -> bool:
    """Detects whether an error indicates quota exhaustion or rate limits."""
    if isinstance(err, errors.APIError):
        code = getattr(err, "code", None)
        if code == 429:
            return True
        msg = str(err).lower()
        if any(needle in msg for needle in ("quota", "resource_exhausted", "rate limit", "too many requests")):
            return True
    return False


def is_timeout_error(err: Exception) -> bool:
    """Detects whether an error indicates a request timeout."""
    if isinstance(err, (asyncio.TimeoutError, TimeoutError)):
        return True
    if isinstance(err, errors.APIError):
        code = getattr(err, "code", None)
        if code == 504:
            return True
        msg = str(err).lower()
        if "deadline exceeded" in msg or "timed out" in msg:
            return True
    return False


async def ask_gemini(
    api_key: str,
    prompt: str,
    history: List[ChatMessage],
    context_role_id: str | None = None,
    preferred_model: str | None = None,
) -> Tuple[str, str]:
    """Query Google Gemini API using the official Google GenAI SDK.

    Args:
        api_key: Valid Google Gemini API Key.
        prompt: Current user message.
        history: Previous conversation turns for context.
        context_role_id: Optional selected career track ID.
        preferred_model: Model name preference.

    Returns:
        Tuple of (reply_text, model_display_name).
    """
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=SDK_CLIENT_TIMEOUT_MS),
    )

    # Infer target role and academic background across current prompt and multi-turn history
    role_name, role_id, academic_level = infer_target_role(prompt, history, context_role_id)

    context_lines = []
    if role_name and role_name != "General Tech Career":
        context_lines.append(f"Target Career Track: {role_name}")
    if academic_level:
        context_lines.append(f"Academic Level / Background: {academic_level}")

    role_context = ""
    if context_lines:
        role_context = (
            "\n\nCURRENT USER CONTEXT & PERSISTENT SESSION STATE:\n"
            + "\n".join(f"- {line}" for line in context_lines)
            + "\nKeep this context in mind for all answers and follow-ups. Tailor your recommendations specifically to this career track and academic timeline."
        )

    instruction = SYSTEM_INSTRUCTION + role_context
    contents = sanitize_gemini_history(prompt, history)
    config = types.GenerateContentConfig(
        system_instruction=instruction,
        temperature=0.7,
        max_output_tokens=3500,  # Ample token budget for comprehensive, month-by-month roadmaps & blueprints
    )

    # Determine candidate model hierarchy, logging any models skipped due to active cooldown
    models_to_try: list[str] = []
    if preferred_model and preferred_model.strip():
        p = preferred_model.strip()
        if p in _unavailable_models:
            rem = _unavailable_models.remaining_cooldown(p)
            logger.warning(
                f"[Chatbot] Skipping preferred model '{p}' due to active cooldown cache (remaining: {rem:.1f}s)."
            )
        else:
            models_to_try.append(p)

    configured_model = getattr(app_settings, "gemini_model", "gemini-3.8-flash").strip()
    if configured_model and configured_model not in models_to_try:
        if configured_model in _unavailable_models:
            rem = _unavailable_models.remaining_cooldown(configured_model)
            logger.warning(
                f"[Chatbot] Skipping configured model '{configured_model}' due to active cooldown cache (remaining: {rem:.1f}s)."
            )
        else:
            models_to_try.append(configured_model)

    for fallback in SUPPORTED_GEMINI_MODELS:
        if fallback not in models_to_try:
            if fallback in _unavailable_models:
                rem = _unavailable_models.remaining_cooldown(fallback)
                logger.warning(
                    f"[Chatbot] Skipping fallback model '{fallback}' due to active cooldown cache (remaining: {rem:.1f}s)."
                )
            else:
                models_to_try.append(fallback)

    # If all verified models were filtered out by cached errors, reset cache and try supported models
    if not models_to_try:
        logger.warning("[Chatbot] All candidate models were in cooldown cache. Resetting cache to retry hierarchy.")
        _unavailable_models.clear()
        models_to_try = list(SUPPORTED_GEMINI_MODELS)

    overall_start_time = time.time()
    last_error = None
    for idx, model_name in enumerate(models_to_try, 1):
        elapsed_overall = time.time() - overall_start_time
        remaining_budget = TOTAL_GEMINI_DEADLINE_SECONDS - elapsed_overall
        if remaining_budget < 3.0:
            logger.warning(
                f"[Chatbot] Gemini total request deadline reached ({elapsed_overall*1000:.0f}ms elapsed, "
                f"{remaining_budget*1000:.0f}ms remaining). Halting model attempts to prevent proxy timeout."
            )
            break

        model_budget = MODEL_TIMEOUT_BUDGETS.get(model_name, DEFAULT_MODEL_TIMEOUT)
        attempt_timeout = min(model_budget, remaining_budget)

        logger.info(
            f"[Chatbot] Gemini model attempt started: model='{model_name}' "
            f"(attempt {idx}/{len(models_to_try)}, timeout={attempt_timeout:.1f}s, total_elapsed={elapsed_overall*1000:.0f}ms)"
        )

        attempt_start_time = time.time()
        try:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

            if loop is not None:
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=config,
                    ),
                    timeout=attempt_timeout,
                )
            else:
                response = await client.aio.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )

            duration_ms = (time.time() - attempt_start_time) * 1000.0

            text_output = ""
            if response and hasattr(response, "text") and response.text:
                text_output = response.text.strip()
            elif response and hasattr(response, "candidates") and response.candidates:
                first_cand = response.candidates[0]
                if hasattr(first_cand, "content") and first_cand.content and hasattr(first_cand.content, "parts"):
                    parts_text = [p.text for p in first_cand.content.parts if hasattr(p, "text") and p.text]
                    text_output = " ".join(parts_text).strip()

            if text_output:
                clean_name = model_name.replace("gemini-", "").replace("-", " ").title()
                display_name = f"Gemini {clean_name}"
                logger.info(
                    f"[Chatbot] Gemini model successfully generated response: model='{model_name}', "
                    f"duration_ms={duration_ms:.1f}ms, output_chars={len(text_output)}"
                )
                return text_output, display_name

        except Exception as err:
            last_error = err
            duration_ms = (time.time() - attempt_start_time) * 1000.0
            if is_model_unavailable_error(err):
                # Distinguish permanent (404 / unsupported) from transient capacity (503 high demand spike)
                code = getattr(err, "code", None)
                msg = str(err).lower()
                is_perm = code == 404 or any(
                    needle in msg for needle in (
                        "not found",
                        "not_found",
                        "is not supported",
                        "unsupported model",
                        "unknown model",
                    )
                )
                if is_perm:
                    _unavailable_models.add_permanent(model_name)
                    logger.warning(
                        f"[Chatbot] Model '{model_name}' permanently unavailable ({type(err).__name__}: {code}) "
                        f"after {duration_ms:.1f}ms. Cached permanently. Switching to next fallback model..."
                    )
                else:
                    _unavailable_models.add_transient(model_name, ttl_seconds=120.0)
                    logger.warning(
                        f"[Chatbot] Model '{model_name}' temporarily unavailable (503 ServerError) "
                        f"after {duration_ms:.1f}ms. Cached with 120s cooldown. Switching to next fallback model..."
                    )
                continue
            elif is_auth_error(err):
                logger.warning(
                    f"[Chatbot] Gemini authentication failed on model '{model_name}' after {duration_ms:.1f}ms: {err}"
                )
                raise
            elif is_rate_limit_error(err):
                logger.warning(
                    f"[Chatbot] Gemini quota/rate limit reached on model '{model_name}' after {duration_ms:.1f}ms: {err}"
                )
                raise
            elif is_timeout_error(err):
                # Model timed out: cache with 120s cooldown so transient network/server delays do not disable the model permanently
                _unavailable_models.add_transient(model_name, ttl_seconds=120.0)
                logger.warning(
                    f"[Chatbot] Model '{model_name}' timed out ({type(err).__name__}) "
                    f"after {duration_ms:.1f}ms. Cached with 120s cooldown. Switching to next fallback model..."
                )
                continue
            else:
                logger.warning(
                    f"[Chatbot] Error querying Gemini model '{model_name}' after {duration_ms:.1f}ms: {type(err).__name__} - {err}"
                )
                raise

    total_elapsed_ms = (time.time() - overall_start_time) * 1000.0
    logger.warning(
        f"[Chatbot] All candidate Gemini models exhausted or failed after {total_elapsed_ms:.1f}ms. Last error: {last_error}"
    )
    raise RuntimeError(f"All candidate Gemini models failed: {last_error}")


def rule_based_career_advisor(
    query: str,
    history: List[ChatMessage] | str | None = None,
    context_role_id: str | None = None,
) -> Tuple[str, List[str]]:
    """Comprehensive, intelligent career intelligence engine providing in-depth roadmap and technical advisory.

    Supports both (query, history, context_role_id) and legacy (query, context_role_id) signatures.
    """
    # Normalize polymorphic signature
    chat_history: List[ChatMessage] = []
    active_role_id = context_role_id
    if isinstance(history, str):
        active_role_id = history
        chat_history = []
    elif isinstance(history, list):
        chat_history = history

    role_name, inferred_role_id, academic_level = infer_target_role(query, chat_history, active_role_id)
    q = (query or "").lower().strip()
    notice_prefix = "*(Pathify Offline Career Intelligence Engine — Offline Advisory Mode)*\n\n"

    # 1. Role Transition: Data Analyst to AI Engineer (or general switch to AI)
    if ("ai" in q or "artificial intelligence" in q or "machine learning" in q) and any(
        k in q for k in ("switch", "transition", "pivot", "change", "move")
    ):
        reply = (
            notice_prefix
            + "## Strategic Transition Blueprint: Moving from Data Analyst to AI Engineer\n\n"
            "Transitioning from Data Analytics to AI Engineering is a high-leverage move. You already possess strong data intuition, "
            "Python data manipulation skills, and business domain awareness. Here is how to strategically bridge the gap.\n\n"
            "### 1. Your Transferable Assets (What Carries Over)\n"
            "- **Python Fluency & Data Hygiene**: Handling tabular datasets, feature extraction, and exploratory analysis in Pandas/NumPy translates directly into ML data pipelines.\n"
            "- **SQL & Data Extraction**: Writing complex queries and aggregations gives you a massive advantage when building training datasets and feature stores.\n"
            "- **Analytical Intuition**: Knowing how metrics relate to business outcomes prevents you from building models that fail in production.\n\n"
            "### 2. The Knowledge Gap (What You Must Build)\n"
            "- **Mathematical Foundations**: Linear algebra (matrix dot products, tensor operations, eigenvalues), multivariable calculus (gradients, chain rule), and probability distributions.\n"
            "- **Deep Learning Frameworks**: Moving beyond Scikit-Learn to **PyTorch**—understanding tensor shapes, autograd, forward/backward passes, and custom dataset loaders.\n"
            "- **Modern GenAI Architecture**: Transformers (Self-Attention mechanism), Hugging Face ecosystem, Vector Databases (Chroma, Pinecone), and Retrieval-Augmented Generation (RAG).\n"
            "- **Production MLOps**: Packaging models into FastAPI endpoints, containerizing with Docker, and managing inference latency.\n\n"
            "### 3. High-Impact Transition Bridge Project\n"
            "**Project: Intelligent Churn Prediction Engine with LLM Agentic Explanation**\n"
            "- **Phase A (Analytics Foundation)**: Take an e-commerce or SaaS churn dataset. Train a gradient-boosted decision tree (XGBoost/LightGBM) to output churn probability scores.\n"
            "- **Phase B (AI Augmentation)**: Build an LLM-powered RAG pipeline using **LangChain/LlamaIndex** and a vector database. When a customer is flagged as high churn risk, the system dynamically retrieves customer usage history, passes it to the LLM, and generates an automated root-cause explanation with a tailored retention email for the account manager.\n"
            "- **Deployment**: Wrap the entire service in a **FastAPI** backend with Docker and deploy it to Render or AWS.\n\n"
            "### 4. 4-Phase Transition Timeline\n"
            "- **Month 1**: Core Math (Linear Algebra, Calculus) + Scikit-Learn Classical ML.\n"
            "- **Month 2**: PyTorch Deep Learning Fundamentals (Neural Networks, CNNs, Optimization).\n"
            "- **Month 3**: Modern GenAI & RAG (Transformers, Vector Embeddings, ChromaDB, LangChain).\n"
            "- **Month 4**: MLOps, Containerization (Docker, FastAPI), and Portfolio Capstone Deployment."
        )
        suggestions = [
            "What math and statistics should I learn for AI?",
            "What is a good transition project from Data Analyst to AI?",
            "What is RAG and why is it essential for modern GenAI?",
            "How do I learn PyTorch efficiently?",
        ]
        return reply, suggestions

    # 2. Comprehensive 6-Month Roadmap (Data Analyst for 2nd-Year CSE student or general roadmap)
    if any(k in q for k in ("roadmap", "6-month", "six month", "study plan", "curriculum", "learning path")):
        target_role = "Data Analyst" if role_name in ("Data Analyst", "General Tech Career") else role_name

        if target_role == "Data Analyst":
            reply = (
                notice_prefix
                + f"## Comprehensive 6-Month Data Analyst Career Roadmap (Tailored for {academic_level or 'Tech Students'})\n\n"
                "This rigorous, month-by-month curriculum is engineered to take you from foundational data literacy to an industry-ready Data Analyst "
                "with a standout GitHub portfolio, verified SQL mastery, and placement interview readiness.\n\n"
                "### Month 1: Advanced Spreadsheet Modeling & Business Acumen\n"
                "- **Primary Objective**: Master quantitative data modeling, data hygiene, and commercial business problem-solving.\n"
                "- **Skills & Technologies**: Advanced Excel / Google Sheets (`XLOOKUP`, `INDEX/MATCH`, Dynamic Arrays, Pivot Tables, Power Query ETL, Data Validation).\n"
                "- **Practical Exercises**: Clean a messy 50,000-row transaction dataset; build automated monthly reporting templates.\n"
                "- **Milestone Portfolio Project**: *Executive Financial & Sales Performance KPI Model* with automated scenario analysis.\n"
                "- **Tools & Resources**: Excel, Power Query, Chandoo, Maven Analytics datasets.\n\n"
                "### Month 2: Relational Databases & Advanced SQL Mastery\n"
                "- **Primary Objective**: Write production-grade analytical SQL queries for data warehousing and extraction.\n"
                "- **Skills & Technologies**: PostgreSQL, DDL/DML, Multi-table JOINs, CTEs (`WITH` clauses), Window Functions (`ROW_NUMBER`, `DENSE_RANK`, `LEAD`, `LAG`), Aggregations, Indexing.\n"
                "- **Practical Exercises**: Solve 50+ LeetCode Database Medium challenges; query rolling averages and month-over-month retention metrics.\n"
                "- **Milestone Portfolio Project**: *E-Commerce Customer Lifecycle & Revenue Intelligence Database*—PostgreSQL schema modeling 100k transactions with custom SQL analytics scripts.\n"
                "- **Tools & Resources**: PostgreSQL, DBeaver/pgAdmin, LeetCode Database.\n\n"
                "### Month 3: Python for Data Analysis (NumPy, Pandas & EDA)\n"
                "- **Primary Objective**: Automate data extraction, programmatic cleaning, and statistical exploratory data analysis.\n"
                "- **Skills & Technologies**: Python 3.11+, NumPy, Pandas (DataFrames, vectorization, handling missing data, `groupby`, `merge`), Matplotlib, Seaborn.\n"
                "- **Practical Exercises**: Ingest dirty CSV/JSON datasets, detect outliers via interquartile ranges, generate correlation matrices.\n"
                "- **Milestone Portfolio Project**: *Exploratory Data Analysis on Real-World Fintech / Healthcare Dataset* in Jupyter Notebook with clear business recommendations.\n"
                "- **Tools & Resources**: VS Code, JupyterLab, Pandas, Seaborn.\n\n"
                "### Month 4: Business Intelligence & Executive Dashboarding (Power BI / Tableau)\n"
                "- **Primary Objective**: Transform quantitative metrics into interactive, decision-grade dashboards for business stakeholders.\n"
                "- **Skills & Technologies**: Power BI (DAX measures, Star Schema data modeling, Power Query) OR Tableau (Calculated Fields, LOD Expressions, Parameter Actions).\n"
                "- **Practical Exercises**: Build a cross-filtered customer churn and sales pipeline dashboard with dynamic drill-downs.\n"
                "- **Milestone Portfolio Project**: *Interactive Enterprise SaaS Executive Dashboard* hosted on Power BI Service / Tableau Public.\n"
                "- **Tools & Resources**: Power BI Desktop / Tableau Public, Figma for UI wireframing.\n\n"
                "### Month 5: Applied Statistics & End-to-End Capstone Project\n"
                "- **Primary Objective**: Synthesize SQL, Python, and BI into a complete capstone project with statistical rigor.\n"
                "- **Skills & Technologies**: Hypothesis Testing (A/B testing, p-values, t-tests, Chi-square), Cohort Retention Analysis, Git/GitHub for version control, Markdown documentation.\n"
                "- **Practical Exercises**: Design an A/B test experiment measuring checkout conversion rates with statistical significance verification.\n"
                "- **Milestone Portfolio Project**: *End-to-End Customer Lifetime Value (CLV) & Churn Prediction System*—data extracted via SQL, cleaned and analyzed in Python, visualized in Power BI, and hosted on GitHub with comprehensive README.\n"
                "- **Tools & Resources**: Git, GitHub, Python, Power BI/Tableau, Kaggle.\n\n"
                "### Month 6: Interview Preparation, ATS Resume & Placement Strategy\n"
                "- **Primary Objective**: Ace technical screening rounds, build an ATS-optimized resume, and secure a high-tier Data Analyst internship/role.\n"
                "- **College Timeline Integration**: Align with semester breaks to target junior analyst internships. Leverage your CSE coursework (DBMS, Algorithms) during technical discussions.\n"
                "- **Technical Preparation**: Daily live SQL coding drills (Window functions, joins), Pandas data challenges, and business case walkthroughs.\n"
                "- **Behavioral & Communication**: STAR method stories covering technical hurdles, debugging under pressure, and teamwork.\n"
                "- **Resume & Portfolio**: 1-page ATS-formatted resume with quantifiable bullets; polished GitHub repositories with live demo links."
            )
            suggestions = [
                "Which three technologies should I learn first, and why?",
                "Why should SQL be learned first?",
                "Can you give me a practical SQL project?",
                "How should I prepare for campus placement and internship interviews?",
            ]
            return reply, suggestions

        elif target_role == "AI Engineer":
            reply = (
                notice_prefix
                + f"## Comprehensive 6-Month AI Engineer Career Roadmap (Tailored for {academic_level or 'Tech Students'})\n\n"
                "This rigorous curriculum takes you from core mathematical and algorithmic foundations to a production-ready AI Engineer "
                "proficient in deep learning, Transformers, and Retrieval-Augmented Generation (RAG).\n\n"
                "### Month 1: Python for Scientific Computing & Core Mathematics\n"
                "- **Primary Objective**: Master NumPy vectorization, linear algebra (tensors, matrix multiplication), and multivariable calculus.\n"
                "- **Skills & Technologies**: Python 3.11, NumPy, SciPy, Matplotlib, Linear Algebra, Probability & Statistics.\n"
                "- **Milestone Project**: Multi-variable regression and logistic classifier built from scratch with pure NumPy vectorization.\n\n"
                "### Month 2: Classical Machine Learning & Feature Engineering\n"
                "- **Primary Objective**: Train, evaluate, and tune production machine learning models.\n"
                "- **Skills & Technologies**: Scikit-Learn, Pandas, XGBoost, LightGBM, cross-validation, hyperparameter tuning.\n"
                "- **Milestone Project**: Customer churn predictor or credit risk scoring pipeline with complete feature importance analysis.\n\n"
                "### Month 3: Deep Learning with PyTorch\n"
                "- **Primary Objective**: Build, train, and optimize deep neural networks using PyTorch.\n"
                "- **Skills & Technologies**: PyTorch (`nn.Module`, `DataLoader`, autograd, optimizers), CNNs, ResNets, transfer learning.\n"
                "- **Milestone Project**: Medical imaging or defect detection classifier using transfer learning on ResNet/EfficientNet.\n\n"
                "### Month 4: Transformers, Modern GenAI & RAG Architecture\n"
                "- **Primary Objective**: Master attention mechanisms, Hugging Face transformers, and vector databases.\n"
                "- **Skills & Technologies**: Hugging Face Transformers, Tokenizers, Vector Databases (ChromaDB, Pinecone), LangChain/LlamaIndex.\n"
                "- **Milestone Project**: Enterprise Knowledge-Base RAG Assistant indexing technical PDF manuals with citation links.\n\n"
                "### Month 5: MLOps, Containerization & High-Throughput Serving\n"
                "- **Primary Objective**: Package models into production microservices with monitoring and low latency.\n"
                "- **Skills & Technologies**: FastAPI, Docker, ONNX Runtime, model quantization, streaming responses, Prometheus metrics.\n"
                "- **Milestone Project**: Containerized GenAI inference service deployed on cloud with Docker and rate limiting.\n\n"
                "### Month 6: Placement Strategy, LeetCode Patterns & System Design\n"
                "- **Primary Objective**: Clear FAANG/Tier-1 AI engineering technical and system design rounds.\n"
                "- **Skills & Technologies**: LeetCode DSA patterns, ML System Design (data pipelines, vector search scaling), STAR behavioral answers.\n"
                "- **Milestone Project**: Polished GitHub portfolio with live deployed demos, architecture diagrams, and benchmark metrics."
            )
            suggestions = [
                "What portfolio projects impress AI engineering recruiters?",
                "What is RAG and how do I build an enterprise RAG pipeline?",
                "How much math and statistics is needed for AI?",
                "How do I prepare for AI engineering interviews?",
            ]
            return reply, suggestions

        elif target_role == "Full-Stack Web Developer":
            reply = (
                notice_prefix
                + f"## Comprehensive 6-Month Full-Stack Developer Career Roadmap (Tailored for {academic_level or 'Tech Students'})\n\n"
                "A complete, full-stack curriculum from frontend interfaces to backend microservices, database modeling, and DevOps deployment.\n\n"
                "### Month 1: Modern JavaScript/TypeScript & Responsive UI\n"
                "- **Primary Objective**: Build responsive, accessible, pixel-perfect user interfaces.\n"
                "- **Skills & Technologies**: HTML5, Semantic Elements, Modern CSS (Flexbox, Grid, Tailwind CSS), ES6+ JavaScript, TypeScript.\n"
                "- **Milestone Project**: Responsive SaaS marketing landing page with interactive dark mode and clean component styling.\n\n"
                "### Month 2: Component Architecture & State Management with React\n"
                "- **Primary Objective**: Build complex single-page applications with performant state management.\n"
                "- **Skills & Technologies**: React 18/19, Custom Hooks, Context API, TanStack Query, React Hook Form, Zod validation.\n"
                "- **Milestone Project**: Interactive Kanban task management dashboard with drag-and-drop, filtering, and local storage.\n\n"
                "### Month 3: Robust Backend Engineering (FastAPI / Node.js)\n"
                "- **Primary Objective**: Design resilient, RESTful APIs with authentication and authorization.\n"
                "- **Skills & Technologies**: Python FastAPI or Node.js/Express, JWT authentication, bcrypt hashing, error middleware, Pydantic schemas.\n"
                "- **Milestone Project**: Multi-tenant RESTful API backend with role-based access control (RBAC) and comprehensive OpenAPI docs.\n\n"
                "### Month 4: Relational Database Modeling & Optimization (PostgreSQL)\n"
                "- **Primary Objective**: Model relational data schemas, write migrations, and optimize queries.\n"
                "- **Skills & Technologies**: PostgreSQL, SQLAlchemy / Prisma ORM, database migrations (Alembic), indexes, transactions, Redis caching.\n"
                "- **Milestone Project**: E-Commerce database backend supporting order processing, inventory locking, and concurrent transactions.\n\n"
                "### Month 5: Full-Stack Integration, Docker & Cloud Deployment\n"
                "- **Primary Objective**: Containerize full-stack applications and deploy to production.\n"
                "- **Skills & Technologies**: Docker, Docker Compose, Nginx reverse proxy, CI/CD with GitHub Actions, Render / AWS deployment.\n"
                "- **Milestone Project**: Production deployed collaborative SaaS platform with live domain and SSL certification.\n\n"
                "### Month 6: Placement Strategy, LeetCode Patterns & System Design\n"
                "- **Primary Objective**: Clear technical rounds, live coding, and frontend/backend system design interviews.\n"
                "- **Skills & Technologies**: DSA patterns (Arrays, Hash Tables, Two Pointers, Trees), System Design fundamentals, STAR behavioral method.\n"
                "- **Milestone Project**: High-performance portfolio site showcasing deployed projects, code repositories, and technical articles."
            )
            suggestions = [
                "What backend framework is best: FastAPI or Express?",
                "How do I learn React and state management effectively?",
                "What makes a Full-Stack portfolio project stand out?",
                "Relational vs NoSQL: When should I choose PostgreSQL?",
            ]
            return reply, suggestions

    # 3. Technology Sequencing: "Which three technologies should I learn first, and why?"
    if re.search(r"\b(three|3)\s+technolog(ies|y)\b", q) or ("technologies" in q and "first" in q) or (
        "which" in q and "learn" in q and ("first" in q or "start" in q)
    ):
        if role_name == "Data Analyst" or "data" in q or "analyst" in q or "sql" in q:
            reply = (
                notice_prefix
                + "## The First Three Technologies to Learn for a Data Analyst (In Strict Sequence)\n\n"
                "To build a strong foundation without cognitive overload, you must master these three technologies in this exact chronological order:\n\n"
                "### 1. Priority 1: SQL (Structured Query Language)\n"
                "- **Why Learn First**: SQL is the universal bedrock of the data industry. Over 90% of enterprise data lives in relational databases (PostgreSQL, Snowflake, BigQuery). Before you can analyze data, you must be able to extract, filter, join, and aggregate it. SQL teaches you set-based relational thinking and delivers immediate, tangible feedback.\n"
                "- **Core Sub-Topics to Master**: Multi-table JOINs (INNER, LEFT, FULL, CROSS), Common Table Expressions (CTEs), Window Functions (`ROW_NUMBER()`, `DENSE_RANK()`, `LEAD()`, `LAG()`, rolling sums), Aggregation with `GROUP BY` and `HAVING`, and Query Optimization.\n"
                "- **Hands-on Mini-Project**: *E-Commerce Sales Query Engine*—write SQL queries on a relational schema to compute customer lifetime value, monthly repeat order rates, and top-selling product categories.\n\n"
                "### 2. Priority 2: Python (with Pandas & NumPy)\n"
                "- **Why Learn Second**: Once you can extract data using SQL, you need a powerful programming language for advanced data manipulation, cleaning messy records, handling missing values, and automating repetitive analysis that SQL cannot easily perform.\n"
                "- **Core Sub-Topics to Master**: Pandas Series & DataFrames, data ingestion (CSV, JSON, SQL connections), handling nulls and outliers, `groupby` and `agg` methods, lambda transformations, datetime manipulation, and basic visualization with Seaborn/Matplotlib.\n"
                "- **Hands-on Mini-Project**: *Automated Customer Churn & Survey Data Cleaner*—a Jupyter notebook script that ingests raw messy CSV files, imputes missing records, computes statistical correlations, and exports clean executive-ready tables.\n\n"
                "### 3. Priority 3: Business Intelligence Tool (Power BI or Tableau)\n"
                "- **Why Learn Third**: SQL extracts the data, Python cleans and analyzes it, but business stakeholders and non-technical executives make multi-million-dollar decisions from interactive visual dashboards. BI tools bridge the gap between technical code and business strategy.\n"
                "- **Core Sub-Topics to Master**: Relational data modeling (Star Schemas), DAX calculated measures (`CALCULATE()`, `FILTER()`, `SUMX()`) or Tableau LOD expressions, interactive cross-filtering, KPI cards, and dashboard UI layout design.\n"
                "- **Hands-on Mini-Project**: *Executive Revenue & Profitability Dashboard*—an interactive 3-page dashboard tracking sales performance, regional profitability, and customer retention metrics with automated filters and drill-downs."
            )
            suggestions = [
                "Why should SQL be learned first?",
                "Can you give me a practical SQL project to build my portfolio?",
                "How do I balance learning Python and SQL together?",
                "How should I prepare for technical interviews?",
            ]
            return reply, suggestions

        elif role_name == "AI Engineer" or "ai" in q:
            reply = (
                notice_prefix
                + "## The First Three Technologies to Learn for an AI Engineer (In Strict Sequence)\n\n"
                "To build deep engineering competency in Artificial Intelligence, master these three technologies in chronological order:\n\n"
                "### 1. Priority 1: Python (Scientific Computing & OOP)\n"
                "- **Why Learn First**: Python is the lingua franca of AI research and engineering. You must master object-oriented programming, data structures, and the scientific stack (NumPy vectorization, matrix mathematics) before touching neural networks.\n"
                "- **Core Sub-Topics**: Vectorized operations, broadcasting, memory management, decorators, generators, and typing.\n"
                "- **Mini-Project**: Build a multi-variable linear regression model from scratch using only raw Python and NumPy.\n\n"
                "### 2. Priority 2: PyTorch (Deep Learning & Tensors)\n"
                "- **Why Learn Second**: PyTorch is the industry-standard deep learning framework. It provides direct control over computational graphs, automatic differentiation (`autograd`), and GPU acceleration.\n"
                "- **Core Sub-Topics**: Tensor manipulations, `nn.Module` classes, custom datasets & DataLoaders, forward/backward loops, loss functions, and learning rate schedulers.\n"
                "- **Mini-Project**: Train a custom Convolutional Neural Network (CNN) or Transformer encoder on a vision or text classification benchmark.\n\n"
                "### 3. Priority 3: Vector Databases & RAG Frameworks (Chroma/Pinecone & LangChain/LlamaIndex)\n"
                "- **Why Learn Third**: Modern GenAI engineering revolves around grounding Large Language Models on proprietary data. Vector stores and embedding pipelines form the backend of enterprise GenAI.\n"
                "- **Core Sub-Topics**: Dense vector embeddings, cosine similarity search, chunking strategies, metadata filtering, and semantic re-ranking.\n"
                "- **Mini-Project**: Build an enterprise documentation question-answering assistant that indexes PDF manuals and provides sourced, cited answers."
            )
            suggestions = [
                "What math and statistics should I learn for AI?",
                "What is RAG and why is it essential for modern GenAI?",
                "How do I learn PyTorch efficiently?",
                "How do I prepare for AI engineering interviews?",
            ]
            return reply, suggestions

        elif role_name == "Full-Stack Web Developer" or "full-stack" in q or "full stack" in q or "web" in q:
            reply = (
                notice_prefix
                + "## The First Three Technologies to Learn for a Full-Stack Developer (In Strict Sequence)\n\n"
                "To build scalable end-to-end web applications, master these three technologies in chronological order:\n\n"
                "### 1. Priority 1: Modern JavaScript & TypeScript (ES6+, DOM, Asynchronous Programming)\n"
                "- **Why Learn First**: JavaScript is the runtime foundation of the web, and TypeScript brings static type-safety. You must master closures, promises, async/await, array transformations, and DOM events before learning any framework.\n"
                "- **Core Sub-Topics**: Promises/Async-Await, Fetch API, Array methods (`map`, `filter`, `reduce`), TypeScript interfaces, generics, and DOM manipulation.\n"
                "- **Mini-Project**: Build an interactive responsive Kanban dashboard with local storage persistence using pure TypeScript.\n\n"
                "### 2. Priority 2: React.js (Component Architecture & Modern State Management)\n"
                "- **Why Learn Second**: React is the industry's most widely adopted frontend library. It teaches declarative component-based UI design and dynamic data rendering.\n"
                "- **Core Sub-Topics**: JSX, Hooks (`useState`, `useEffect`, `useCallback`, `useMemo`), custom hooks, Context API, and form handling.\n"
                "- **Mini-Project**: Build a multi-page e-commerce catalog with search filters, shopping cart state, and dark mode toggling.\n\n"
                "### 3. Priority 3: Backend Framework & Database (FastAPI or Node.js with PostgreSQL)\n"
                "- **Why Learn Third**: A complete developer must know how to build secure APIs, manage persistent databases, and handle authentication.\n"
                "- **Core Sub-Topics**: RESTful routing, JWT authentication, ORM data modeling (SQLAlchemy/Prisma), database migrations, and CORS.\n"
                "- **Mini-Project**: Build a production-grade CRUD API with JWT authentication, PostgreSQL migrations, and OpenAPI documentation."
            )
            suggestions = [
                "What backend framework is best: FastAPI or Express?",
                "How do I learn React efficiently?",
                "What makes a Full-Stack portfolio project stand out?",
                "SQL vs NoSQL: When should I choose PostgreSQL?",
            ]
            return reply, suggestions

    # 3. "Why should SQL be learned first?"
    if "sql" in q and ("why" in q or "reason" in q) and ("first" in q or "start" in q or "learn" in q):
        reply = (
            notice_prefix
            + "## Why SQL Should Be Learned First (Architectural & Industry Rationale)\n\n"
            "SQL (Structured Query Language) is not just a programming skill—it is the foundational entry point into all data engineering and analytics. "
            "Here is why SQL must come before Python, BI tools, or machine learning:\n\n"
            "### 1. Data Gravity & Enterprise Reality\n"
            "Over 90% of all transactional business data in modern companies resides in relational databases or data warehouses (PostgreSQL, MySQL, Snowflake, BigQuery, Amazon Redshift). "
            "You cannot analyze, model, or visualize data if you cannot query it where it lives. SQL is the only language that natively speaks to these systems.\n\n"
            "### 2. Declarative Thinking vs. Procedural Loops\n"
            "Unlike Python where you write imperative step-by-step instructions (loops, conditionals), SQL is **declarative**: you specify *WHAT* data you need, and the database query optimizer figures out *HOW* to retrieve it. "
            "Learning declarative set-based logic first forces you to understand data relationships, joins, and aggregations without getting bogged down by syntax nuances or memory management.\n\n"
            "### 3. Immediate Feedback & Tight Learning Loop\n"
            "When you run a SQL query, you see the output table in milliseconds. If your join condition or aggregation is wrong, you see the duplicated rows or missing numbers immediately. "
            "This rapid, visual feedback loop builds analytical intuition and confidence faster than debugging complex Python scripts.\n\n"
            "### 4. The Ultimate Hiring Gatekeeper\n"
            "In tech hiring (both campus placements and off-campus roles), almost 100% of initial technical screening rounds for Data Analysts, BI Engineers, and Analytics Engineers feature live SQL coding challenges. "
            "If you cannot solve multi-table join and window function problems live in 30 minutes, you will not advance to the Python or behavioral rounds."
        )
        suggestions = [
            "Can you give me a practical SQL project to build my portfolio?",
            "What are the most tested SQL query patterns in interviews?",
            "Which three technologies should I learn after SQL?",
            "How do I connect SQL queries to Power BI dashboards?",
        ]
        return reply, suggestions

    # 4. Practical SQL Project
    if "sql" in q and "project" in q:
        reply = (
            notice_prefix
            + "## Production-Grade SQL Portfolio Project Blueprint\n\n"
            "**Project Title**: *E-Commerce Customer Lifecycle & Revenue Intelligence Platform*\n\n"
            "This project proves to hiring managers that you can model relational databases, optimize complex queries, and solve core business problems using advanced SQL.\n\n"
            "### 1. Relational Database Schema Design (PostgreSQL / MySQL)\n"
            "Create a database with 5 interconnected tables:\n"
            "- `users` (`user_id`, `signup_date`, `country`, `acquisition_channel`)\n"
            "- `products` (`product_id`, `category`, `cost_price`, `list_price`)\n"
            "- `orders` (`order_id`, `user_id`, `order_date`, `status`, `total_amount`)\n"
            "- `order_items` (`item_id`, `order_id`, `product_id`, `quantity`, `unit_price`)\n"
            "- `payments` (`payment_id`, `order_id`, `payment_method`, `payment_status`)\n\n"
            "### 2. Core SQL Modules to Implement\n\n"
            "#### Module 1: Customer RFM (Recency, Frequency, Monetary) Segmentation\n"
            "- Use Common Table Expressions (CTEs) and `NTILE(5)` window functions to score each customer on how recently they purchased, how often they buy, and total revenue generated.\n"
            "- Segment customers into categories: *Champions*, *Loyal Customers*, *At-Risk*, and *Lost*.\n\n"
            "#### Module 2: Month-over-Month (MoM) Growth & Rolling Metrics\n"
            "- Calculate total monthly revenue, absolute MoM growth, and percentage growth.\n"
            "- Implement rolling 7-day and 30-day moving averages using:\n"
            "  `AVG(total_amount) OVER (ORDER BY order_date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)`\n\n"
            "#### Module 3: Cohort Retention Analysis\n"
            "- Track users by their signup month and compute repurchase rates over months 1, 2, 3, and 6.\n"
            "- Isolate retention drops across specific acquisition channels.\n\n"
            "#### Module 4: High-Value Basket & Margin Analysis\n"
            "- Identify top product pairings frequently bought together using self-joins on `order_items`.\n"
            "- Calculate gross margin percentage per product category.\n\n"
            "### 3. Deliverables for Your GitHub Portfolio\n"
            "- `schema.sql`: Clean DDL statements with primary/foreign key constraints and indexes.\n"
            "- `seed_data.sql`: Synthetic data generator or loaded 50k-row realistic transactional dataset.\n"
            "- `analytical_queries.sql`: Documented SQL queries with performance explanations (`EXPLAIN ANALYZE`).\n"
            "- `README.md`: Architectural ER-diagram, business problem statement, and executive takeaways."
        )
        suggestions = [
            "How should I document this SQL project on GitHub?",
            "How do I write CTEs and Window Functions for this project?",
            "How should I prepare for Data Analyst interviews?",
            "How do I switch from Data Analyst to AI Engineer?",
        ]
        return reply, suggestions

    # 5. Interview Preparation
    if any(k in q for k in ("interview", "prep", "hired", "placement", "campus")):
        student_context = ""
        if academic_level:
            student_context = (
                f"\n\n### Special Placement Strategy for {academic_level}\n"
                "- **Timeline**: Spend the semester building 2 polished portfolio projects; target summer internship hiring 3-4 months before finals.\n"
                "- **Campus Placement Advantage**: Pair your core Computer Science coursework (DBMS, Data Structures, Operating Systems) with practical SQL and BI tooling. Campus recruiters value students who understand both the theoretical underlying indices (B-Trees) and analytical query execution."
            )

        reply = (
            notice_prefix
            + "## 4-Pillar Technical & Behavioral Interview Preparation Framework\n\n"
            "To successfully clear technical screenings and land a high-tier Data Analyst role, prepare across four core pillars:\n\n"
            "### Pillar 1: Live Coding & SQL Assessments (40% of Evaluation)\n"
            "- **Daily Practice**: Solve 2-3 LeetCode Database Medium problems every day for 30 days.\n"
            "- **High-Yield SQL Concepts**: Multi-table joins (handling NULLs in LEFT JOINs), CTEs, Window Functions (`DENSE_RANK`, `ROW_NUMBER`, `LEAD`, `LAG`), self-joins, and aggregation with `HAVING`.\n"
            "- **Edge Case Handling**: Always state your assumptions aloud—ask about NULL handling, duplicate customer IDs, timezone discrepancies, and refund cancellations.\n\n"
            "### Pillar 2: Business Case & Product Metrics (25% of Evaluation)\n"
            "- **Root Cause Analysis Framework**: Be ready for questions like *'Our checkout conversion dropped by 12% last week. How would you investigate?'*\n"
            "- **Framework to Follow**: Check data pipeline integrity first -> Segment by dimensions (browser, country, device, user type) -> Check external factors (holidays, competitors) -> Formulate testable hypotheses.\n\n"
            "### Pillar 3: Portfolio Defense & Technical Walkthrough (20% of Evaluation)\n"
            "- Be prepared to walk through your GitHub projects line-by-line.\n"
            "- Explain architectural decisions: *Why did you choose PostgreSQL over MongoDB? How did you clean missing data in Pandas? What trade-offs were made?*\n\n"
            "### Pillar 4: Behavioral Interviews via STAR Method (15% of Evaluation)\n"
            "- Prepare 4 versatile stories using **STAR** (Situation, Task, Action, Result):\n"
            "  1. A time you found an unexpected insight in data that altered project direction.\n"
            "  2. A time you debugged a difficult data discrepancy under tight deadlines.\n"
            "  3. A time you communicated complex technical findings to a non-technical stakeholder.\n"
            "  4. A time you resolved a technical disagreement in a team project."
            + student_context
        )
        suggestions = [
            "How do I use the STAR method for behavioral questions?",
            "What live coding SQL questions are asked most frequently?",
            "Can you give me a practical SQL project to build my portfolio?",
            "How do I switch from Data Analyst to AI Engineer?",
        ]
        return reply, suggestions

    # 7. Greetings & Introductions
    if re.search(r"\b(hello|hi|hey|greetings|start|who are you|what is pathify)\b", q):
        reply = (
            notice_prefix
            + "👋 **Hello! I'm your Pathify-AI Principal Career Mentor.**\n\n"
            "I provide structured, production-grade career roadmaps, technical interview preparation, and skill-gap advisory for:\n"
            "- **Data Analysts**: SQL mastery, Python data engineering, Power BI/Tableau dashboards, and business metrics.\n"
            "- **AI Engineers**: PyTorch deep learning, modern GenAI, RAG pipelines, and vector databases.\n"
            "- **Full-Stack Developers**: Modern React, FastAPI/Node.js, PostgreSQL, and scalable architecture.\n\n"
            "What role or technical question are you tackling today?"
        )
        suggestions = [
            "I want to become a Data Analyst. Give me a 6-month roadmap",
            "Which three technologies should I learn first, and why?",
            "Tell me about the AI Engineer career path",
            "How do I prepare for tech coding interviews?",
        ]
        return reply, suggestions

    # 8. AI Engineer Career Guide
    if "ai" in q or "artificial intelligence" in q or "machine learning" in q or "deep learning" in q:
        reply = (
            notice_prefix
            + "## AI Engineer Career Path & Technical Roadmap\n\n"
            "An **AI Engineer** designs, fine-tunes, and deploys intelligent models and agents into production environments.\n\n"
            "### Recommended 4-Phase Roadmap:\n"
            "1. **Core Foundations**: Python (NumPy, vectorization), Linear Algebra, and Calculus basics.\n"
            "2. **Classical Machine Learning**: Scikit-Learn (Classification, Regression, Cross-validation, Hyperparameter tuning).\n"
            "3. **Deep Learning & Transformers**: PyTorch, neural architectures (CNNs, Attention, Transformers), and Hugging Face.\n"
            "4. **Modern GenAI & MLOps**: Vector databases (Chroma, Pinecone), Retrieval-Augmented Generation (RAG), and serving models via **FastAPI** & **Docker**.\n\n"
            "💡 **Standout Portfolio Project Idea**: Build an enterprise knowledge-base search engine using RAG that indexes PDF documentation and provides sourced answers with citation links."
        )
        suggestions = [
            "What projects should an AI Engineer build?",
            "What is RAG and why is it important?",
            "How do I switch from Data Analyst to AI?",
            "What math is required for AI?",
        ]
        return reply, suggestions

    # 9. Full-Stack Developer Queries
    if "full-stack" in q or "full stack" in q or "frontend" in q or "backend" in q or "react" in q or "web dev" in q:
        reply = (
            notice_prefix
            + "## Full-Stack Developer Career Path & Technical Stack\n\n"
            "A **Full-Stack Developer** bridges intuitive client-side user experience with resilient backend infrastructure and database modeling.\n\n"
            "### Recommended Modern Tech Stack:\n"
            "- **Frontend**: Modern TypeScript, React (Hooks, Context, State), Tailwind CSS, and Next.js.\n"
            "- **Backend**: Python + FastAPI or Node.js + Express.js with clean RESTful API design.\n"
            "- **Databases**: PostgreSQL (Relational) with SQLAlchemy / Prisma ORM and Redis for caching.\n"
            "- **DevOps & Tooling**: Git & GitHub, Docker containers, and CI/CD pipelines.\n\n"
            "💡 **Standout Portfolio Project Idea**: Build a collaborative SaaS application with user authentication, database migrations, and responsive UI."
        )
        suggestions = [
            "What backend framework is best: FastAPI or Express?",
            "How do I learn React efficiently?",
            "What makes a Full-Stack portfolio project stand out?",
            "SQL vs NoSQL: When should I use which?",
        ]
        return reply, suggestions

    # Default Contextual Fallback
    target_role_label = role_name if role_name != "General Tech Career" else "Tech Careers"
    reply = (
        notice_prefix
        + f"## Guidance for: *\"{query}\"*\n\n"
        f"Here are key recommendations from the Pathify-AI Career Intelligence Engine for **{target_role_label}**:\n\n"
        "1. **Anchor on Concrete Milestones**: Break your learning into 30-day sprints with a tangible portfolio project at the end of each sprint.\n"
        "2. **Build Proof of Competency**: Recruiters prioritize deployed code and GitHub repositories with clear documentation over course completion certificates.\n"
        "3. **Focus on Core Foundations**: Master the foundational languages (SQL for data, Python for AI, TypeScript/React for web) before chasing peripheral libraries.\n\n"
        "Ask me for a specific month-by-month roadmap, technology comparison, project blueprint, or interview preparation plan!"
    )
    suggestions = generate_followup_suggestions(query, inferred_role_id or context_role_id)
    return reply, suggestions


async def process_chat_message(
    message: str, history: List[ChatMessage], context_role_id: str | None = None
) -> ChatResponse:
    """Processes user chat message with real Gemini AI or rule-based expert mode."""
    req_start_time = time.time()
    gemini_key = get_api_key("GEMINI_API_KEY")
    if gemini_key:
        try:
            reply_text, model_display_name = await ask_gemini(
                api_key=gemini_key,
                prompt=message,
                history=history,
                context_role_id=context_role_id,
            )
            duration_ms = (time.time() - req_start_time) * 1000.0
            logger.info(
                f"[Chatbot] Completed chat response: mode='ai_model', modelName='{model_display_name}', "
                f"duration_ms={duration_ms:.1f}ms"
            )
            followups = generate_followup_suggestions(message, context_role_id)
            return ChatResponse(
                reply=reply_text,
                suggestedQuestions=followups,
                mode="ai_model",
                modelName=model_display_name,
            )
        except Exception as err:
            duration_ms = (time.time() - req_start_time) * 1000.0
            logger.warning(
                f"[Chatbot] Gemini API invocation failed ({type(err).__name__}) after {duration_ms:.1f}ms. "
                f"All models failed. Activating Expert Rules Engine."
            )
            fallback_reply, fallback_suggestions = rule_based_career_advisor(message, history, context_role_id)

            if is_auth_error(err):
                friendly_notice = (
                    "*(Note: Google Gemini API key is invalid or unauthorized. Providing response via Pathify Career Advisor.)*\n\n"
                )
                model_label = "Pathify Career Advisor (Auth Error)"
            elif is_rate_limit_error(err):
                friendly_notice = (
                    "*(Note: Google Gemini rate limit or quota reached. Providing response via Pathify Career Advisor.)*\n\n"
                )
                model_label = "Pathify Career Advisor (Rate Limited)"
            elif is_timeout_error(err):
                friendly_notice = (
                    "*(Note: Google Gemini request timed out. Providing response via Pathify Career Advisor.)*\n\n"
                )
                model_label = "Pathify Career Advisor (Timed Out)"
            else:
                friendly_notice = (
                    "*(Note: Google Gemini is temporarily unavailable. Providing response via Pathify Career Advisor.)*\n\n"
                )
                model_label = "Pathify Career Advisor (Gemini Offline)"

            clean_fallback = fallback_reply.replace(
                "*(Pathify Offline Career Intelligence Engine — Offline Advisory Mode)*\n\n", ""
            )

            logger.info(
                f"[Chatbot] Completed chat response: mode='expert_rules', modelName='{model_label}', "
                f"duration_ms={duration_ms:.1f}ms"
            )

            return ChatResponse(
                reply=friendly_notice + clean_fallback,
                suggestedQuestions=fallback_suggestions,
                mode="expert_rules",
                modelName=model_label,
            )

    duration_ms = (time.time() - req_start_time) * 1000.0
    reply, suggestions = rule_based_career_advisor(message, history, context_role_id)
    logger.info(
        f"[Chatbot] Completed chat response: mode='expert_rules', "
        f"modelName='Pathify Career Intelligence Engine (Expert Mode)', duration_ms={duration_ms:.1f}ms"
    )
    return ChatResponse(
        reply=reply,
        suggestedQuestions=suggestions,
        mode="expert_rules",
        modelName="Pathify Career Intelligence Engine (Expert Mode)",
    )
