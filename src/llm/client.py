"""Gemini client (Person B). The SDK, model and timeout are defined only here.

Failures return None and are logged. Nothing raises. The key is never logged or shown.
When Gemini is busy (503 "high demand") or the free-tier limit is hit (429), the call is
tried once more after a short wait. last_failure() then tells the page whether to say
"busy, try again in a minute" or "could not reach Gemini".

In public_demo mode (Phase 1B):
- Requires active session AI consent (no external calls before acceptance or after withdrawal).
- Reads server-side GEMINI_API_KEY from environment only (never exposed to browser).
- Enforces input length & max_output_tokens limits.
- Enforces persistent SQLite per-session and global daily quotas atomically per attempt,
  including controlled retries (retry accounting).
"""
import logging
import os
import threading
import time
from pathlib import Path

from config.demo_mode import (
    ai_max_retries, is_ai_disabled, is_public_demo, max_input_chars, max_output_tokens)

try:
    from dotenv import dotenv_values
except ImportError:
    def dotenv_values(_path):
        return {}

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = ROOT / ".env"
KEY_NAME = "GEMINI_API_KEY"
MODEL_NAME = "gemini-3.5-flash-lite"
TIMEOUT_SECONDS = 30
BUSY_CODES = (429, 503)        # rate limit, model overloaded: worth one more try
RETRY_WAIT_SECONDS = 2

BUSY, FAILED = "busy", "failed"
CONSENT_REQUIRED = "consent_required"
SESSION_QUOTA = "session_quota"
DAILY_QUOTA = "daily_quota"
UNAVAILABLE = "unavailable"

_last = threading.local()      # one Streamlit session runs in one thread


def _get_key():
    """The key from .env (local mode) or server environment variable, else None."""
    if is_public_demo():
        key = os.environ.get(KEY_NAME) or ""
    else:
        key = dotenv_values(ENV_PATH).get(KEY_NAME) or os.environ.get(KEY_NAME) or ""
    key = key.strip().strip("\"'").strip()
    return key or None


def gemini_key_present():
    """True if a non-empty key is configured (and AI is not disabled via emergency kill switch)."""
    if is_public_demo():
        if is_ai_disabled():
            return False
        return _get_key() is not None and genai is not None and types is not None
    return _get_key() is not None


def _config(system, json_output, temperature, output_tokens=None):
    """Generation settings, or None to call Gemini with its defaults (as before)."""
    if system is None and not json_output and temperature is None and output_tokens is None:
        return None
    kwargs = {
        "system_instruction": system,
        "temperature": temperature,
        "response_mime_type": "application/json" if json_output else None,
    }
    if output_tokens is not None:
        kwargs["max_output_tokens"] = output_tokens
    return types.GenerateContentConfig(**kwargs)


def last_failure():
    """Why the last call_gemini in this session returned None, or None if it succeeded."""
    return getattr(_last, "failure", None)


def last_request_id():
    """Persistent request row ID of the last public-demo AI call (if any)."""
    return getattr(_last, "request_id", None)


def forget_failure():
    """Clear last_failure() before a feature that may not call Gemini."""
    _last.failure = None
    _last.request_id = None


def mark_validation_rejected():
    """Mark the last public-demo Gemini response as rejected by Python safeguards."""
    req_id = last_request_id()
    if req_id is not None and is_public_demo():
        from src.demo.telemetry_store import finalize_ai_slot
        finalize_ai_slot(req_id, "validation_rejected")


