"""WizVerify FastAPI app.

Routes: hub, protocol pages, POST /api/probe, detect endpoints, status/result
APIs, shareable reports (/r/{id}, /r/{id}.jpg), leaderboard, FAQ, source page,
sitemap/robots/llms and localized error handling.

Based on canarybyte/veridrop (AGPL-3.0-or-later). Original detection logic and
report data structures are preserved; this layer adds branding, i18n
(zh-CN / en / ru), SSRF protection, rate limits and production hardening.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    HTMLResponse, JSONResponse, RedirectResponse, Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from relay_detector.netguard import UnsafeTargetError, parse_http_url, validate_target_url

from . import config, jobs, leaderboard, seo
from .faq_data import categories_for, faqpage_jsonld, total_question_count
from .i18n import (
    COOKIE_MAX_AGE,
    COOKIE_NAME,
    HTML_LANG,
    LANG_LABELS,
    LANG_PREFIXES,
    OG_LOCALE,
    SUPPORTED_LANGS,
    detect_lang,
    js_strings,
    load_locale,
    normalize_lang,
    t_fn,
    translate,
)
from .image_report import render_report_jpg
from .probe import probe_model_alive, probe_relay
from .ratelimit import check_rate


HERE = Path(__file__).resolve().parent
TEMPLATE_DIR = HERE / "templates"
STATIC_DIR = HERE / "static"

logger = logging.getLogger("wizverify")
logger.setLevel(logging.INFO)


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(config.CLEANUP_INTERVAL_S)
        try:
            jobs.cleanup_expired_reports()
        except Exception:  # noqa: BLE001
            logger.exception("report cleanup failed")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        await jobs.recover_interrupted()
    except Exception:  # noqa: BLE001
        logger.exception("job recovery failed")
    try:
        jobs.cleanup_expired_reports()
    except Exception:  # noqa: BLE001
        logger.exception("initial report cleanup failed")
    cleanup_task = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup_task


app = FastAPI(title="WizVerify", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


def _set_lang_cookie(response: Response, lang: str, request: Request) -> None:
    response.set_cookie(
        COOKIE_NAME,
        lang,
        max_age=COOKIE_MAX_AGE,
        path="/",
        samesite="lax",
        httponly=True,
        secure=request.url.scheme == "https",
    )


def _security_headers(response: Response) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    script_src = "'self' 'unsafe-inline'"
    connect_src = "'self'"
    if config.GA_ID:
        script_src += " https://www.googletagmanager.com"
        connect_src += " https://www.google-analytics.com https://region1.google-analytics.com"
    csp = (
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; "
        f"script-src {script_src}; "
        f"connect-src {connect_src}; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
    )
    response.headers.setdefault("Content-Security-Policy", csp)


_LANG_PREFIX_TABLE = (
    ("/zh-CN", "zh-CN"),
    ("/zh", "zh-CN"),
    ("/en", "en"),
    ("/ru", "ru"),
)
_PREFIX_MAP = {"zh-CN": "/zh-CN", "en": "/en", "ru": "/ru"}


@app.middleware("http")
async def wizverify_middleware(request: Request, call_next):
    """Language resolution, body-size guard, cache and security headers."""
    raw_path = request.scope.get("path", "/")
    base_path = config.BASE_PATH
    # Caddy may strip the public /benchmark prefix before proxying, but also
    # accept prefixed requests when the app is reached directly.
    if base_path and (raw_path == base_path or raw_path.startswith(base_path + "/")):
        raw_path = raw_path[len(base_path):] or "/"
        request.scope["path"] = raw_path

    original_path = raw_path
    for prefix, code in _LANG_PREFIX_TABLE:
        if original_path == prefix or original_path.startswith(prefix + "/"):
            rest = original_path[len(prefix):] or "/"
            request.scope["path"] = rest
            request.scope["wv_lang_override"] = code
            request.scope["wv_lang_prefix"] = prefix
            break

    active_path = request.scope.get("path", "/")

    # ?lang=xx switches language while keeping the same path/report ID.
    if (
        request.method in ("GET", "HEAD")
        and "lang" in request.query_params
        and not active_path.startswith(("/api/", "/static/", "/lang/", "/healthz"))
    ):
        requested = normalize_lang(request.query_params.get("lang"))
        if requested:
            params = [
                (k, v) for k, v in request.query_params.multi_items() if k != "lang"
            ]
            qs = urlencode(params)
            target = base_path + (active_path if active_path else "/")
            resp = RedirectResponse(target + ("?" + qs if qs else ""), status_code=302)
            _set_lang_cookie(resp, requested, request)
            _security_headers(resp)
            return resp

    if request.method in ("POST", "PUT", "PATCH"):
        try:
            content_length = int(request.headers.get("content-length") or 0)
        except ValueError:
            content_length = 0
        if content_length > config.MAX_BODY_BYTES:
            lang = detect_lang(request)
            response = JSONResponse(
                {"detail": translate(lang, "errors.body_too_large")},
                status_code=413,
            )
            _security_headers(response)
            return response

    response = await call_next(request)

    override = request.scope.get("wv_lang_override")
    if override in SUPPORTED_LANGS and request.cookies.get(COOKIE_NAME) != override:
        _set_lang_cookie(response, override, request)

    ctype = response.headers.get("content-type", "")
    if ctype.startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    _security_headers(response)
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    lang = detect_lang(request)
    detail = exc.detail
    if isinstance(detail, str):
        if exc.status_code == 404 and detail in ("Not Found", ):
            detail = translate(lang, "errors.not_found")
        elif exc.status_code == 405 and detail in ("Method Not Allowed", ):
            detail = translate(lang, "errors.method_not_allowed")
    wants_html = (
        request.method in ("GET", "HEAD")
        and "text/html" in (request.headers.get("accept") or "")
        and not request.scope.get("path", "/").startswith("/api/")
        and isinstance(detail, str)
    )
    if wants_html:
        try:
            return _render(
                request,
                "error.html",
                {"message": detail, "status_code": exc.status_code},
                status_code=exc.status_code,
            )
        except Exception:  # noqa: BLE001 — fall back to JSON below
            pass
    return JSONResponse(
        {"detail": detail},
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    lang = detect_lang(request)
    return JSONResponse(
        {"detail": translate(lang, "errors.invalid_request")},
        status_code=400,
    )


# ---------------------------------------------------------------------------
# Language helpers / rendering
# ---------------------------------------------------------------------------


def _site_host() -> str:
    try:
        netloc = urlsplit(config.SITE_URL).netloc
    except ValueError:
        netloc = ""
    return netloc or config.SITE_URL or "wizverify.example"


def _base_context(request: Request, lang: str | None = None) -> dict:
    lang = normalize_lang(lang) or detect_lang(request)
    prefix = request.scope.get("wv_lang_prefix", "")
    base_path = config.BASE_PATH
    path = request.scope.get("path", "/") or "/"
    qs = request.url.query or ""

    def site_path(target: str) -> str:
        """App-relative path with language prefix, without the base URL path."""
        if prefix and target.startswith("/"):
            return prefix + target
        return target

    def base_url(target: str) -> str:
        """Public path without the language prefix (assets, API endpoints)."""
        if base_path and target.startswith("/"):
            return base_path + target
        return target

    def url(target: str) -> str:
        """Public browser path including base path and language prefix."""
        return base_url(site_path(target))

    switch_links = []
    for code in SUPPORTED_LANGS:
        if prefix:
            next_path = _PREFIX_MAP[code] + (path if path != "/" else "")
            if path == "/":
                next_path = _PREFIX_MAP[code] + "/"
        else:
            next_path = path
        next_url = base_path + next_path + ("?" + qs if qs else "")
        switch_links.append(
            {
                "code": code,
                "label": LANG_LABELS[code],
                "url": f"{base_path}/lang/{code}?next={quote(next_url, safe='')}",
                "current": code == lang,
            }
        )

    return {
        "lang": lang,
        "html_lang": HTML_LANG.get(lang, "zh-CN"),
        "og_locale": OG_LOCALE.get(lang, "zh_CN"),
        "t": t_fn(lang),
        "lang_prefix": prefix,
        "base_path": base_path,
        "base_url": base_url,
        "site_path": site_path,
        "url": url,
        "site_url": config.SITE_URL,
        "site_host": _site_host(),
        "repo_url": config.REPO_URL,
        "upstream_repo_url": config.UPSTREAM_REPO_URL,
        "ga_id": config.GA_ID,
        "switch_links": switch_links,
        "js_i18n": js_strings(lang),
    }


def _render(
    request: Request,
    template_name: str,
    context: dict | None = None,
    *,
    status_code: int = 200,
    lang: str | None = None,
) -> HTMLResponse:
    ctx = _base_context(request, lang)
    if context:
        ctx.update(context)
    return templates.TemplateResponse(
        request, template_name, ctx, status_code=status_code
    )


# ---------------------------------------------------------------------------
# Model / protocol helpers (unchanged domain logic)
# ---------------------------------------------------------------------------


_VALID_MODES = {"quick", "standard", "full"}
_VALID_WISHLIST_PROTOCOLS = {"openai", "gemini"}
_EMAIL_RE = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
WISHLIST_PATH = Path(config.WISHLIST_PATH)


def _protocol_from_model(model: str) -> str:
    normalized = model.strip().lower()
    if normalized.startswith(("gemini-", "models/gemini-")):
        return "gemini"
    if normalized.startswith(("gpt-", "o1", "o3", "o4")):
        return "openai"
    return "anthropic"


def _model_choices() -> list[dict[str, str]]:
    suggestions = [
        "claude-opus-4-7",
        "claude-opus-4-6",
        "claude-sonnet-4-6",
        "claude-haiku-4-5-20251001",
    ]
    return [{"id": s, "label": s} for s in suggestions]


def _openai_model_choices() -> list[dict[str, str]]:
    from relay_detector.protocols.openai import model_choices

    return [{"id": s, "label": s} for s in model_choices()]


def _gemini_model_choices() -> list[dict[str, str]]:
    from relay_detector.protocols.gemini import model_choices

    return [{"id": s, "label": s} for s in model_choices()]


# ---------------------------------------------------------------------------
# Localized labels shared with templates
# ---------------------------------------------------------------------------


def _protocol_labels(lang: str) -> dict[str, str]:
    return {
        p: translate(lang, f"protocol.{p}") for p in ("anthropic", "openai", "gemini")
    }


def _verdict_labels(lang: str) -> dict[str, str]:
    return {
        v: translate(lang, f"verdict.{v}") for v in ("passed", "marginal", "failed")
    }


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
async def hub(request: Request) -> HTMLResponse:
    lang = detect_lang(request)
    return _render(
        request,
        "hub.html",
        {"jsonld_blocks": seo.page_jsonlds(lang, "hub", config.SITE_URL)},
        lang=lang,
    )


@app.get("/claude", response_class=HTMLResponse)
async def claude_index(request: Request) -> HTMLResponse:
    lang = detect_lang(request)
    return _render(
        request,
        "index.html",
        {
            "models": _model_choices(),
            "jsonld_blocks": seo.page_jsonlds(lang, "claude", config.SITE_URL),
        },
        lang=lang,
    )


@app.get("/openai", response_class=HTMLResponse)
async def openai_index(request: Request) -> HTMLResponse:
    lang = detect_lang(request)
    return _render(
        request,
        "openai.html",
        {
            "models": _openai_model_choices(),
            "jsonld_blocks": seo.page_jsonlds(lang, "openai", config.SITE_URL),
        },
        lang=lang,
    )


@app.get("/gemini", response_class=HTMLResponse)
async def gemini_index(request: Request) -> HTMLResponse:
    lang = detect_lang(request)
    return _render(
        request,
        "gemini.html",
        {
            "models": _gemini_model_choices(),
            "jsonld_blocks": seo.page_jsonlds(lang, "gemini", config.SITE_URL),
        },
        lang=lang,
    )


@app.get("/source", response_class=HTMLResponse)
async def source_page(request: Request) -> HTMLResponse:
    lang = detect_lang(request)
    return _render(request, "source.html", {}, lang=lang)


_LEADERBOARD_TOP_N = 10
_LEADERBOARD_PER_PAGE = 25


@app.get("/leaderboard", response_class=HTMLResponse)
async def leaderboard_page(
    request: Request,
    page: int = 1,
) -> HTMLResponse:
    lang = detect_lang(request)
    all_relays, summary = leaderboard.aggregate()
    top = all_relays[:_LEADERBOARD_TOP_N]
    rest = all_relays[_LEADERBOARD_TOP_N:]

    total_rest = len(rest)
    total_pages = max(1, (total_rest + _LEADERBOARD_PER_PAGE - 1) // _LEADERBOARD_PER_PAGE)
    page = max(1, min(page, total_pages))
    rest_start = (page - 1) * _LEADERBOARD_PER_PAGE
    rest_page_items = rest[rest_start:rest_start + _LEADERBOARD_PER_PAGE]

    seo_leaderboard = load_locale(lang).get("seo", {}).get("leaderboard", {})
    article = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": translate(
            lang, "seo.leaderboard.article_headline", relays=summary["total_relays"]
        ),
        "description": translate(
            lang, "seo.leaderboard.article_description", reports=summary["total_reports"]
        ),
        "url": config.SITE_URL + "/leaderboard",
        "publisher": {"@type": "Organization", "name": "WizVerify", "url": config.SITE_URL},
        "inLanguage": HTML_LANG.get(lang, "zh-CN"),
        "isAccessibleForFree": True,
    }
    item_list = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": str(seo_leaderboard.get("itemlist_name", "Top 10")),
        "numberOfItems": len(top),
        "itemListOrder": "https://schema.org/ItemListOrderDescending",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": i,
                "name": r.domain,
                "url": f"{config.SITE_URL}/leaderboard/{r.domain}",
            }
            for i, r in enumerate(top, start=1)
        ],
    }

    return _render(
        request,
        "leaderboard.html",
        {
            "top_relays": top,
            "rest_relays": rest_page_items,
            "rest_start_rank": _LEADERBOARD_TOP_N + rest_start + 1,
            "summary": summary,
            "page": page,
            "total_pages": total_pages,
            "has_rest": total_rest > 0,
            "protocol_labels": _protocol_labels(lang),
            "verdict_labels": _verdict_labels(lang),
            "jsonld_blocks": [seo.dumps_script(article), seo.dumps_script(item_list)],
        },
        lang=lang,
    )


@app.get("/leaderboard/{domain}", response_class=HTMLResponse)
async def leaderboard_domain_page(request: Request, domain: str) -> HTMLResponse:
    lang = detect_lang(request)
    if not leaderboard.is_valid_domain(domain):
        raise HTTPException(status_code=404, detail=translate(lang, "errors.invalid_domain"))
    result = leaderboard.aggregate_one(domain)
    if result is None:
        raise HTTPException(
            status_code=404, detail=translate(lang, "errors.no_reports_for_domain")
        )
    relay, history = result

    failed_summary: list[tuple[str, int]] = []
    seen_names: set[str] = set()
    for ps in relay.by_protocol.values():
        for name, cnt in ps.failed_detectors.most_common(5):
            if name not in seen_names:
                failed_summary.append((name, cnt))
                seen_names.add(name)
    failed_summary.sort(key=lambda x: x[1], reverse=True)

    median = relay.overall_median
    if median >= 85:
        verdict_label = translate(lang, "leaderboard.detail.verdict_excellent")
    elif median >= 70:
        verdict_label = translate(lang, "leaderboard.detail.verdict_pass")
    elif median >= 50:
        verdict_label = translate(lang, "leaderboard.detail.verdict_risk")
    else:
        verdict_label = translate(lang, "leaderboard.detail.verdict_fail")

    breadcrumb = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": 1,
                "name": translate(lang, "leaderboard.detail.breadcrumb_home"),
                "item": config.SITE_URL + "/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": translate(lang, "leaderboard.detail.breadcrumb_leaderboard"),
                "item": config.SITE_URL + "/leaderboard",
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": domain,
                "item": f"{config.SITE_URL}/leaderboard/{domain}",
            },
        ],
    }
    article = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": translate(
            lang,
            "seo.detail.article_headline",
            domain=domain,
            median=f"{median:.0f}",
        ),
        "description": translate(
            lang,
            "seo.detail.article_description",
            domain=domain,
            count=relay.total_count,
            verdict=verdict_label,
        ),
        "url": f"{config.SITE_URL}/leaderboard/{domain}",
        "publisher": {"@type": "Organization", "name": "WizVerify", "url": config.SITE_URL},
        "inLanguage": HTML_LANG.get(lang, "zh-CN"),
        "isAccessibleForFree": True,
    }
    if relay.last_checked:
        article["dateModified"] = relay.last_checked.strftime("%Y-%m-%d")

    return _render(
        request,
        "leaderboard_detail.html",
        {
            "relay": relay,
            "history": history,
            "failed_summary": failed_summary[:8],
            "protocol_labels": _protocol_labels(lang),
            "verdict_labels": _verdict_labels(lang),
            "verdict_label": verdict_label,
            "jsonld_blocks": [seo.dumps_script(breadcrumb), seo.dumps_script(article)],
        },
        lang=lang,
    )


@app.get("/faq", response_class=HTMLResponse)
async def faq_index(request: Request) -> HTMLResponse:
    lang = detect_lang(request)
    categories = categories_for(lang)
    total_count = total_question_count(lang)
    jsonld = seo.dumps_script(faqpage_jsonld(lang, categories))
    return _render(
        request,
        "faq.html",
        {
            "categories": categories,
            "total_count": total_count,
            "jsonld": jsonld,
        },
        lang=lang,
    )


@app.get("/lang/{code}")
async def switch_language(code: str, request: Request, next: str = "/") -> RedirectResponse:  # noqa: A002
    lang = normalize_lang(code)
    if not lang:
        raise HTTPException(status_code=404, detail=translate(detect_lang(request), "errors.not_found"))
    base_path = config.BASE_PATH
    target = (next or "/").strip()
    invalid = (
        not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ord(c) < 0x20 or ord(c) == 0x7F for c in target)
        or target.startswith("/lang/")
        or (
            base_path
            and (target == base_path + "/lang" or target.startswith(base_path + "/lang/"))
        )
    )
    if invalid:
        target = base_path + "/" if base_path else "/"
    elif base_path and not (target == base_path or target.startswith(base_path + "/")):
        # Accept legacy/root-relative redirect targets such as ``/r/<id>``
        # and put them back under the public base path.
        target = base_path + target
    resp = RedirectResponse(target, status_code=303)
    _set_lang_cookie(resp, lang, request)
    return resp


@app.post("/api/wishlist")
async def api_wishlist(
    request: Request,
    email: str = Form(...),
    protocol: str = Form(...),
) -> JSONResponse:
    lang = detect_lang(request)
    ip = _client_ip(request)
    allowed, retry_after = check_rate(
        ip,
        limit=config.WISHLIST_RATE_LIMIT,
        window_s=config.WISHLIST_RATE_WINDOW_S,
        bucket="wishlist",
    )
    if not allowed:
        return JSONResponse(
            {"detail": translate(lang, "errors.wishlist_rate")},
            status_code=429,
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
    email = email.strip()
    protocol = protocol.strip().lower()
    if protocol not in _VALID_WISHLIST_PROTOCOLS:
        raise HTTPException(status_code=400, detail=translate(lang, "errors.wishlist_protocol"))
    if not email or len(email) > 254 or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail=translate(lang, "errors.wishlist_email"))

    try:
        WISHLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {"ts": int(time.time()), "protocol": protocol, "email": email},
            ensure_ascii=False,
        )
        with WISHLIST_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        logger.exception("failed to persist wishlist entry")
        raise HTTPException(status_code=500, detail=translate(lang, "errors.server_error")) from None
    return JSONResponse({"ok": True})


def _client_ip(request: Request) -> str:
    """Resolve the originating client IP (Caddy sets X-Forwarded-For;
    uvicorn's --proxy-headers converts it to request.client.host)."""
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------------------
# Submission validation helpers
# ---------------------------------------------------------------------------


def _check_detect_rate(request: Request, lang: str) -> None:
    ip = _client_ip(request)
    allowed, retry_after = check_rate(
        ip,
        limit=config.DETECT_RATE_LIMIT,
        window_s=config.DETECT_RATE_WINDOW_S,
        bucket="detect",
    )
    if not allowed:
        wait = int(retry_after) + 1
        raise HTTPException(
            status_code=429,
            detail=translate(lang, "errors.rate_limited", wait=wait),
            headers={"Retry-After": str(wait)},
        )


def _ssrf_error_message(lang: str, exc: UnsafeTargetError) -> str:
    key = f"errors.ssrf_{exc.code}"
    message = translate(lang, key)
    if message == key:
        message = translate(lang, "errors.ssrf_invalid_url")
    return message


async def _validate_submission(
    base_url: str,
    api_key: str,
    model: str,
    mode: str,
    lang: str,
) -> None:
    if not base_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail=translate(lang, "errors.base_url_scheme"))
    if len(base_url) > 2048:
        raise HTTPException(status_code=400, detail=translate(lang, "errors.ssrf_invalid_url"))
    if not api_key or len(api_key) < 8 or len(api_key) > 512:
        raise HTTPException(status_code=400, detail=translate(lang, "errors.api_key_invalid"))
    if not model or len(model) > 200:
        raise HTTPException(status_code=400, detail=translate(lang, "errors.model_invalid"))
    if mode not in _VALID_MODES:
        raise HTTPException(status_code=400, detail=translate(lang, "errors.mode_invalid"))

    try:
        parse_http_url(base_url)
        await validate_target_url(base_url)
    except UnsafeTargetError as exc:
        raise HTTPException(
            status_code=400, detail=_ssrf_error_message(lang, exc)
        ) from None


