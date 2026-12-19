"""Runtime configuration for the WizVerify web service.

All values can be supplied through environment variables.  For backwards
compatibility with earlier Veridrop deployments both ``WIZVERIFY_*`` and
``VERIDROP_*`` prefixes are accepted (``WIZVERIFY_*`` wins).
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit


def env(name: str, default: str | None = None) -> str | None:
    for prefix in ("WIZVERIFY_", "VERIDROP_"):
        value = os.environ.get(prefix + name)
        if value is not None and value != "":
            return value
    return default


def env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = env(name)
    if raw is None:
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if minimum is not None and value < minimum:
        return minimum
    return value


def env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = env(name)
    if raw is None:
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if minimum is not None and value < minimum:
        return minimum
    return value


def _extract_base_path(site_url: str) -> str:
    """Return the public URL path prefix without a trailing slash.

    ``https://example.com/benchmark`` -> ``/benchmark``; a root deployment
    (``https://example.com``) -> ``""``.
    """
    try:
        path = urlsplit((site_url or "").strip()).path
    except ValueError:
        return ""
    path = path.rstrip("/")
    if not path or path == "/":
        return ""
    return path if path.startswith("/") else "/" + path


SITE_URL = (env("SITE_URL", "https://wizverify.example") or "").rstrip("/")
BASE_PATH = _extract_base_path(SITE_URL)
# New WizVerify repository URL is intentionally NOT hard-coded. Set
# WIZVERIFY_REPO_URL once the public repository exists; UI falls back to the
# /source page when it is empty.
REPO_URL = (env("REPO_URL", "") or "").rstrip("/")
UPSTREAM_REPO_URL = "https://github.com/canarybyte/veridrop"

JOBS_DIR = Path(env("JOBS_DIR", "/opt/wizverify/web_data/jobs") or "/opt/wizverify/web_data/jobs")
WISHLIST_PATH = Path(
    env("WISHLIST_PATH", "/opt/wizverify/web_data/wishlist.txt")
    or "/opt/wizverify/web_data/wishlist.txt"
)

MAX_INFLIGHT = env_int("MAX_INFLIGHT", 1, minimum=1)
MAX_QUEUE = env_int("MAX_QUEUE", 4, minimum=0)
JOB_HARD_TIMEOUT_S = env_float("MAX_JOB_SECONDS", 300.0, minimum=10.0)
MAX_REPORT_BYTES = env_int("MAX_REPORT_BYTES", 2_000_000, minimum=10_000)
MAX_BODY_BYTES = env_int("MAX_BODY_BYTES", 65_536, minimum=1_024)
REPORT_RETENTION_DAYS = env_int("REPORT_RETENTION_DAYS", 30, minimum=0)
CLEANUP_INTERVAL_S = env_float("CLEANUP_INTERVAL_S", 3600.0, minimum=30.0)

PROBE_RATE_LIMIT = env_int("PROBE_RATE_LIMIT", 15, minimum=1)
PROBE_RATE_WINDOW_S = env_float("PROBE_RATE_WINDOW_S", 60.0, minimum=1.0)
DETECT_RATE_LIMIT = env_int("DETECT_RATE_LIMIT", 3, minimum=1)
DETECT_RATE_WINDOW_S = env_float("DETECT_RATE_WINDOW_S", 600.0, minimum=1.0)
WISHLIST_RATE_LIMIT = env_int("WISHLIST_RATE_LIMIT", 10, minimum=1)
WISHLIST_RATE_WINDOW_S = env_float("WISHLIST_RATE_WINDOW_S", 3600.0, minimum=1.0)

GA_ID = env("GA_ID", "") or ""
