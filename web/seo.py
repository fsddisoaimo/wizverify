"""Structured-data (JSON-LD) builders using the localized resources."""

from __future__ import annotations

import json
from typing import Any

from .i18n import faq_view, jsonld_safe, load_locale, translate

_PAGE_PATHS = {
    "hub": "/",
    "claude": "/claude",
    "openai": "/openai",
    "gemini": "/gemini",
}


def _localized_list(lang: str, key_parts: list[str]) -> list[Any]:
    node: Any = load_locale(lang)
    for part in key_parts:
        if not isinstance(node, dict):
            return []
        node = node.get(part, [])
    return node if isinstance(node, list) else []


def software_jsonld(lang: str, page: str, site_url: str) -> dict[str, Any]:
    seo = load_locale(lang).get("seo", {}).get(page, {})
    if not isinstance(seo, dict):
        seo = {}
    return {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": seo.get("name", "WizVerify"),
        "alternateName": seo.get("alternate_name", []),
        "applicationCategory": "DeveloperApplication",
        "applicationSubCategory": "API Verification Tool",
        "operatingSystem": "Web Browser",
        "url": site_url + _PAGE_PATHS.get(page, "/"),
        "browserRequirements": "Requires JavaScript and a modern browser",
        "offers": {
            "@type": "Offer",
            "price": "0",
            "priceCurrency": "USD",
            "availability": "https://schema.org/InStock",
        },
        "featureList": seo.get("features", []),
        "creator": {"@type": "Organization", "name": "WizVerify", "url": site_url},
        "description": seo.get("description", ""),
    }


def faq_jsonld(
    lang: str,
    *,
    category_id: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    cats = faq_view(lang)
    if category_id:
        cats = tuple(c for c in cats if c.id == category_id)
        if not cats:
            cats = faq_view(lang)[:1]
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
    return {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": items}


def howto_jsonld(lang: str, page: str) -> dict[str, Any]:
    seo = load_locale(lang).get("seo", {}).get(page, {})
    steps = seo.get("howto_steps", []) if isinstance(seo, dict) else []
    return {
        "@context": "https://schema.org",
        "@type": "HowTo",
        "name": seo.get("howto_name", ""),
        "totalTime": "PT1M",
        "estimatedCost": {
            "@type": "MonetaryAmount",
            "currency": "USD",
            "value": "0.005",
        },
        "step": [
            {"@type": "HowToStep", "name": str(step[0]), "text": str(step[1])}
            for step in steps
            if isinstance(step, (list, tuple)) and len(step) >= 2
        ],
    }


def dumps_script(data: dict[str, Any]) -> str:
    return jsonld_safe(json.dumps(data, ensure_ascii=False))


def page_jsonlds(lang: str, page: str, site_url: str) -> list[str]:
    """Return escaped JSON-LD payloads for a protocol/hub page."""
    blocks = [dumps_script(software_jsonld(lang, page, site_url))]
    if page == "hub":
        blocks.append(dumps_script(faq_jsonld(lang, limit=5)))
    elif page in ("claude", "openai", "gemini"):
        blocks.append(dumps_script(faq_jsonld(lang, category_id=page)))
        blocks.append(dumps_script(howto_jsonld(lang, page)))
    return blocks