# Probe is cheap (one upstream GET) but accepts arbitrary base_url + api_key,
# making it a tempting key-scanning oracle. 15/min/IP is generous enough for
# a real user editing/correcting fields and tight enough to slow scanners.
async def _preflight_or_422(
    request: Request,
    base_url: str,
    api_key: str,
    model: str,
    protocol: str,
    lang: str,
) -> None:
    form = await request.form()
    if str(form.get("force") or "").lower() in ("1", "true", "yes"):
        return

    ip = _client_ip(request)
    allowed, _retry_after = check_rate(
        ip,
        limit=config.PROBE_RATE_LIMIT,
        window_s=config.PROBE_RATE_WINDOW_S,
        bucket="probe",
    )
    if not allowed:
        return

    alive, err = await probe_model_alive(base_url, api_key, model, protocol)
    if alive:
        return

    safe_err = jobs._redact_text(err or "", api_key)  # noqa: SLF001
    raise HTTPException(
        status_code=422,
        detail={
            "code": "model_not_alive",
            "message": translate(lang, "errors.model_not_alive", model=model),
            "model": model,
            "protocol": protocol,
            "upstream_error": safe_err,
        },
    )


@app.post("/api/probe")
async def api_probe(
    request: Request,
    base_url: str = Form(...),
    api_key: str = Form(...),
) -> JSONResponse:
    lang = detect_lang(request)
    ip = _client_ip(request)
    allowed, retry_after = check_rate(
        ip,
        limit=config.PROBE_RATE_LIMIT,
        window_s=config.PROBE_RATE_WINDOW_S,
        bucket="probe",
    )
    if not allowed:
        wait = int(retry_after) + 1
        return JSONResponse(
            {
                "ok": False,
                "auth_ok": True,
                "error": translate(lang, "errors.probe_rate_limited", wait=wait),
                "rate_limited": True,
            },
            status_code=429,
            headers={"Retry-After": str(wait)},
        )

    base_url = base_url.strip()
    api_key = api_key.strip()

    if not base_url.startswith(("http://", "https://")) or len(base_url) > 2048:
        return JSONResponse(
            {"ok": False, "error": translate(lang, "errors.probe_invalid_url")},
            status_code=200,
        )
    if not api_key or len(api_key) < 8 or len(api_key) > 512:
        return JSONResponse(
            {"ok": False, "error": translate(lang, "errors.probe_invalid_key")},
            status_code=200,
        )
    try:
        parse_http_url(base_url)
        await validate_target_url(base_url)
    except UnsafeTargetError as exc:
        return JSONResponse(
            {"ok": False, "error": _ssrf_error_message(lang, exc)},
            status_code=200,
        )

    payload = await probe_relay(base_url, api_key)
    return JSONResponse(payload)


