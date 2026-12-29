"""User-managed JSON workspace portability (export & validated import).

Allows visitors (including standalone mobile PWA users) to save and later restore their
own portfolio, theses, rules, and complete thesis version history as a local JSON file
stored on their device or chosen cloud drive.

Security & privacy invariants:
- Strictly versioned schema (`holdingsiq.workspace.v1`, `schema_version: 1`).
- Exports ONLY user holdings (`ticker`, `shares`, `avg_cost`) and thesis records
  (`ticker`, `version`, `status`, `text`, `rules`, `created`).
- NEVER exports or imports API keys, credentials, consent status, quota counters,
  visitor/session identifiers, or telemetry metadata.
- Bounded upload size (512 KB), bounded record counts, strict structural and domain
  validation, and graceful rejection of invalid/corrupted files.
- Never introduces user accounts, cloud storage integrations, or server-side persistence.
"""
import json
from datetime import datetime, timezone

from src.storage.portfolio_store import _clean_holding
from src.storage.thesis_store import _clean_record, _versions_are_consecutive

WORKSPACE_SCHEMA = "holdingsiq.workspace.v1"
WORKSPACE_SCHEMA_VERSION = 1
MAX_IMPORT_BYTES = 512 * 1024   # 512 KB
MAX_HOLDINGS = 200
MAX_THESIS_RECORDS = 1000
MAX_RULES_PER_THESIS = 50


def build_workspace_payload(holdings, theses):
    """Build a strictly sanitized, versioned workspace dict containing ONLY holdings and
    thesis records (including full version history and rules)."""
    clean_holdings = []
    seen_tickers = set()
    for item in holdings or []:
        clean, error = _clean_holding(item)
        if error is None and clean["ticker"] not in seen_tickers:
            seen_tickers.add(clean["ticker"])
            clean_holdings.append(clean)

    clean_theses = []
    for item in theses or []:
        clean, error = _clean_record(item)
        if error is None:
            clean_theses.append(clean)

    return {
        "schema": WORKSPACE_SCHEMA,
        "schema_version": WORKSPACE_SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "portfolio": clean_holdings,
        "theses": clean_theses,
    }


def export_workspace_json(holdings, theses):
    """Serialize sanitized holdings + theses (all versions) to formatted UTF-8 JSON text."""
    payload = build_workspace_payload(holdings, theses)
    return json.dumps(payload, indent=2) + "\n"


def parse_workspace_json(raw_bytes):
    """Validate uploaded backup bytes against `holdingsiq.workspace.v1`.

    Returns `(validated_bundle, None)` on success, or `(None, user_facing_error)` on any
    size, encoding, schema, or domain-validation failure. Never raises.
    """
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8", errors="strict")
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        return None, "The uploaded file is empty."
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        return None, (f"The uploaded file exceeds the {MAX_IMPORT_BYTES // 1024} KB "
                      "maximum backup size.")
    try:
        text = bytes(raw_bytes).decode("utf-8")
    except UnicodeDecodeError:
        return None, "The uploaded file is not valid UTF-8 text."
    try:
        data = json.loads(text)
    except ValueError:
        return None, "The uploaded file is not valid JSON."
    if not isinstance(data, dict):
        return None, "Backup JSON must be a top-level object."

    if data.get("schema") != WORKSPACE_SCHEMA or data.get("schema_version") != WORKSPACE_SCHEMA_VERSION:
        return None, (f"Unsupported backup format. Expected schema '{WORKSPACE_SCHEMA}' "
                      f"(version {WORKSPACE_SCHEMA_VERSION}).")

    raw_portfolio = data.get("portfolio")
    raw_theses = data.get("theses")
    if not isinstance(raw_portfolio, list):
        return None, "Backup 'portfolio' field must be a list."
    if not isinstance(raw_theses, list):
        return None, "Backup 'theses' field must be a list."
    if len(raw_portfolio) > MAX_HOLDINGS:
        return None, f"Backup contains too many holdings (maximum {MAX_HOLDINGS})."
    if len(raw_theses) > MAX_THESIS_RECORDS:
        return None, f"Backup contains too many thesis records (maximum {MAX_THESIS_RECORDS})."

    cleaned_portfolio = []
    seen_tickers = set()
    for idx, item in enumerate(raw_portfolio, start=1):
        clean, error = _clean_holding(item)
        if error:
            return None, f"Invalid holding at entry {idx}: {error}"
        if clean["ticker"] in seen_tickers:
            return None, f"Duplicate portfolio holding for {clean['ticker']}."
        seen_tickers.add(clean["ticker"])
        cleaned_portfolio.append(clean)

    cleaned_theses = []
    for idx, item in enumerate(raw_theses, start=1):
        clean, error = _clean_record(item)
        if error:
            return None, f"Invalid thesis at entry {idx}: {error}"
        if len(clean["rules"]) > MAX_RULES_PER_THESIS:
            return None, (f"{clean['ticker']} v{clean['version']} exceeds the "
                          f"maximum of {MAX_RULES_PER_THESIS} rules per thesis.")
        cleaned_theses.append(clean)

    if not _versions_are_consecutive(cleaned_theses):
        return None, "Backup theses have missing, duplicate, or non-consecutive version numbers."

    exported_at = data.get("exported_at")
    if not isinstance(exported_at, str):
        exported_at = ""

    thesis_tickers = {r["ticker"] for r in cleaned_theses}
    return {
        "schema": WORKSPACE_SCHEMA,
        "schema_version": WORKSPACE_SCHEMA_VERSION,
        "exported_at": exported_at,
        "portfolio": cleaned_portfolio,
        "theses": cleaned_theses,
        "summary": {
            "holdings_count": len(cleaned_portfolio),
            "theses_versions": len(cleaned_theses),
            "theses_tickers": len(thesis_tickers),
        },
    }, None
