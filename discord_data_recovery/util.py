"""Small helpers shared by the rest of the package."""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Callable

DISCORD_EPOCH_MS = 1420070400000

ProgressFn = Callable[[str], None]


def _noop(_msg: str) -> None:
    pass


def snowflake_datetime(snowflake: int | str) -> _dt.datetime | None:
    """Creation time encoded in a Discord snowflake ID (UTC), or None if not valid."""
    try:
        value = int(snowflake)
        ms = (value >> 22) + DISCORD_EPOCH_MS
        return _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def snowflake_iso(snowflake: int | str) -> str:
    dt = snowflake_datetime(snowflake)
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


def ms_iso(ms: Any) -> str:
    """Format a millisecond unix timestamp as UTC text; blank if it is not one."""
    try:
        return _dt.datetime.fromtimestamp(float(ms) / 1000, tz=_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def is_snowflake(value: Any) -> bool:
    return isinstance(value, str) and value.isdigit() and 15 <= len(value) <= 20


# --------------------------------------------------------------------------
# Secret handling. The tool never reads or writes account tokens. These
# functions are a second line of defence for anything that is written to disk.
# --------------------------------------------------------------------------

REDACTED = "[REDACTED]"

_TOKEN_PATTERNS = [
    re.compile(r"mfa\.[\w-]{60,}"),
    re.compile(r"\b[\w-]{23,28}\.[\w-]{6,7}\.[\w-]{27,40}\b"),
]
_SENSITIVE_KEY = re.compile(
    r"token|secret|password|passwd|cookie|authorization|credential|session[_-]?id|"
    r"e-?mail|phone|api[_-]?key|webhook|(?:^|[_-])auth(?:$|[_-])",
    re.IGNORECASE,
)


def scrub(text: str) -> str:
    """Replace anything shaped like a Discord token inside a string."""
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def redact(obj: Any) -> Any:
    """Deep copy of ``obj`` with sensitive keys blanked and token-looking strings removed."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if isinstance(key, str) and _SENSITIVE_KEY.search(key):
                out[key] = REDACTED if value not in (None, "", [], {}) else value
            else:
                out[key] = redact(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return scrub(obj)
    return obj


def safe_name(text: str, limit: int = 80) -> str:
    """Make a string safe to use as a file name on Windows and Linux."""
    text = re.sub(r"[^\w .\-]", "_", text, flags=re.UNICODE).strip(" ._") or "unnamed"
    if len(text) > limit:
        stem, dot, ext = text.rpartition(".")
        if dot and 0 < len(ext) <= 8:
            text = stem[: max(limit - len(ext) - 1, 1)] + "." + ext
        else:
            text = text[:limit]
    # File systems limit names in bytes (255 on Linux), and non-Latin names take 2-4 bytes
    # per character, so keep the encoded length well under that.
    max_bytes = 150
    if len(text.encode("utf-8")) > max_bytes:
        stem, dot, ext = text.rpartition(".")
        if not (dot and stem and 0 < len(ext) <= 8):
            stem, ext = text, ""
        tail = f".{ext}" if ext else ""
        while stem and len((stem + tail).encode("utf-8")) > max_bytes:
            stem = stem[:-1]
        text = (stem.rstrip(" .") or "unnamed") + tail
    return text


def profile_url(user_id: str) -> str:
    return f"https://discord.com/users/{user_id}"