@app.post("/api/detect")
@app.post("/api/detect/claude")
async def api_detect_claude(
    request: Request,
    base_url: str = Form(...),
    api_key: str = Form(...),
    model: str = Form(...),
    mode: str = Form("full"),
    include_long_context: bool = Form(False),
    include_long_context_extreme: bool = Form(False),
) -> JSONResponse:
    lang = detect_lang(request)
    base_url = base_url.strip()
    api_key = api_key.strip()
    model = model.strip()
    mode = mode.strip().lower()

    _check_detect_rate(request, lang)
    await _validate_submission(base_url, api_key, model, mode, lang)

    deprecated_headers: dict[str, str] = {}
    if request.scope.get("path", "") == "/api/detect":
        deprecated_headers = {
            "Deprecation": "true",
            "Link": f'<{config.BASE_PATH}/api/detect/claude>; rel="successor-version"',
        }
        inferred = _protocol_from_model(model)
        if inferred != "anthropic":
            await _preflight_or_422(request, base_url, api_key, model, inferred, lang)
            try:
                job_id = await jobs.submit(
                    base_url, api_key, model, mode,
                    protocol=inferred,
                    include_long_context=include_long_context,
                    include_long_context_extreme=include_long_context_extreme,
                )
            except jobs.QueueFullError:
                raise HTTPException(status_code=429, detail=translate(lang, "errors.queue_full")) from None
            return JSONResponse(
                {"job_id": job_id, "status_url": f"{config.BASE_PATH}/api/status/{job_id}"},
                headers=deprecated_headers,
            )
    elif _protocol_from_model(model) == "gemini":
        raise HTTPException(
            status_code=400,
            detail=translate(lang, "errors.model_wrong_protocol_gemini"),
        )
    elif _protocol_from_model(model) == "openai":
        raise HTTPException(
            status_code=400,
            detail=translate(lang, "errors.model_wrong_protocol_openai"),
        )

    await _preflight_or_422(request, base_url, api_key, model, "anthropic", lang)
    try:
        job_id = await jobs.submit(
            base_url, api_key, model, mode,
            protocol="anthropic",
            include_long_context=include_long_context,
            include_long_context_extreme=include_long_context_extreme,
        )
    except jobs.QueueFullError:
        raise HTTPException(status_code=429, detail=translate(lang, "errors.queue_full")) from None
    # NOTE: never echo api_key back in the response
    return JSONResponse(
        {"job_id": job_id, "status_url": f"{config.BASE_PATH}/api/status/{job_id}"},
        headers=deprecated_headers,
    )


