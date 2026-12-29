"""FinBERT sentiment of news headlines (Preetham Fernandes; CONTRACT section 8).

The model reads the title only. score = P(positive) - P(negative), from -1 to 1; label is the
most likely class.

In local coursework mode:
- Each headline is scored once and kept in data/cache/finbert_scores.json.
- The model loads lazily on the first uncached headline; failures retry after RETRY_SECONDS.

In public_demo mode (Phase 2B production CPU architecture):
- Uses the exact original ProsusAI/finbert model pinned to FINBERT_REVISION (CC-BY-NC-SA-4.0,
  non-commercial portfolio demo with attribution) on CPU only (device=-1, no GPU).
- Loads pre-baked artifacts from HOLDINGSIQ_FINBERT_LOCAL_DIR with local_files_only=True
  when present so Cloud Run never performs runtime downloads.
- Lazy singleton initialization (never loaded on app startup or Portfolio load).
- Bounded inference concurrency (MAX_CONCURRENT_INFERENCE = 2) and batched forward passes
  (BATCH_SIZE = 16) inside torch.inference_mode().
- Global read-only normalized-headline cache keyed by (FINBERT_REVISION, normalized_hash)
  in market_cache (24h TTL, bounded LRU, zero disk writes to data/cache/).
- Completely independent of Gemini AI consent; disabling Gemini never sends data externally.
- Graceful unavailable state: leaves sentiment=None (Not scored), never fabricates scores.
"""
import hashlib
import json
import logging
import math
import os
import threading
import time
from pathlib import Path

from config.demo_mode import is_finbert_enabled, is_public_demo
from config.news import (
    FINBERT_LOCAL_DIR_ENV, FINBERT_LOCAL_ONLY_ENV, FINBERT_MODEL, FINBERT_REVISION,
    MIN_SENTIMENT_ARTICLES)
from src.data_sources import market_cache
from src.storage.fallback_cache import FALLBACK_DIR

logger = logging.getLogger(__name__)

SCORES_FILE = FALLBACK_DIR / "finbert_scores.json"
LABELS = ("positive", "negative", "neutral")
RETRY_SECONDS = 300
BATCH_SIZE = 16
MAX_CONCURRENT_INFERENCE = 2

_lock = threading.Lock()
_infer_sem = threading.BoundedSemaphore(MAX_CONCURRENT_INFERENCE)
_pipeline = None
_failed_at = 0.0


def _normalised_title(title):
    return " ".join(str(title or "").split())


def _title_key(title):
    return hashlib.md5(_normalised_title(title).encode("utf-8")).hexdigest()


def _demo_cache_key(title):
    return f"{FINBERT_REVISION}:{_title_key(title)}"


def is_model_loaded():
    """True when the singleton FinBERT pipeline is currently initialized in memory."""
    return _pipeline is not None


def _reset_model_state():
    """Reset singleton pipeline and failure timestamp (for tests)."""
    global _pipeline, _failed_at
    with _lock:
        _pipeline = None
        _failed_at = 0.0


def _load_scores():
    try:
        data = json.loads(SCORES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_scores(scores):
    temp = SCORES_FILE.with_suffix(".tmp")
    try:
        SCORES_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(scores), encoding="utf-8")
        os.replace(temp, SCORES_FILE)
    except OSError as exc:
        logger.warning("Could not save the FinBERT scores: %s", exc)


def _local_model_path():
    raw = (os.environ.get(FINBERT_LOCAL_DIR_ENV) or "").strip()
    if raw and Path(raw).is_dir():
        return raw
    return None


def _local_only_flag():
    raw = (os.environ.get(FINBERT_LOCAL_ONLY_ENV) or "").strip().lower()
    if raw in ("1", "true", "yes"):
        return True
    if raw in ("0", "false", "no"):
        return False
    return _local_model_path() is not None


