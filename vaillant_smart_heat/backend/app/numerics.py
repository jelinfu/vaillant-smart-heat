"""Numeric safety, elapsed-time guards, and sensitive-text redaction utilities."""

from __future__ import annotations

import math
import re
from typing import Any, Optional

_INVALID_FLOAT_TOKENS = frozenset(
    {
        "",
        "unavailable",
        "unknown",
        "none",
        "nan",
        "+nan",
        "-nan",
        "inf",
        "+inf",
        "-inf",
        "infinity",
        "+infinity",
        "-infinity",
    }
)

_URL_RE = re.compile(r"(?:https?|webcal)://[^\s'\"<>]+", re.IGNORECASE)
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)


def safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Parse value into a finite float, rejecting bool, None, HA sentinel strings, NaN, and Inf."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.lower() in _INVALID_FLOAT_TOKENS:
            return default
        target: Any = cleaned
    else:
        target = value
    try:
        parsed = float(target)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return parsed


def sanitize_sensitive_text(text: str) -> str:
    """Redact URLs (http/https/webcal) and Bearer tokens from error/log messages."""
    if text is None:
        return ""
    raw = str(text)
    redacted = _BEARER_RE.sub("Bearer <redacted>", raw)
    redacted = _URL_RE.sub("<redacted-url>", redacted)
    return redacted


def safe_elapsed_sec(now_ts: float, prev_ts: Optional[float]) -> float:
    """Compute non-negative elapsed seconds, guarding against NTP clock rollback or invalid values."""
    now_val = safe_float(now_ts)
    prev_val = safe_float(prev_ts)
    if now_val is None or prev_val is None:
        return 0.0
    elapsed = now_val - prev_val
    if not math.isfinite(elapsed) or elapsed < 0.0:
        return 0.0
    return elapsed
