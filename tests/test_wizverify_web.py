"""Branding, i18n and production-hardening tests for WizVerify."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from relay_detector.core.models import DetectorResult, PerformanceMetrics, UsageMetrics
from web import config, jobs, ratelimit, server
from web.i18n import load_locale, translate
from web.probe import clear_cache
from web.server import app


@pytest.fixture(autouse=True)
def _reset_rate_and_probe_cache():
    ratelimit.reset()
    clear_cache()
    yield
    ratelimit.reset()
    clear_cache()


@pytest.fixture()
def isolated_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake = tmp_path / "jobs"
    fake.mkdir()
    monkeypatch.setattr(jobs, "JOBS_DIR", fake)
    monkeypatch.setattr(jobs, "_JOBS", {})
    monkeypatch.setattr(jobs, "_MAX_QUEUE", 4)
    return fake


@pytest.fixture()
def client(isolated_jobs: Path):
    with TestClient(app) as c:
        yield c


class _Outcome:
    def __init__(self, results=None):
        self.results = results or [
            DetectorResult(
                name="identity", display_name="Identity", status="pass",
                score=100, weight=0.05,
                details={"response_text": "I am Claude by Anthropic"},
            ),
            DetectorResult(
                name="thinking_signature", display_name="Thinking", status="pass",
                score=100, weight=0.25, details={"signature_len": 1200},
            ),
        ]
        self.performance = PerformanceMetrics(
            total_latency_ms=1200, ttft_ms=300,
            usage=UsageMetrics(input_tokens=100, output_tokens=20),
        )


def _patch_runner(monkeypatch, runner):
    monkeypatch.setattr(jobs, "_run_anthropic", runner)


def _patch_api_guards(monkeypatch):
    async def fake_alive(*args, **kwargs):
        return True, None

    async def fake_validate(url):
        return None

    monkeypatch.setattr(server, "probe_model_alive", fake_alive)
    monkeypatch.setattr(server, "validate_target_url", fake_validate)


def _wait_job(client, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        r = client.get(f"/api/status/{job_id}")
        if r.status_code == 200:
            last = r.json()
            if last.get("status") in ("done", "error"):
                return last
        time.sleep(0.03)
    raise AssertionError(f"job did not finish: {last}")


def _sample_report(**overrides) -> dict:
    report = {
        "protocol": "anthropic",
        "tier": "cryptographic",
        "tier_title": "加密级验证",
        "tier_message": "Claude thinking signature 来自 Anthropic 服务端签名。",
        "base_url": "https://relay.example.com/v1",
        "api_key_masked": "sk-sec••••••90",
        "target_model": "claude-sonnet-4-6",
        "mode": "standard",
        "timestamp": datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat(),
        "total_score": 88.0,
        "verdict": "passed",
        "results": [
            {"name": "identity", "status": "pass", "score": 100.0, "details": {}},
            {"name": "thinking_signature", "status": "pass", "score": 100.0, "details": {}},
            {
                "name": "token_usage",
                "status": "fail",
                "score": 40.0,
                "details": {"evaluation_zh": "统计不自洽 <script>alert(1)</script>"},
            },
        ],
        "performance": {
            "total_latency_ms": 4200,
            "ttft_ms": 800,
            "usage": {"input_tokens": 1200, "output_tokens": 300},
        },
        "summary": "",
        "run_error": None,
        "self_reported_identity": None,
        "detected_non_anthropic_brands": [],
    }
    report.update(overrides)
    return report


# ---------------------------------------------------------------------------
# Locale / brand resource checks
# ---------------------------------------------------------------------------


def _structure(node, prefix=""):
    out = set()
    if isinstance(node, dict):
        for k, v in node.items():
            out.add(prefix + k)
            if isinstance(v, dict):
                out |= _structure(v, prefix + k + ".")
            elif isinstance(v, list):
                out.add(prefix + k + "[]")
                if v and isinstance(v[0], dict):
                    out |= _structure(v[0], prefix + k + "[].")
    elif isinstance(node, list):
        out.add(prefix + "[]")
        if node and isinstance(node[0], dict):
            out |= _structure(node[0], prefix + "[].")
    return out


def test_locale_files_share_structure_and_have_no_cjk_outside_zh():
    zh = load_locale("zh-CN")
    base_keys = _structure(zh)
    for lang in ("en", "ru"):
        data = load_locale(lang)
        assert _structure(data) == base_keys, f"{lang} locale structure differs"
        text = json.dumps(data, ensure_ascii=False)
        leftover = re.findall(r"[\u4e00-\u9fff]+", text)
        assert leftover == [], f"{lang} still contains CJK text: {leftover[:5]}"
    # Russian must actually be Cyrillic and FAQ anchors stay identical.
    ru_text = json.dumps(load_locale("ru"), ensure_ascii=False)
    assert re.search(r"[А-Яа-я]", ru_text)
    ids = {
        (c["id"], tuple(e["id"] for e in c["entries"]))
        for c in zh["faq"]["categories"]
    }
    for lang in ("en", "ru"):
        other = {
            (c["id"], tuple(e["id"] for e in c["entries"]))
            for c in load_locale(lang)["faq"]["categories"]
        }
        assert other == ids


def test_no_old_brand_in_primary_user_facing_assets():
    for path in Path("web/templates").glob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\bVeridrop\b", text), f"old brand in {path}"
    app_js = Path("web/static/app.js").read_text(encoding="utf-8")
    assert "veridrop" not in app_js.lower()
    css = Path("web/static/style.css").read_text(encoding="utf-8")
    assert "veridrop" not in css.lower()
    favicon = Path("web/static/favicon.svg").read_text(encoding="utf-8")
    assert "<circle" not in favicon  # old circle-check mark removed
    assert Path("web/static/logo.svg").is_file()
    assert Path("web/static/og-image.png").is_file()
    assert Path("LICENSE").is_file()
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in Path("LICENSE").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# i18n pages / switching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,expected_lang,marker",
    [
        ("/", "zh-CN", "AI API 中转站真假检测"),
        ("/en/", "en", "AI API Relay Verification"),
        ("/ru/", "ru", "Проверка подлинности AI API-ретрансляторов"),
        ("/en/claude", "en", "Is this Claude API relay genuinely native"),
        ("/ru/openai", "ru", "OpenAI / GPT-ретранслятора"),
        ("/en/gemini", "en", "Gemini API relay verification"),
        ("/ru/faq", "ru", "Частые вопросы"),
        ("/en/leaderboard", "en", "AI API Relay Leaderboard"),
        ("/ru/source", "ru", "Получить исходный код WizVerify"),
    ],
)
def test_pages_render_in_all_languages(client, path, expected_lang, marker):
    r = client.get(path)
    assert r.status_code == 200, path
    assert f'<html lang="{expected_lang}">' in r.text
    assert marker in r.text
    if expected_lang != "zh-CN":
        leftover = [x for x in re.findall(r"[\u4e00-\u9fff]+", r.text) if x != "中文"]
        assert leftover == [], f"CJK leak on {path}: {leftover[:5]}"
    if expected_lang == "zh-CN":
        assert "Veridrop" not in r.text
        assert "canarybyte/veridrop" in r.text  # upstream attribution preserved


def test_language_switching_sets_cookie_and_preserves_path(client):
    r = client.get("/claude?lang=en", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/claude"
    assert "wv_lang=en" in r.headers["set-cookie"]
    assert '<html lang="en">' in client.get("/claude").text

    r = client.get("/lang/ru?next=/r/fixedjob01", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/r/fixedjob01"
    assert "wv_lang=ru" in r.headers["set-cookie"]
    assert '<html lang="ru">' in client.get("/claude").text

    # Open-redirect attempts fall back to home.
    r = client.get("/lang/en?next=//evil.example", follow_redirects=False)
    assert r.headers["location"] == "/"

    # Prefix URLs override the cookie for that request and set it.
    c2 = TestClient(app)
    c2.cookies.clear()
    r = c2.get("/en/openai")
    assert '<html lang="en">' in r.text
    assert 'href="/en/claude"' in r.text
    assert "wv_lang=en" in r.headers.get("set-cookie", "")


def test_report_page_localized_same_id_and_xss_safe(client, isolated_jobs):
    job_id = "fixedjob01"
    d = isolated_jobs / "anthropic"
    d.mkdir(parents=True, exist_ok=True)
    report = _sample_report(target_model='<script>alert(2)</script>')
    (d / f"{job_id}.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8"
    )

    zh = client.get(f"/r/{job_id}", headers={"Accept-Language": "zh-CN"})
    assert zh.status_code == 200
    assert "<h1>检测结果</h1>" in zh.text
    assert "<script>alert(2)</script>" not in zh.text
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in zh.text
    assert "<script>alert(1)</script>" not in zh.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in zh.text

    en = client.get(f"/r/{job_id}", headers={"Accept-Language": "en"})
    assert en.status_code == 200
    assert "<h1>Check result</h1>" in en.text
    assert "Cryptographic-level verification" in en.text
    assert "统计不自洽" not in en.text
    assert [x for x in re.findall(r"[\u4e00-\u9fff]+", en.text) if x != "中文"] == []

    ru = client.get(f"/r/{job_id}", headers={"Accept-Language": "ru"})
    assert ru.status_code == 200
    assert "<h1>Результат проверки</h1>" in ru.text
    assert "Криптографическая проверка" in ru.text
    assert [x for x in re.findall(r"[\u4e00-\u9fff]+", ru.text) if x != "中文"] == []

    # Switching language keeps the same report id and URL.
    sw = client.get(f"/lang/en?next=/r/{job_id}", follow_redirects=False)
    assert sw.headers["location"] == f"/r/{job_id}"
    r = client.get(f"/r/{job_id}")
    assert "<h1>Check result</h1>" in r.text
    assert job_id in r.text

    # Downloadable JPG works and is cached per language.
    jpg = client.get(f"/r/{job_id}.jpg")
    assert jpg.status_code == 200 and jpg.headers["content-type"] == "image/jpeg"
    assert jpg.content[:2] == b"\xff\xd8"
    jpg_en = client.get(f"/en/r/{job_id}.jpg")
    assert jpg_en.status_code == 200 and jpg_en.content[:2] == b"\xff\xd8"


# ---------------------------------------------------------------------------
# Headers / SSRF / request limits
# ---------------------------------------------------------------------------


def test_security_headers_and_body_size_limit(client):
    r = client.get("/")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert "default-src 'self'" in r.headers.get("content-security-policy", "")
    assert "frame-ancestors 'none'" in r.headers.get("content-security-policy", "")
    assert r.headers.get("referrer-policy")
    assert "no-cache" in r.headers.get("cache-control", "")


def test_body_size_limit_triggers_413(client):
    r = client.post(
        "/api/detect/claude",
        headers={"Accept-Language": "en"},
        data={
            "base_url": "https://relay.example.com/" + "a" * 70_000,
            "api_key": "sk-1234567890",
            "model": "claude-sonnet-4-6",
            "mode": "quick",
        },
    )
    assert r.status_code == 413
    assert "too large" in r.json()["detail"].lower()


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/v1",
        "http://169.254.169.254/latest",
        "http://10.0.0.5/v1",
        "http://192.168.1.9/v1",
        "http://[::1]:8000/v1",
        "http://localhost:8000/v1",
        "http://metadata.google.internal/",
        "http://user:pass@relay.example.com/v1",
        "ftp://relay.example.com/v1",
    ],
)
def test_detect_endpoint_blocks_ssrf_targets(client, monkeypatch, url):
    monkeypatch.setattr(config, "DETECT_RATE_LIMIT", 100)
    called = {"submit": False}

    async def fail_submit(*a, **k):
        called["submit"] = True
        raise AssertionError("submit must not be reached")

    monkeypatch.setattr(jobs, "submit", fail_submit)
    r = client.post(
        "/api/detect/claude",
        headers={"Accept-Language": "en"},
        data={
            "base_url": url,
            "api_key": "sk-1234567890",
            "model": "claude-sonnet-4-6",
            "mode": "quick",
        },
    )
    assert r.status_code == 400, r.text
    assert called["submit"] is False
    assert r.json()["detail"]


def test_probe_blocks_ssrf_without_contacting_target(client, monkeypatch):
    async def fail_probe(*a, **k):
        raise AssertionError("probe_relay must not be called for blocked targets")

    monkeypatch.setattr(server, "probe_relay", fail_probe)
    r = client.post(
        "/api/probe",
        headers={"Accept-Language": "en"},
        data={"base_url": "http://127.0.0.1:8000/v1", "api_key": "sk-1234567890"},
    )
    assert r.status_code == 200
    payload = r.json()
    assert payload["ok"] is False
    assert "blocked" in payload["error"].lower()


def test_dns_failure_returns_localized_error(client, monkeypatch):
    from relay_detector.netguard import UnsafeTargetError

    async def fail_validate(url):
        raise UnsafeTargetError("dns_failed", "DNS resolution failed")

    monkeypatch.setattr(server, "validate_target_url", fail_validate)
    monkeypatch.setattr(config, "DETECT_RATE_LIMIT", 100)
    r = client.post(
        "/api/detect/claude",
        headers={"Accept-Language": "en"},
        data={
            "base_url": "https://does-not-resolve.example/v1",
            "api_key": "sk-1234567890",
            "model": "claude-sonnet-4-6",
            "mode": "quick",
        },
    )
    assert r.status_code == 400
    assert "resolve" in r.json()["detail"].lower()


# ---------------------------------------------------------------------------
# API key handling / job hardening
# ---------------------------------------------------------------------------


def test_api_key_never_persisted_or_echoed(client, isolated_jobs, monkeypatch):
    _patch_api_guards(monkeypatch)
    raw_key = "sk-SECRETVALUE9876543210"
    _patch_runner(monkeypatch, lambda *a, **k: asyncio.sleep(0, result=_Outcome()))

    r = client.post(
        "/api/detect/claude",
        data={
            "base_url": "https://relay.example.com/v1?token=should-not-leak",
            "api_key": raw_key,
            "model": "claude-sonnet-4-6",
            "mode": "standard",
        },
    )
    assert r.status_code == 200
    assert raw_key not in r.text
    job_id = r.json()["job_id"]
    status = _wait_job(client, job_id)
    assert status["status"] == "done"
    assert "token=should-not-leak" not in status["base_url"]

    report = client.get(f"/api/result/{job_id}.json").json()
    assert raw_key not in json.dumps(report, ensure_ascii=False)
    assert "token=should-not-leak" not in report["base_url"]
    assert raw_key not in client.get(f"/r/{job_id}").text
    assert raw_key not in client.get(f"/api/status/{job_id}").text
    assert raw_key not in client.get(f"/r/{job_id}.jpg").content.decode("latin-1", errors="ignore")

    for p in isolated_jobs.rglob("*"):
        if p.is_file():
            data = p.read_text(encoding="utf-8", errors="ignore")
            assert raw_key not in data, f"raw key persisted in {p}"
            assert "SECRETVALUE" not in data, f"key fragment persisted in {p}"

    # Errors are redacted before being stored in job state / meta files.
    async def boom(*a, **k):
        raise RuntimeError(f"upstream failure with key {raw_key}")

    _patch_runner(monkeypatch, boom)
    r = client.post(
        "/api/detect/claude",
        data={
            "base_url": "https://relay.example.com/v1",
            "api_key": raw_key,
            "model": "claude-sonnet-4-6",
            "mode": "quick",
        },
    )
    job_id2 = r.json()["job_id"]
    status2 = _wait_job(client, job_id2)
    assert status2["status"] == "error"
    assert raw_key not in status2["error"]
    assert "[REDACTED]" in status2["error"]
    for p in isolated_jobs.rglob("*"):
        if p.is_file():
            data = p.read_text(encoding="utf-8", errors="ignore")
            assert raw_key not in data


@pytest.mark.asyncio
async def test_report_size_limit_and_hard_timeout(isolated_jobs, monkeypatch):
    async def fake_ok(*a, **k):
        return _Outcome()

    _patch_runner(monkeypatch, fake_ok)
    monkeypatch.setattr(config, "MAX_REPORT_BYTES", 50)
    monkeypatch.setattr(config, "JOB_HARD_TIMEOUT_S", 5.0)
    jid = await jobs.submit("https://relay.example.com", "sk-1234567890", "claude-sonnet-4-6", "quick")
    for _ in range(100):
        j = await jobs.get(jid)
        if j and j.status in ("done", "error"):
            break
        await asyncio.sleep(0.02)
    assert j.status == "error"
    assert "report_too_large" in (j.error or "")
    assert not list((isolated_jobs / "anthropic").glob("*.json"))

    # Restore cap and verify hard timeout bounds a hanging runner.
    monkeypatch.setattr(config, "MAX_REPORT_BYTES", 2_000_000)
    monkeypatch.setattr(config, "JOB_HARD_TIMEOUT_S", 0.05)

    async def hang(*a, **k):
        await asyncio.sleep(5)

    _patch_runner(monkeypatch, hang)
    jid2 = await jobs.submit("https://relay.example.com", "sk-1234567890", "claude-sonnet-4-6", "quick")
    start = time.monotonic()
    for _ in range(200):
        j2 = await jobs.get(jid2)
        if j2 and j2.status in ("done", "error"):
            break
        await asyncio.sleep(0.02)
    assert time.monotonic() - start < 2.0
    assert j2.status == "error"
    assert "Timeout" in (j2.error or "")
    stats = await jobs.queue_stats()
    assert stats["running"] == 0
    # Semaphore was released: a subsequent job can still run.
    monkeypatch.setattr(config, "JOB_HARD_TIMEOUT_S", 5.0)
    _patch_runner(monkeypatch, fake_ok)
    jid3 = await jobs.submit("https://relay.example.com", "sk-1234567890", "claude-sonnet-4-6", "quick")
    for _ in range(100):
        j3 = await jobs.get(jid3)
        if j3 and j3.status in ("done", "error"):
            break
        await asyncio.sleep(0.02)
    assert j3.status == "done"


@pytest.mark.asyncio
async def test_queue_limit_rejects_overflow_and_accepts_after_release(isolated_jobs, monkeypatch):
    gate = asyncio.Event()

    async def slow(*a, **k):
        await gate.wait()
        return _Outcome()

    _patch_runner(monkeypatch, slow)
    monkeypatch.setattr(jobs, "_MAX_QUEUE", 0)
    jid = await jobs.submit("https://relay.example.com", "sk-1234567890", "claude-sonnet-4-6", "quick")
    for _ in range(100):
        stats = await jobs.queue_stats()
        if stats["running"] == 1:
            break
        await asyncio.sleep(0.01)
    assert stats["running"] == 1
    with pytest.raises(jobs.QueueFullError):
        await jobs.submit("https://relay.example.com", "sk-1234567890", "claude-sonnet-4-6", "quick")
    gate.set()
    for _ in range(100):
        j = await jobs.get(jid)
        if j and j.status in ("done", "error"):
            break
        await asyncio.sleep(0.02)
    assert j.status == "done"
    jid2 = await jobs.submit("https://relay.example.com", "sk-1234567890", "claude-sonnet-4-6", "quick")
    for _ in range(100):
        j2 = await jobs.get(jid2)
        if j2 and j2.status in ("done", "error"):
            break
        await asyncio.sleep(0.02)
    assert j2.status == "done"


def test_interrupted_job_is_reported_after_restart(isolated_jobs):
    job = jobs.Job(
        id="recover01",
        protocol="anthropic",
        status="running",
        base_url="https://relay.example.com",
        target_model="claude-sonnet-4-6",
        mode="quick",
    )
    jobs._write_meta(job)
    with TestClient(app) as client:
        r = client.get("/api/status/recover01", headers={"Accept-Language": "en"})
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "error"
        assert data["error"] == translate("en", "errors.interrupted")
        page = client.get("/r/recover01")
        assert page.status_code == 200
        assert "recover01" in page.text
        assert client.get("/api/status/not-a-valid-id").status_code == 404
        assert client.get("/api/status/..%2F..%2Fetc").status_code in (404, 400)


def test_retention_cleanup_deletes_only_expired_files(isolated_jobs):
    proto = isolated_jobs / "anthropic"
    proto.mkdir(parents=True, exist_ok=True)
    old_report = proto / "oldjob01.json"
    old_jpg = proto / "oldjob01.jpg"
    new_report = proto / "newjob01.json"
    for p in (old_report, old_jpg, new_report):
        p.write_text("{}", encoding="utf-8")
    old_ts = time.time() - 10 * 86400
    os.utime(old_report, (old_ts, old_ts))
    os.utime(old_jpg, (old_ts, old_ts))

    assert jobs.cleanup_expired_reports(retention_days=0) == 0
    assert old_report.exists() and old_jpg.exists()

    deleted = jobs.cleanup_expired_reports(retention_days=1)
    assert deleted == 2
    assert not old_report.exists() and not old_jpg.exists()
    assert new_report.exists()


def test_reporting_endpoints_do_not_leak_environment(client):
    r = client.get("/healthz")
    assert r.json()["ok"] is True
    r = client.get("/robots.txt")
    assert "wizverify.example" in r.text or config.SITE_URL in r.text
    assert "veridrop.org" not in r.text
    r = client.get("/llms.txt")
    assert "WizVerify" in r.text and "veridrop.org" not in r.text


# ---------------------------------------------------------------------------
# Subpath deployment (WIZVERIFY_SITE_URL=https://<domain>/benchmark)
# ---------------------------------------------------------------------------


@pytest.fixture()
def subpath_site(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "SITE_URL", "https://example.com/benchmark")
    monkeypatch.setattr(config, "BASE_PATH", "/benchmark")


@pytest.mark.parametrize(
    "site_url,expected",
    [
        ("https://example.com", ""),
        ("https://example.com/", ""),
        ("https://example.com/benchmark", "/benchmark"),
        ("https://example.com/benchmark/", "/benchmark"),
        ("https://example.com/a/b/", "/a/b"),
        ("", ""),
    ],
)
def test_extract_base_path(site_url, expected):
    assert config._extract_base_path(site_url) == expected


def test_subpath_pages_emit_prefixed_links_and_metadata(client, subpath_site):
    r = client.get("/")
    assert r.status_code == 200
    assert '<link rel="canonical" href="https://example.com/benchmark/" />' in r.text
    assert '<meta property="og:url" content="https://example.com/benchmark/" />' in r.text
    assert 'content="https://example.com/benchmark/static/og-image.png"' in r.text
    assert 'href="/benchmark/static/style.css?' in r.text
    assert 'href="/benchmark/static/favicon.svg"' in r.text
    assert 'src="/benchmark/static/app.js?' in r.text
    assert 'window.WV_BASE_PATH = "/benchmark";' in r.text
    assert 'href="/benchmark/claude"' in r.text
    assert "/benchmark/benchmark" not in r.text

    r = client.get("/claude")
    assert r.status_code == 200
    assert '<link rel="canonical" href="https://example.com/benchmark/claude" />' in r.text
    assert '<meta property="og:url" content="https://example.com/benchmark/claude" />' in r.text
    assert 'data-endpoint="/benchmark/api/detect/claude"' in r.text
    assert (
        'href="/benchmark/lang/en?next=%2Fbenchmark%2Fclaude"'
        in r.text
    )
    assert 'href="/benchmark/lang/ru?next=%2Fbenchmark%2Fclaude"' in r.text

    for path in ("/openai", "/gemini"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert f'data-endpoint="/benchmark/api/detect/{path[1:]}"' in r.text

    r = client.get("/leaderboard")
    assert r.status_code == 200
    assert '<link rel="canonical" href="https://example.com/benchmark/leaderboard" />' in r.text
    assert '<meta property="og:url" content="https://example.com/benchmark/leaderboard" />' in r.text
    assert "/benchmark/benchmark" not in r.text


def test_subpath_accepts_prefixed_requests_and_language_redirects(client, subpath_site):
    assert client.get("/benchmark").status_code == 200
    assert client.get("/benchmark/static/style.css").status_code == 200
    assert client.get("/benchmark/static/app.js").status_code == 200

    r = client.get("/benchmark/claude")
    assert r.status_code == 200
    assert '<link rel="canonical" href="https://example.com/benchmark/claude" />' in r.text
    assert 'href="/benchmark/claude"' in r.text
    assert 'data-endpoint="/benchmark/api/detect/claude"' in r.text

    r = client.get("/benchmark/en/claude")
    assert r.status_code == 200
    assert '<html lang="en">' in r.text
    assert 'href="/benchmark/en/claude"' in r.text
    assert 'data-endpoint="/benchmark/api/detect/claude"' in r.text

    r = client.get("/claude?lang=en", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/benchmark/claude"

    r = client.get("/benchmark/claude?lang=en", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/benchmark/claude"

    r = client.get("/lang/ru?next=/r/fixedjob01", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/benchmark/r/fixedjob01"

    r = client.get("/benchmark/lang/ru?next=/benchmark/r/fixedjob01", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/benchmark/r/fixedjob01"

    r = client.get("/lang/en?next=//evil.example", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/benchmark/"

    r = client.get("/lang/en?next=/benchmark/lang/en", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/benchmark/"


def test_subpath_api_and_seo_urls(client, subpath_site, monkeypatch):
    _patch_api_guards(monkeypatch)
    _patch_runner(monkeypatch, lambda *a, **k: asyncio.sleep(0, result=_Outcome()))
    payload = {
        "base_url": "https://relay.example.com/v1",
        "api_key": "sk-test-1234567890",
        "model": "claude-sonnet-4-6",
        "mode": "quick",
    }

    r = client.post("/benchmark/api/detect/claude", data=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    job_id = body["job_id"]
    assert body["status_url"] == f"/benchmark/api/status/{job_id}"

    status = _wait_job(client, job_id)
    assert status["status"] == "done"
    assert status["result_url"] == f"/benchmark/r/{job_id}"
    assert status["image_url"] == f"/benchmark/r/{job_id}.jpg"
    assert status["json_url"] == f"/benchmark/api/result/{job_id}.json"

    prefixed_status = client.get(f"/benchmark/api/status/{job_id}")
    assert prefixed_status.status_code == 200
    assert prefixed_status.json()["result_url"] == f"/benchmark/r/{job_id}"
    assert client.get(f"/benchmark/r/{job_id}").status_code == 200
    assert client.get(f"/benchmark/api/result/{job_id}.json").status_code == 200

    deprecated = client.post("/api/detect", data=payload)
    assert deprecated.status_code == 200, deprecated.text
    assert deprecated.headers["link"] == (
        '</benchmark/api/detect/claude>; rel="successor-version"'
    )
    assert deprecated.json()["status_url"].startswith("/benchmark/api/status/")

    robots = client.get("/benchmark/robots.txt")
    assert robots.status_code == 200
    assert "Allow: /benchmark/" in robots.text
    assert "Disallow: /benchmark/api/" in robots.text
    assert "Disallow: /benchmark/healthz" in robots.text
    assert "Disallow: /benchmark/lang/" in robots.text
    assert "Disallow: /api/" not in robots.text
    assert "Sitemap: https://example.com/benchmark/sitemap.xml" in robots.text
    assert client.get("/robots.txt").text == robots.text

    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "<loc>https://example.com/benchmark/</loc>" in sitemap.text
    assert "<loc>https://example.com/benchmark/claude</loc>" in sitemap.text
    assert "<loc>https://example.com/benchmark/leaderboard</loc>" in sitemap.text
    assert "https://example.com/benchmark/benchmark" not in sitemap.text

    llms = client.get("/llms.txt")
    assert llms.status_code == 200
    assert "https://example.com/benchmark/claude" in llms.text
    assert "https://wizverify.example" not in llms.text
    assert "/benchmark/benchmark" not in llms.text


def test_subpath_running_and_report_pages(client, isolated_jobs, subpath_site):
    jobs._JOBS["runjob01"] = jobs.Job(
        id="runjob01",
        status="queued",
        base_url="https://relay.example.com/v1",
        target_model="claude-sonnet-4-6",
        mode="quick",
    )
    running = client.get("/benchmark/r/runjob01")
    assert running.status_code == 200
    assert 'const id = "runjob01";' in running.text
    assert 'const statusBase = "/benchmark/api/status/";' in running.text

    d = isolated_jobs / "anthropic"
    d.mkdir(parents=True, exist_ok=True)
    (d / "subjob01.json").write_text(
        json.dumps(_sample_report(), ensure_ascii=False), encoding="utf-8"
    )
    report = client.get("/benchmark/r/subjob01")
    assert report.status_code == 200
    assert '<link rel="canonical" href="https://example.com/benchmark/r/subjob01" />' in report.text
    assert '<meta property="og:url" content="https://example.com/benchmark/r/subjob01" />' in report.text
    assert 'content="https://example.com/benchmark/r/subjob01.jpg"' in report.text
    assert 'href="/benchmark/r/subjob01.jpg"' in report.text