@app.post("/api/detect/openai")
async def api_detect_openai(
    request: Request,
    base_url: str = Form(...),
    api_key: str = Form(...),
    model: str = Form(...),
    mode: str = Form("standard"),
    include_long_context: bool = Form(False),
    include_long_context_extreme: bool = Form(False),
) -> JSONResponse:
    lang = detect_lang(request)
    base_url = base_url.strip()
    api_key = api_key.strip()
    model = model.strip()
    mode = mode.strip().lower()

    _check_detect_rate(request, lang)
    await _validate_submission(base_url, api_key, model, mode, lang)

    await _preflight_or_422(request, base_url, api_key, model, "openai", lang)
    try:
        job_id = await jobs.submit(
            base_url, api_key, model, mode,
            protocol="openai",
            include_long_context=include_long_context,
            include_long_context_extreme=include_long_context_extreme,
        )
    except jobs.QueueFullError:
        raise HTTPException(status_code=429, detail=translate(lang, "errors.queue_full")) from None
    return JSONResponse({"job_id": job_id, "status_url": f"{config.BASE_PATH}/api/status/{job_id}"})


@app.post("/api/detect/gemini")
async def api_detect_gemini(
    request: Request,
    base_url: str = Form(...),
    api_key: str = Form(...),
    model: str = Form(...),
    mode: str = Form("standard"),
) -> JSONResponse:
    lang = detect_lang(request)
    base_url = base_url.strip()
    api_key = api_key.strip()
    model = model.strip()
    mode = mode.strip().lower()

    _check_detect_rate(request, lang)
    await _validate_submission(base_url, api_key, model, mode, lang)

    await _preflight_or_422(request, base_url, api_key, model, "gemini", lang)
    try:
        job_id = await jobs.submit(base_url, api_key, model, mode, protocol="gemini")
    except jobs.QueueFullError:
        raise HTTPException(status_code=429, detail=translate(lang, "errors.queue_full")) from None
    return JSONResponse({"job_id": job_id, "status_url": f"{config.BASE_PATH}/api/status/{job_id}"})


