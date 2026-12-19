"""Lightweight server-side internationalisation for WizVerify.

Language resources live in ``web/locales/<lang>.json`` (one unified file per
language holding UI strings, server-side messages and FAQ data).  Templates
receive a bound ``t(key, **kwargs)`` helper and never hard-code translations.

Supported languages: zh-CN (default), en, ru.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
LOCALES_DIR = HERE / "locales"

DEFAULT_LANG = "zh-CN"
SUPPORTED_LANGS = ("zh-CN", "en", "ru")
LANG_LABELS = {"zh-CN": "中文", "en": "English", "ru": "Русский"}
LANG_SHORT = {"zh-CN": "zh-CN", "en": "en", "ru": "ru"}
# Path prefixes accepted in URLs (e.g. /en/claude, /ru/r/<id>).
LANG_PREFIXES = {"zh-CN": "zh-CN", "en": "en", "ru": "ru"}
PREFIX_TO_LANG = {"zh-CN": "zh-CN", "en": "en", "ru": "ru"}
LANG_ALIASES = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh_cn": "zh-CN",
    "cn": "zh-CN",
    "en": "en",
    "en-us": "en",
    "en-gb": "en",
    "ru": "ru",
    "ru-ru": "ru",
}
COOKIE_NAME = "wv_lang"
COOKIE_MAX_AGE = 60 * 60 * 24 * 365

# OpenGraph / html lang locale codes
OG_LOCALE = {"zh-CN": "zh_CN", "en": "en_US", "ru": "ru_RU"}
HTML_LANG = {"zh-CN": "zh-CN", "en": "en", "ru": "ru"}


def normalize_lang(value: str | None) -> str | None:
    if not value:
        return None
    key = value.strip().lower().replace("_", "-")
    if key in LANG_ALIASES:
        return LANG_ALIASES[key]
    if key in ("zh-cn", "zh_cn"):
        return "zh-CN"
    return LANG_ALIASES.get(key)


@lru_cache(maxsize=8)
def load_locale(lang: str) -> dict[str, Any]:
    lang = normalize_lang(lang) or DEFAULT_LANG
    path = LOCALES_DIR / f"{lang}.json"
    if not path.is_file():
        path = LOCALES_DIR / f"{DEFAULT_LANG}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _lookup(data: Any, key: str) -> Any:
    node = data
    for part in key.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def translate(lang: str, key: str, **kwargs: Any) -> str:
    """Look up ``key`` in the language file, falling back to zh-CN."""
    lang = normalize_lang(lang) or DEFAULT_LANG
    data = load_locale(lang)
    value = _lookup(data, key)
    if value is None:
        value = _lookup(load_locale(DEFAULT_LANG), key)
    if value is None:
        return key
    if not isinstance(value, str):
        return str(value)
    if kwargs:
        try:
            return value.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return value
    return value


def detect_lang(request) -> str:
    """Resolve the active language for a request.

    Priority: URL prefix (handled by middleware) > ?lang= (handled by
    middleware redirect) > language cookie > Accept-Language > zh-CN.
    """
    override = request.scope.get("wv_lang_override")
    if override in SUPPORTED_LANGS:
        return override
    from_cookie = normalize_lang(request.cookies.get(COOKIE_NAME))
    if from_cookie:
        return from_cookie
    header = request.headers.get("accept-language", "")
    best_lang: str | None = None
    best_q = -1.0
    for item in header.split(","):
        parts = [p.strip() for p in item.split(";")]
        if not parts or not parts[0]:
            continue
        q = 1.0
        for param in parts[1:]:
            if param.startswith("q="):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        lang = normalize_lang(parts[0])
        if lang and q > best_q:
            best_q = q
            best_lang = lang
    return best_lang or DEFAULT_LANG


def t_fn(lang: str):
    """Return a template-friendly callable bound to :paramref:`lang`."""

    def _t(key: str, **kwargs: Any) -> str:
        return translate(lang, key, **kwargs)

    return _t


def faq_categories(lang: str) -> list[dict[str, Any]]:
    data = load_locale(lang)
    cats = data.get("faq", {}).get("categories")
    if not isinstance(cats, list):
        cats = load_locale(DEFAULT_LANG).get("faq", {}).get("categories", [])
    return cats


def faq_view(lang: str) -> tuple[Any, ...]:
    """Return FAQ data as lightweight objects compatible with faq_data.py."""
    from .faq_data import FAQCategory, FAQEntry

    cats: list[FAQCategory] = []
    for cat in faq_categories(lang):
        entries = tuple(
            FAQEntry(
                id=str(e.get("id", "")),
                q=str(e.get("q", "")),
                a=str(e.get("a", "")),
            )
            for e in cat.get("entries", [])
            if isinstance(e, dict)
        )
        cats.append(
            FAQCategory(
                id=str(cat.get("id", "")),
                title=str(cat.get("title", "")),
                intro=str(cat.get("intro", "")),
                entries=entries,
            )
        )
    return tuple(cats)


def js_strings(lang: str) -> dict[str, str]:
    """Strings consumed by static/app.js and inline page scripts."""
    data = load_locale(lang).get("js", {})
    return {k: str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def jsonld_safe(value: str) -> str:
    """Escape a JSON-LD payload for embedding inside <script>."""
    return value.replace("</", "<\\/")