def _model():
    """The FinBERT pipeline, lazily initialized once on CPU, or None (see RETRY_SECONDS)."""
    global _pipeline, _failed_at
    if is_public_demo() and not is_finbert_enabled():
        return None
    with _lock:
        if _pipeline is not None:
            return _pipeline
        if time.time() - _failed_at < RETRY_SECONDS:
            return None
        try:
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer, pipeline

            if is_public_demo():
                # Bound intra-op CPU threads so Streamlit stays responsive on 1-2 vCPU Cloud Run
                try:
                    torch.set_num_threads(min(2, max(1, os.cpu_count() or 1)))
                except Exception:
                    pass
                local_dir = _local_model_path()
                local_only = _local_only_flag()
                if local_dir:
                    tokenizer = AutoTokenizer.from_pretrained(local_dir, local_files_only=True)
                    model_obj = AutoModelForSequenceClassification.from_pretrained(
                        local_dir, local_files_only=True
                    )
                else:
                    tokenizer = AutoTokenizer.from_pretrained(
                        FINBERT_MODEL, revision=FINBERT_REVISION, local_files_only=local_only
                    )
                    model_obj = AutoModelForSequenceClassification.from_pretrained(
                        FINBERT_MODEL, revision=FINBERT_REVISION, local_files_only=local_only
                    )
                model_obj.eval()
                _pipeline = pipeline(
                    "text-classification",
                    model=model_obj,
                    tokenizer=tokenizer,
                    top_k=None,
                    truncation=True,
                    max_length=512,
                    device=-1,
                )
            else:
                _pipeline = pipeline("text-classification", model=FINBERT_MODEL, top_k=None,
                                     truncation=True, max_length=512)
        except Exception as exc:
            _failed_at = time.time()
            logger.warning("FinBERT could not be loaded: %s: %s", type(exc).__name__, exc)
        return _pipeline


def sentiment_from_probabilities(rows):
    """{"label", "score"} from the model's [{"label": "positive", "score": 0.9}, ...], or
    None when the answer is not usable. Pure."""
    try:
        probabilities = {str(r["label"]).lower(): float(r["score"]) for r in rows}
    except (KeyError, TypeError, ValueError):
        return None
    if not probabilities or not all(label in LABELS for label in probabilities):
        return None
    if not all(math.isfinite(p) for p in probabilities.values()):
        return None
    label = max(probabilities, key=probabilities.get)
    score = probabilities.get("positive", 0.0) - probabilities.get("negative", 0.0)
    return {"label": label, "score": score}


def _run_model(model, titles):
    """Execute bounded-concurrency batched CPU inference."""
    with _infer_sem:
        try:
            import torch
            ctx = torch.inference_mode()
        except ImportError:
            from contextlib import nullcontext
            ctx = nullcontext()
        with ctx:
            return model(titles, batch_size=BATCH_SIZE)


def _score_missing(titles):
    """{title key: sentiment} for titles with no kept score; titles that fail are left out."""
    model = _model()
    if model is None:
        return {}
    try:
        answers = _run_model(model, titles)
    except Exception as exc:
        logger.warning("FinBERT scoring failed: %s: %s", type(exc).__name__, exc)
        return {}
    found = {}
    for title, rows in zip(titles, answers):
        sentiment = sentiment_from_probabilities(rows)
        if sentiment is not None:
            found[_title_key(title)] = sentiment
    return found


def add_sentiment(articles):
    """Article records with `sentiment` filled in (a new list; the input is not changed).
    An article keeps sentiment None when its title cannot be scored or FinBERT is disabled."""
    if not articles:
        return []
    if is_public_demo():
        if not is_finbert_enabled():
            return [dict(article) for article in articles]
        cached_map = {}
        todo = []
        seen_todo = set()
        for article in articles:
            if article.get("sentiment") is not None:
                continue
            title = article["title"]
            tkey = _title_key(title)
            hit, value = market_cache.get_cached("finbert_sentiment", _demo_cache_key(title))
            if hit and value is not None:
                cached_map[tkey] = value
            elif tkey not in seen_todo:
                seen_todo.add(tkey)
                todo.append(title)
        if todo:
            new = _score_missing(todo)
            for title in todo:
                tkey = _title_key(title)
                if tkey in new:
                    cached_map[tkey] = new[tkey]
                    market_cache.put_cached("finbert_sentiment", _demo_cache_key(title), new[tkey])
        scored = []
        for article in articles:
            copy = dict(article)
            if copy.get("sentiment") is None:
                val = cached_map.get(_title_key(copy["title"]))
                copy["sentiment"] = dict(val) if val is not None else None
            scored.append(copy)
        return scored

    scores = _load_scores()
    todo = list(dict.fromkeys(a["title"] for a in articles
                              if a.get("sentiment") is None and _title_key(a["title"]) not in scores))
    if todo:
        new = _score_missing(todo)
        if new:
            scores.update(new)
            _save_scores(scores)
    scored = []
    for article in articles:
        copy = dict(article)
        if copy.get("sentiment") is None:
            copy["sentiment"] = scores.get(_title_key(copy["title"]))
        scored.append(copy)
    return scored


def sentiment_summary(articles):
    """{"score": float | None, "count": int}: the mean score of the articles that have one;
    score is None below MIN_SENTIMENT_ARTICLES."""
    values = [a["sentiment"]["score"] for a in articles or [] if a.get("sentiment")]
    count = len(values)
    return {"score": sum(values) / count if count >= MIN_SENTIMENT_ARTICLES else None,
            "count": count}