def is_busy(exc):
    """True for Gemini's 503 (high demand) and 429 (rate limit) errors."""
    code = getattr(exc, "code", None)
    if code in BUSY_CODES:
        return True
    text = str(exc)
    return any(word in text for word in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED"))


def _infer_feature(system):
    text = system or ""
    if "what_changed" in text:
        return "explain_breach"
    if '"rules"' in text:
        return "thesis_to_rules"
    return "ai_request"


def _generate(key, prompt, system, json_output, temperature, output_tokens=None):
    """One request to Gemini; returns the reply text (may be empty). Raises on failure."""
    if genai is None or types is None:
        raise RuntimeError("google-genai is not installed")
    options = types.HttpOptions(timeout=TIMEOUT_SECONDS * 1000)
    with genai.Client(api_key=key, http_options=options) as client:
        config = _config(system, json_output, temperature, output_tokens=output_tokens)
        if config is None:
            response = client.models.generate_content(model=MODEL_NAME, contents=prompt)
        else:
            response = client.models.generate_content(model=MODEL_NAME, contents=prompt,
                                                      config=config)
    return response.text


def _call_gemini_public_demo(prompt, system, json_output, temperature):
    """Consent-gated, quota-enforced, token-limited Gemini call for public demo mode."""
    from src.demo.consent import ensure_session_identity, has_ai_consent
    from src.demo.telemetry_store import finalize_ai_slot, reserve_ai_slot

    if not has_ai_consent():
        _last.failure = CONSENT_REQUIRED
        logger.info("Gemini call blocked: active session AI consent is required.")
        return None
    if is_ai_disabled():
        _last.failure = UNAVAILABLE
        logger.info("Gemini call blocked: emergency AI disable switch is active.")
        return None
    if genai is None or types is None:
        _last.failure = UNAVAILABLE
        logger.warning("Gemini call skipped: google-genai SDK is not installed.")
        return None
    key = _get_key()
    if key is None:
        _last.failure = UNAVAILABLE
        logger.warning("Gemini call skipped: server-side %s is not configured.", KEY_NAME)
        return None
    if not isinstance(prompt, str) or not prompt.strip():
        _last.failure = FAILED
        logger.error("Gemini call skipped: the prompt is empty.")
        return None

    limit_chars = max_input_chars()
    bounded_prompt = prompt.strip()[:limit_chars]
    out_tokens = max_output_tokens()
    total_attempts = 1 + ai_max_retries()
    feature = _infer_feature(system)
    visitor_id, session_id = ensure_session_identity()

    text = None
    for attempt in range(1, total_attempts + 1):
        quota = reserve_ai_slot(
            visitor_id=visitor_id,
            session_id=session_id,
            feature=feature,
            input_chars=len(bounded_prompt) + len(system or ""),
            attempt_number=attempt,
            model_name=MODEL_NAME,
        )
        if not quota.allowed:
            _last.failure = (
                SESSION_QUOTA if quota.reason == "session_limit"
                else DAILY_QUOTA if quota.reason == "daily_limit"
                else UNAVAILABLE
            )
            logger.info("Gemini call denied by quota (%s): session=%d/%d day=%d/%d",
                        quota.reason, quota.session_used, quota.session_limit,
                        quota.daily_used, quota.daily_limit)
            return None

        _last.request_id = quota.request_id
        try:
            text = _generate(key, bounded_prompt, system, json_output, temperature,
                             output_tokens=out_tokens)
        except Exception as exc:
            busy = is_busy(exc)
            finalize_ai_slot(quota.request_id, "busy" if busy else "failed")
            logger.error("Gemini demo call failed (%s, attempt %d/%d): %s",
                         type(exc).__name__, attempt, total_attempts,
                         str(exc).replace(key, "***"))
            if busy and attempt < total_attempts:
                time.sleep(RETRY_WAIT_SECONDS)
                continue
            _last.failure = BUSY if busy else FAILED
            return None

        if not text or not text.strip():
            finalize_ai_slot(quota.request_id, "failed")
            logger.error("Gemini returned no text.")
            _last.failure = FAILED
            return None

        cleaned = text.strip()
        finalize_ai_slot(quota.request_id, "success", output_chars=len(cleaned))
        _last.failure = None
        return cleaned

    _last.failure = FAILED
    return None


def call_gemini(prompt, system=None, json_output=False, temperature=None):
    """Send one prompt to Gemini. Returns the reply text, or None on any failure.

    Optional: system (the system message: fixed instructions kept apart from the prompt),
    json_output (ask for a JSON reply) and temperature (0 for repeatable answers).
    Without them the call is exactly as before. A busy error is retried once."""
    _last.failure = FAILED
    _last.request_id = None
    if is_public_demo():
        return _call_gemini_public_demo(prompt, system, json_output, temperature)
    key = _get_key()
    if key is None:
        logger.error("Gemini call skipped: %s is not set in .env.", KEY_NAME)
        return None
    if not isinstance(prompt, str) or not prompt.strip():
        logger.error("Gemini call skipped: the prompt is empty.")
        return None
    for attempt in (1, 2):
        try:
            text = _generate(key, prompt, system, json_output, temperature)
            break
        except Exception as exc:
            busy = is_busy(exc)
            logger.error("Gemini call failed (%s, attempt %d): %s", type(exc).__name__,
                         attempt, str(exc).replace(key, "***"))
            if busy and attempt == 1:
                time.sleep(RETRY_WAIT_SECONDS)
                continue
            _last.failure = BUSY if busy else FAILED
            return None
    if not text or not text.strip():
        logger.error("Gemini returned no text.")
        return None
    _last.failure = None
    return text.strip()