_JOB_ERROR_KEYS = {
    "interrupted_by_restart": "errors.interrupted",
    "queue_timeout": "errors.queue_timeout",
    "report_too_large": "errors.report_too_large",
}


@app.get("/api/status/{job_id}")
async def api_status(request: Request, job_id: str) -> JSONResponse:
    lang = detect_lang(request)
    j = await jobs.get(job_id)
    if j is None:
        raise HTTPException(status_code=404, detail=translate(lang, "errors.job_not_found"))
    payload = {
        "job_id": j.id,
        "protocol": j.protocol,
        "status": j.status,
        "base_url": j.base_url,
        "target_model": j.target_model,
        "mode": j.mode,
        "created_at": j.created_at,
        "started_at": j.started_at,
        "finished_at": j.finished_at,
    }
    if j.status == "done":
        payload["result_url"] = f"{config.BASE_PATH}/r/{j.id}"
        payload["image_url"] = f"{config.BASE_PATH}/r/{j.id}.jpg"
        payload["json_url"] = f"{config.BASE_PATH}/api/result/{j.id}.json"
    elif j.status == "error":
        err = j.error or ""
        if err in _JOB_ERROR_KEYS:
            err = translate(lang, _JOB_ERROR_KEYS[err])
        payload["error"] = err
    return JSONResponse(payload)


