"""Optional local CPU FinBERT sentiment preview for HoldingsIQ public demo.

Preserves Preetham Fernandes's News & FinBERT sentiment contribution while honoring model
licensing and CPU-only deployment constraints:

- Model: ProsusAI/finbert (Hugging Face weights licensed under CC-BY-NC-SA-4.0 —
  non-commercial, share-alike, attribution required; GitHub training scripts are Apache-2.0).
- Permitted for a strictly non-commercial portfolio demonstration with attribution when
  HOLDINGSIQ_ENABLE_FINBERT=1 and CPU `transformers` + `torch` are installed.
- Never requires a cloud GPU. Never silently downloads weights unless explicitly enabled.
- Explicitly tags every result as either 'live_finbert_cpu' or 'mock_example' so actual
  model inference is never confused with illustrative sample outputs.
"""
import importlib.util
import logging
import time

from config.demo_mode import is_finbert_enabled
from config.news import FINBERT_MODEL
from src.data_sources.sentiment import sentiment_from_probabilities

logger = logging.getLogger(__name__)

FINBERT_LICENSE = "CC-BY-NC-SA-4.0 (Non-Commercial, ShareAlike)"
FINBERT_ATTRIBUTION = (
    f"Model: `{FINBERT_MODEL}` ({FINBERT_LICENSE}) · "
    "News & sentiment pipeline by **Preetham Fernandes**."
)

_pipeline_cache = None
_load_failed = False


def finbert_runtime_available():
    """True if HOLDINGSIQ_ENABLE_FINBERT=1 and CPU transformers + torch are installed."""
    if not is_finbert_enabled():
        return False
    return (
        importlib.util.find_spec("transformers") is not None
        and importlib.util.find_spec("torch") is not None
    )


def _load_cpu_pipeline():
    global _pipeline_cache, _load_failed
    if _pipeline_cache is not None:
        return _pipeline_cache
    if _load_failed or not finbert_runtime_available():
        return None
    try:
        from transformers import pipeline
        _pipeline_cache = pipeline(
            "text-classification",
            model=FINBERT_MODEL,
            top_k=None,
            truncation=True,
            max_length=512,
            device=-1,   # explicit CPU inference (no GPU required)
        )
        return _pipeline_cache
    except Exception as exc:
        _load_failed = True
        logger.warning("Local CPU FinBERT could not load: %s: %s", type(exc).__name__, exc)
        return None


def score_headlines_cpu(titles):
    """Score a list of headlines on CPU with ProsusAI/finbert.

    Returns (results, latency_ms) where each item is
    {"title", "label", "score", "source_mode": "live_finbert_cpu"}, or (None, None)
    if FinBERT is disabled or unavailable.
    """
    clean_titles = [str(t).strip() for t in (titles or []) if str(t or "").strip()]
    if not clean_titles:
        return [], 0.0
    model = _load_cpu_pipeline()
    if model is None:
        return None, None
    t0 = time.perf_counter()
    try:
        raw_outputs = model(clean_titles)
    except Exception as exc:
        logger.warning("Local CPU FinBERT inference failed: %s: %s", type(exc).__name__, exc)
        return None, None
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    scored = []
    for title, rows in zip(clean_titles, raw_outputs):
        parsed = sentiment_from_probabilities(rows)
        if parsed is not None:
            scored.append({
                "title": title,
                "label": parsed["label"],
                "score": parsed["score"],
                "source_mode": "live_finbert_cpu",
            })
    return scored, elapsed_ms
