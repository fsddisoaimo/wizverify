"""FAQ content for /faq.

Language resources live in ``web/locales/<lang>.json`` (single source of
truth per language).  This module exposes the same dataclasses and helper
functions as the original project while adding language selection; the legacy
``FAQ_CATEGORIES`` constant remains the zh-CN view for backwards compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass

from .i18n import faq_view, normalize_lang


@dataclass(frozen=True)
class FAQEntry:
    id: str
    q: str
    a: str


@dataclass(frozen=True)
class FAQCategory:
    id: str
    title: str
    intro: str
    entries: tuple[FAQEntry, ...]


FAQ_CATEGORIES: tuple[FAQCategory, ...] = faq_view("zh-CN")


def categories_for(lang: str) -> tuple[FAQCategory, ...]:
    return faq_view(normalize_lang(lang) or "zh-CN")


def total_question_count(lang: str = "zh-CN") -> int:
    return sum(len(c.entries) for c in categories_for(lang))


def faqpage_jsonld(
    lang: str = "zh-CN",
    categories: tuple[FAQCategory, ...] | None = None,
    *,
    limit: int | None = None,
) -> dict:
    """Build a single FAQPage schema.org JSON-LD covering the FAQ entries."""
    cats = categories if categories is not None else categories_for(lang)
    items = [
        {
            "@type": "Question",
            "name": entry.q,
            "acceptedAnswer": {"@type": "Answer", "text": entry.a},
        }
        for cat in cats
        for entry in cat.entries
    ]
    if limit is not None:
        items = items[:limit]
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": items,
    }


def find_entry(anchor: str, lang: str = "zh-CN") -> tuple[FAQCategory, FAQEntry] | None:
    """Look up a Q by its anchor (e.g. 'claude-thinking-signature')."""
    for cat in categories_for(lang):
        prefix = cat.id + "-"
        if not anchor.startswith(prefix):
            continue
        entry_id = anchor[len(prefix):]
        for e in cat.entries:
            if e.id == entry_id:
                return cat, e
    return None