@app.get("/api/result/{job_id}.json")
async def api_result_json(request: Request, job_id: str) -> JSONResponse:
    lang = detect_lang(request)
    j = await jobs.get(job_id)
    if j is None or j.report is None:
        raise HTTPException(status_code=404, detail=translate(lang, "errors.result_not_ready"))
    return JSONResponse(j.report)


@app.get("/r/{job_id}.jpg")
async def result_jpg(request: Request, job_id: str) -> Response:
    lang = detect_lang(request)
    j = await jobs.get(job_id)
    if j is None or j.status != "done" or j.report is None:
        raise HTTPException(status_code=404, detail=translate(lang, "errors.result_not_ready"))

    cache_path = jobs.image_path(job_id, j.protocol, lang)
    if not cache_path.exists():
        png_bytes = render_report_jpg(j.report, lang=lang)
        cache_path.write_bytes(png_bytes)
    return Response(
        content=cache_path.read_bytes(),
        media_type="image/jpeg",
        headers={
            "Content-Disposition": f'inline; filename="wizverify-{job_id}.jpg"',
            "Cache-Control": "public, max-age=86400",
        },
    )


_PROTOCOL_LABELS = {"anthropic": "Claude", "openai": "OpenAI", "gemini": "Gemini"}


def _seo_meta_for_report(report: dict, lang: str = "zh-CN") -> dict[str, str]:
    """Compute localized SEO title + description from a finished report."""
    base_url = str(report.get("base_url") or "")
    domain = base_url
    if "://" in base_url:
        domain = base_url.split("://", 1)[1].split("/", 1)[0]
    domain = domain or translate(lang, "seo.report_domain_fallback")

    protocol = str(report.get("protocol") or "anthropic")
    proto_label = _PROTOCOL_LABELS.get(protocol, protocol)

    model = str(report.get("target_model") or "")
    score = float(report.get("total_score") or 0)
    score_str = f"{score:.0f}"
    verdict = str(report.get("verdict") or "failed")
    verdict_label = translate(lang, f"verdict.{verdict}")
    if verdict_label.startswith("verdict."):
        verdict_label = verdict

    results = report.get("results") or []
    pass_count = sum(1 for r in results if isinstance(r, dict) and r.get("status") == "pass")
    fail_count = sum(1 for r in results if isinstance(r, dict) and r.get("status") == "fail")
    total = len(results)

    if model:
        title = translate(
            lang,
            "seo.report_title_with_model",
            domain=domain,
            proto=proto_label,
            model=model,
            score=score_str,
            verdict=verdict_label,
        )
    else:
        title = translate(
            lang,
            "seo.report_title_no_model",
            domain=domain,
            proto=proto_label,
            score=score_str,
            verdict=verdict_label,
        )
    description = translate(
        lang,
        "seo.report_description",
        domain=domain,
        proto=proto_label,
        model=model,
        score=score_str,
        verdict=verdict_label,
        total=total,
        pass_count=pass_count,
        fail_count=fail_count,
    )
    og_description = translate(
        lang,
        "seo.report_og_description",
        domain=domain,
        score=score_str,
        verdict=verdict_label,
        pass_count=pass_count,
        total=total,
    )
    return {
        "seo_title": title[:155],
        "seo_description": description[:160],
        "seo_og_description": og_description[:155],
    }


@app.get("/r/{job_id}", response_class=HTMLResponse)
async def result_page(request: Request, job_id: str) -> HTMLResponse:
    lang = detect_lang(request)
    j = await jobs.get(job_id)
    if j is None:
        raise HTTPException(status_code=404, detail=translate(lang, "errors.job_not_found"))
    if j.status != "done" or j.report is None:
        return _render(
            request,
            "running.html",
            {"job_id": job_id, "job": j},
            lang=lang,
        )
    base_url = str(j.report.get("base_url") or "")
    domain = leaderboard._extract_domain(base_url)  # noqa: SLF001
    if domain and not leaderboard.is_valid_domain(domain):
        domain = ""
    protocol = str(j.report.get("protocol") or "anthropic")
    detail_data = load_locale(lang).get("result", {}).get("details", {})
    detail_items = detail_data.get(protocol) or detail_data.get("anthropic") or []
    return _render(
        request,
        "result.html",
        {
            "job_id": job_id,
            "report": j.report,
            "rows": _result_rows(j.report, lang),
            "report_notes": _report_notes(j.report, lang),
            "breadcrumb_domain": domain,
            "tier_title": translate(lang, f"tier.{protocol}.title"),
            "tier_message": translate(lang, f"tier.{protocol}.message"),
            "detail_summary": translate(lang, f"result.details.summary_{protocol}"),
            "detail_items": detail_items,
            **_seo_meta_for_report(j.report, lang),
        },
        lang=lang,
    )


@app.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"ok": True, "ts": time.time()})


# ---------------------------------------------------------------------------
# SEO + AI GEO surface — robots.txt / llms.txt / sitemap.xml
# ---------------------------------------------------------------------------


def _replace_site_host(content: str) -> str:
    return content.replace("https://wizverify.example", config.SITE_URL)


