# WizVerify

**WizVerify · AI API Relay Verification & Security Audit**  
中文: WizVerify · AI API 中转站真伪检测与安全审计工具  
Русский: WizVerify · Проверка подлинности и аудит безопасности AI API-ретрансляторов

WizVerify is an open-source verification and security-audit tool for AI API relay
services. It checks whether Claude / OpenAI / Gemini relays genuinely forward the
models they advertise, and its web UI is available in **English, Simplified
Chinese (zh-CN) and Russian (ru)**.

> **Upstream attribution**: WizVerify is a modified version of
> [canarybyte/veridrop](https://github.com/canarybyte/veridrop) and remains
> licensed under **AGPL-3.0-or-later**. The original detection capabilities,
> algorithms, metric definitions, report data structures and core business logic
> are preserved; copyright, LICENSE and contribution notices are retained. Under
> AGPL section 13, network users can obtain the complete corresponding source via
> the `/source` page (or the public repository configured in
> `WIZVERIFY_REPO_URL`).

## Highlights

- **Three protocols**: Claude (12 check dimensions), OpenAI (8), Gemini (7);
  quick / standard / full depth plus optional long-context checks (standard and
  extreme tiers).
- **Clear verification levels**:
  - **Claude**: a score of 100 includes **cryptographic-level** Thinking
    Signature verification based on Anthropic's server-side signatures, which a
    relay provider cannot independently forge.
  - **OpenAI**: behavioral / protocol-level checks (Chat Completions compliance,
    capability completeness, usage-field backend fingerprints).
  - **Gemini**: protocol-level checks over the OpenAI-compatible path.
  - Every report states its verification level at the top, and the FAQ explains
    the difference; protocol compatibility is never presented as cryptographic
    proof.
- **End-to-end flow**: `/api/probe` model discovery → preflight → bounded job
  queue → status polling → HTML report / JSON / shareable JPG.
- **Leaderboard & history**: domain aggregation, Bayesian-weighted ranking,
  per-domain history pages.
- **Three-language i18n**: unified resources in `web/locales/*.json` covering all
  pages, FAQ, error messages, SEO meta, JSON-LD and JPG reports. Language
  switching keeps the current page and report ID; the choice persists after
  refresh.
- **Production hardening**: SSRF / DNS-rebinding protection (connect-time IP
  pinning, redirects disabled, environment proxies ignored), single-worker
  concurrency limits and queue bound, hard per-job timeout, per-IP rate limits,
  report size cap and retention cleanup, API keys only in memory (never written
  to disk), recursive redaction, CSP and security headers, interrupted-job
  recovery after restart.
- **Brand assets**: new SVG logo (shield + W), new favicon and `og-image.png`;
  old logo and user-facing Veridrop branding removed from the web UI.
- **Source availability**: AGPL-3.0-or-later; `/source` page and
  `WIZVERIFY_REPO_URL` (the new repository URL is intentionally not hard-coded
  yet).

## Languages

| Language | Code | Tagline |
|---|---|---|
| Simplified Chinese | `zh-CN` | WizVerify · AI API 中转站真伪检测工具 |
| English | `en` | WizVerify · AI API Relay Verification & Security Audit |
| Russian | `ru` | WizVerify · Проверка подлинности и аудит безопасности AI API-ретрансляторов |

Language priority: URL prefix (`/en/...`, `/ru/...`, `/zh-CN/...`) > `?lang=` >
`wv_lang` cookie > `Accept-Language` > default `zh-CN`. Switching language in the
normal (unprefixed) flow keeps the URL unchanged (e.g. `/r/{report_id}`) and
stores the choice in a cookie. Prefix URLs support sharing a localized page.

## Quick start (local development)

Requires Python 3.10+.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -e ".[web,dev]"

cp .env.example .env
export WIZVERIFY_SITE_URL=http://127.0.0.1:8765
export WIZVERIFY_JOBS_DIR=./web_data/jobs
export WIZVERIFY_WISHLIST_PATH=./web_data/wishlist.txt

uvicorn web.server:app --host 127.0.0.1 --port 8765 --workers 1
```

Open `http://127.0.0.1:8765/`. Keep **one Uvicorn worker**: job state, the
concurrency semaphore and rate limiters live in process memory.

## Production (Ubuntu 22.04, 1 vCPU / ~4GB RAM, single worker)

Provided deployment assets:

- `wizverify.service` — non-root systemd unit, listens on `127.0.0.1:8765` with
  `--workers 1`, auto-restart, sandboxing options.
- `Dockerfile` / `docker-compose.yml` — read-only root filesystem, resource
  limits, port published only on `127.0.0.1:8765`, data volume
  `/opt/wizverify/web_data`.
- `Caddyfile.example` — reverse proxy example with TLS, real client IP
  forwarding and HSTS.
- `.env.example` — all configuration knobs.

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for the full guide (system user,
permissions, fonts, egress firewall advice, health checks, updates and rollback).

Conservative defaults: `WIZVERIFY_MAX_INFLIGHT=1`, `WIZVERIFY_MAX_QUEUE=4`,
`WIZVERIFY_MAX_JOB_SECONDS=300` (long-context modes extend to 300/900s), detect
rate limit 3 requests / 10 minutes / IP, probe 15 / minute / IP, report retention
30 days. Do not expose the app port publicly and do not claim a concurrency
capacity before load testing on the target host.

## Security summary

- **SSRF / DNS rebinding**: `src/relay_detector/netguard.py` validates URL shape,
  blocks local/private/link-local/metadata/reserved ranges (IPv4 and IPv6,
  including mapped/6to4/Teredo/NAT64 forms), resolves DNS before submission and
  again on every TCP connect, connects to the validated IP literal, disables
  redirects (`follow_redirects=False`) and ignores environment proxies
  (`trust_env=False`). See [`docs/SECURITY_HARDENING.md`](docs/SECURITY_HARDENING.md).
- **API keys**: kept only in job memory; never written to metadata, reports, logs
  or disk (except masked form in reports); reports and error strings are
  recursively redacted; `base_url` is stored without userinfo/query/fragment;
  probe cache keys are salted hashes. Tests scan the job directory to verify the
  raw key never appears.
- **Reports & frontend**: Jinja autoescaping, `|safe` only for controlled locale
  resources, JSON-LD `</` escaping, CSP and security headers, request body size
  cap, strict job-ID allow-list.
- **Restart recovery**: metadata files contain state only (no keys); on startup
  leftover queued/running jobs become `interrupted_by_restart` with a localized
  error; finished reports stay available.

## Tests

```bash
python -m pytest -q
```

Covers the original detection-engine tests plus SSRF/DNS rebinding, queue limits,
hard timeouts, restart recovery, retention cleanup, API-key non-persistence, XSS
escaping, locale consistency, language switching, report URL stability, error
pages and security headers. See [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).

## CLI

```bash
relay-detector detect --base-url https://api.example.com --api-key sk-... --model claude-sonnet-4-6 --mode full
wizverify --help
```

The CLI is for local debugging; the web service never passes user keys via
command-line arguments. Avoid passing real keys on shared hosts' command lines.

## Docs

- [`docs/ANALYSIS_REPORT.md`](docs/ANALYSIS_REPORT.md) — upstream analysis, risks,
  AGPL obligations (Chinese).
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — production deployment guide (Chinese).
- [`docs/SECURITY_HARDENING.md`](docs/SECURITY_HARDENING.md) — hardening details (Chinese).
- [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md) — test & benchmark report (Chinese).
- [`docs/DIFF_FROM_UPSTREAM.md`](docs/DIFF_FROM_UPSTREAM.md) — differences from upstream (Chinese).
- [`docs/AGPL_COMPLIANCE.md`](docs/AGPL_COMPLIANCE.md) — AGPL compliance (Chinese).
- [`docs/OPEN_ISSUES.md`](docs/OPEN_ISSUES.md) — open items (Chinese).

## License & attribution

- License: **AGPL-3.0-or-later** (see [`LICENSE`](LICENSE)).
- Upstream: [canarybyte/veridrop](https://github.com/canarybyte/veridrop).
- Modified versions remain AGPL-3.0-or-later; original copyright and
  contribution notices are retained. Configure `WIZVERIFY_REPO_URL` so the
  `/source` page and footer point to the corresponding public source repository.