@app.get("/robots.txt")
async def robots_txt() -> Response:
    text = _replace_site_host((STATIC_DIR / "robots.txt").read_text(encoding="utf-8"))
    if config.BASE_PATH:
        prefix = config.BASE_PATH
        text = text.replace("Allow: /", f"Allow: {prefix}/")
        text = text.replace("Disallow: /api/", f"Disallow: {prefix}/api/")
        text = text.replace("Disallow: /healthz", f"Disallow: {prefix}/healthz")
        text = text.replace("Disallow: /lang/", f"Disallow: {prefix}/lang/")
    return Response(
        content=text,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/llms.txt")
async def llms_txt() -> Response:
    text = _replace_site_host((STATIC_DIR / "llms.txt").read_text(encoding="utf-8"))
    return Response(
        content=text,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


_STATIC_SITEMAP_URLS = [
    ("/", "weekly", "1.0", "hub.html"),
    ("/claude", "weekly", "0.9", "index.html"),
    ("/openai", "weekly", "0.9", "openai.html"),
    ("/gemini", "weekly", "0.9", "gemini.html"),
    ("/leaderboard", "daily", "0.85", "leaderboard.html"),
    ("/faq", "monthly", "0.8", "faq.html"),
]

_SITEMAP_REPORT_DIRS = [
    Path(config.JOBS_DIR) / "anthropic",
    Path(config.JOBS_DIR) / "openai",
    Path(config.JOBS_DIR) / "gemini",
    Path(config.JOBS_DIR),  # legacy top-level
]


def _template_lastmod(filename: str) -> str:
    try:
        mtime = (TEMPLATE_DIR / filename).stat().st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d")


@app.get("/sitemap.xml")
async def sitemap_xml() -> Response:
    relays, _ = leaderboard.aggregate()
    relay_last_checked = [r.last_checked for r in relays if r.last_checked]
    leaderboard_lastmod = (
        max(relay_last_checked).strftime("%Y-%m-%d")
        if relay_last_checked else ""
    )

    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    site_url = config.SITE_URL

    for loc_path, freq, prio, tpl in _STATIC_SITEMAP_URLS:
        loc = site_url + loc_path
        if loc_path == "/leaderboard":
            lastmod = leaderboard_lastmod or _template_lastmod(tpl)
        else:
            lastmod = _template_lastmod(tpl)
        line = f"  <url><loc>{loc}</loc>"
        if lastmod:
            line += f"<lastmod>{lastmod}</lastmod>"
        line += f"<changefreq>{freq}</changefreq><priority>{prio}</priority></url>"
        lines.append(line)

    seen: set[str] = set()
    for dir_path in _SITEMAP_REPORT_DIRS:
        if not dir_path.is_dir():
            continue
        for json_path in sorted(dir_path.glob("*.json")):
            job_id = json_path.stem
            if job_id in seen or not jobs._valid_job_id(job_id):  # noqa: SLF001
                continue
            seen.add(job_id)
            try:
                lastmod = datetime.fromtimestamp(
                    json_path.stat().st_mtime, tz=timezone.utc
                ).strftime("%Y-%m-%d")
            except OSError:
                continue
            lines.append(
                f"  <url><loc>{site_url}/r/{job_id}</loc>"
                f"<lastmod>{lastmod}</lastmod>"
                f"<changefreq>monthly</changefreq>"
                f"<priority>0.6</priority></url>"
            )

    for r in relays:
        if not leaderboard.is_valid_domain(r.domain):
            continue
        line = f"  <url><loc>{site_url}/leaderboard/{r.domain}</loc>"
        if r.last_checked:
            line += f"<lastmod>{r.last_checked.strftime('%Y-%m-%d')}</lastmod>"
        line += "<changefreq>weekly</changefreq><priority>0.75</priority></url>"
        lines.append(line)

    lines.append("</urlset>\n")
    return Response(
        content="\n".join(lines),
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=600"},
    )


# ---------------------------------------------------------------------------
# Report rendering helpers (localized)
# ---------------------------------------------------------------------------


_DETECTOR_DISPLAY = {
    "anthropic": [
        ("identity", "身份一致性"),
        ("behavioral_signature", "行为签名验证"),
        ("thinking_signature", "思维签名验证"),
        ("consistency", "模型一致性"),
        ("knowledge", "知识准确度"),
        ("pdf", "PDF 文档识别"),
        ("structured_output", "结构化输出"),
        ("protocol", "协议规范性"),
        ("integrity", "响应完整性"),
        ("token_usage", "Token 用量"),
        ("message_id", "消息标识规范"),
        ("long_context", "长上下文真实性"),
    ],
    "openai": [
        ("basic_request", "基础请求"),
        ("model_consistency", "模型一致性"),
        ("function_calling", "函数调用"),
        ("structured_output", "结构化输出"),
        ("protocol", "协议规范性"),
        ("integrity", "流式一致性"),
        ("token_billing", "Token 计费"),
        ("long_context", "长上下文真实性"),
    ],
    "gemini": [
        ("basic_request", "基础请求"),
        ("model_info", "模型响应形状"),
        ("function_calling", "函数调用"),
        ("structured_output", "结构化输出"),
        ("protocol", "协议规范性"),
        ("integrity", "流式一致性"),
        ("token_usage", "Token 用量"),
    ],
}


def _result_rows(report: dict, lang: str = "zh-CN") -> list[dict]:
    by_name = {
        r.get("name"): r for r in report.get("results") or []
        if isinstance(r, dict)
    }
    out = []
    protocol = str(report.get("protocol") or "anthropic")
    display = _DETECTOR_DISPLAY.get(protocol, _DETECTOR_DISPLAY["anthropic"])
    for name, fallback_label in display:
        r = by_name.get(name) or {"status": "skip", "score": 0.0}
        status = str(r.get("status") or "skip")
        score = float(r.get("score") or 0.0)
        label_key = f"detector.{protocol}.{name}"
        label = translate(lang, label_key)
        if label == label_key:
            label = fallback_label
        if status == "pass":
            label_short, css = translate(lang, "status.pass"), "ok"
        elif status == "skip" and name == "long_context":
            label_short, css = translate(lang, "status.disabled"), "muted"
        elif status == "skip" and name in {"token_billing", "token_usage"}:
            label_short, css = translate(lang, "status.unknown"), "muted"
        elif status == "skip":
            label_short, css = translate(lang, "status.skip"), "muted"
        elif status == "error":
            label_short, css = translate(lang, "status.error"), "fail"
        elif score >= 70:
            label_short, css = translate(lang, "status.warn"), "warn"
        else:
            label_short, css = translate(lang, "status.fail"), "fail"
        out.append({
            "name": name,
            "label": label,
            "status": status,
            "label_short": label_short,
            "css": css,
            "score": score,
        })
    return out


def _evaluation_zh(details: dict, lang: str) -> str:
    if lang == "zh-CN":
        return str(details.get("evaluation_zh") or "")
    return ""


def _report_notes(report: dict, lang: str = "zh-CN") -> list[dict[str, str]]:
    protocol = str(report.get("protocol") or "anthropic")
    if protocol == "gemini":
        return _gemini_report_notes(report, lang)
    if protocol == "anthropic":
        return _anthropic_report_notes(report, lang)
    if protocol != "openai":
        return []

    results = {
        r.get("name"): r for r in report.get("results") or []
        if isinstance(r, dict)
    }
    notes: list[dict[str, str]] = []

    structured = results.get("structured_output") or {}
    sd = structured.get("details") if isinstance(structured.get("details"), dict) else {}
    if structured.get("status") != "pass":
        text = str(sd.get("response_text") or "").strip().replace("\n", " ")
        if len(text) > 180:
            text = text[:180] + "..."
        markdown_seen = bool(sd.get("markdown_json_seen"))
        if markdown_seen:
            message = translate(lang, "notes.openai_structured_markdown")
        else:
            message = translate(lang, "notes.openai_structured_no_json")
        if text:
            message += translate(lang, "notes.openai_structured_snippet", text=text)
        notes.append({
            "title": translate(lang, "notes.openai_structured_title"),
            "body": message,
        })

    protocol_result = results.get("protocol") or {}
    pd = (
        protocol_result.get("details")
        if isinstance(protocol_result.get("details"), dict)
        else {}
    )
    issue_codes: set[str] = set()
    for issue in pd.get("issues") or []:
        if isinstance(issue, dict) and isinstance(issue.get("code"), str):
            issue_codes.add(issue["code"])
    impersonation_codes = issue_codes & {
        "usage_contains_claude_fields",
        "usage_contains_gemini_fields",
        "usage_source_non_openai",
    }
    if impersonation_codes:
        notes.append({
            "title": translate(lang, "notes.openai_impersonation_title"),
            "body": translate(lang, "notes.openai_impersonation_body"),
        })
    elif "usage_mixed_token_fields" in issue_codes:
        notes.append({
            "title": translate(lang, "notes.openai_adapter_title"),
            "body": translate(lang, "notes.openai_adapter_body"),
        })

    token_billing = results.get("token_billing") or {}
    td = (
        token_billing.get("details")
        if isinstance(token_billing.get("details"), dict)
        else {}
    )
    if token_billing:
        if token_billing.get("status") == "skip":
            notes.append({
                "title": translate(lang, "notes.token_unknown_title"),
                "body": translate(lang, "notes.openai_token_unknown_body"),
            })
        elif token_billing.get("status") != "pass":
            notes.append({
                "title": translate(lang, "notes.openai_token_risk_title"),
                "body": _evaluation_zh(td, lang)
                or translate(lang, "notes.openai_token_risk_fallback"),
            })
    return notes


def _anthropic_report_notes(report: dict, lang: str = "zh-CN") -> list[dict[str, str]]:
    results = {
        r.get("name"): r for r in report.get("results") or []
        if isinstance(r, dict)
    }
    token_usage = results.get("token_usage") or {}
    td = (
        token_usage.get("details")
        if isinstance(token_usage.get("details"), dict)
        else {}
    )
    if not token_usage:
        return []
    if token_usage.get("status") == "skip":
        return [{
            "title": translate(lang, "notes.token_unknown_title"),
            "body": translate(lang, "notes.anthropic_token_unknown_body"),
        }]
    if token_usage.get("status") != "pass":
        return [{
            "title": translate(lang, "notes.anthropic_token_risk_title"),
            "body": _evaluation_zh(td, lang)
            or translate(lang, "notes.anthropic_token_risk_fallback"),
        }]
    return []


def _gemini_report_notes(report: dict, lang: str = "zh-CN") -> list[dict[str, str]]:
    results = {
        r.get("name"): r for r in report.get("results") or []
        if isinstance(r, dict)
    }
    notes: list[dict[str, str]] = []

    structured = results.get("structured_output") or {}
    sd = structured.get("details") if isinstance(structured.get("details"), dict) else {}
    if structured.get("status") != "pass":
        notes.append({
            "title": translate(lang, "notes.gemini_structured_title"),
            "body": _evaluation_zh(sd, lang)
            or translate(lang, "notes.gemini_structured_fallback"),
        })

    token_usage = results.get("token_usage") or {}
    td = (
        token_usage.get("details")
        if isinstance(token_usage.get("details"), dict)
        else {}
    )
    if token_usage and token_usage.get("status") != "pass":
        notes.append({
            "title": translate(lang, "notes.gemini_token_risk_title"),
            "body": _evaluation_zh(td, lang)
            or translate(lang, "notes.gemini_token_fallback"),
        })

    integrity = results.get("integrity") or {}
    idetails = (
        integrity.get("details")
        if isinstance(integrity.get("details"), dict)
        else {}
    )
    if integrity and integrity.get("status") != "pass":
        notes.append({
            "title": translate(lang, "notes.gemini_integrity_title"),
            "body": _evaluation_zh(idetails, lang)
            or translate(lang, "notes.gemini_integrity_fallback"),
        })

    if not notes:
        notes.append({
            "title": translate(lang, "notes.gemini_good_title"),
            "body": translate(lang, "notes.gemini_good_body"),
        })
    return notes
