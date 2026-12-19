"""Job queue for HTTP-driven detections.

Wraps the same Runner the CLI uses. Single uvicorn worker, in-process state
guarded by an asyncio lock. Done jobs are persisted to disk so a server
restart keeps the shareable result URLs alive.

Production hardening added for WizVerify:
- bounded concurrent executions (default 1) and bounded waiting queue
  (default 4)
- hard per-job wall-clock timeout
- queue-wait timeout
- report size cap
- metadata-only state files (no API keys, no target credentials) so jobs that
  were queued/running when the process died are reported as interrupted
  instead of disappearing or hanging forever
- periodic/ on-demand cleanup of reports past their retention window
- recursive redaction of the raw API key from reports and error strings

API keys are NEVER persisted — the masked form goes to disk; the raw key lives
only in the coroutine that runs the detection and is dropped when it ends.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from relay_detector.core.models import (
    DetectionReport,
    DetectionTier,
    ExecutionConfig,
    Mode,
    Protocol,
    mask_api_key,
)
from relay_detector.netguard import redact_url
from relay_detector.scorer import (
    compute_total,
    effective_verdict,
    fatal_run_error,
    summary_text,
)

from . import config


JobStatus = Literal["queued", "running", "done", "error"]

# Production default; override via WIZVERIFY_JOBS_DIR (or legacy VERIDROP_JOBS_DIR)
# in tests / dev so the import doesn't try to mkdir into /opt on a laptop.
JOBS_DIR = Path(config.JOBS_DIR)
try:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    # Unwritable default path (e.g. dev machine without /opt) — fail visibly
    # only when a job is actually persisted; import stays side-effect safe.
    pass

# Cap concurrent detections so a flood of submissions doesn't exhaust file
# descriptors or get the upstream API rate-limited. Default = 1 for the
# single-worker production deployment; raise only after load testing.
_MAX_INFLIGHT = config.MAX_INFLIGHT
_MAX_QUEUE = config.MAX_QUEUE
_SEMA = asyncio.Semaphore(_MAX_INFLIGHT)

_QUEUE_TIMEOUT_S = float(config.env_float("QUEUE_TIMEOUT_S", 600.0, minimum=5.0))
_MAX_MEMORY_JOBS = config.env_int("MAX_MEMORY_JOBS", 500, minimum=20)
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_SECRET_RE = re.compile(r"(?:sk-ant-|sk-|AIza)[A-Za-z0-9_\-]{8,}")
_STATE_DIR_NAME = "_state"


class QueueFullError(RuntimeError):
    """Raised when the waiting queue cannot accept another detection."""


@dataclass
class Job:
    id: str
    protocol: str = "anthropic"
    status: JobStatus = "queued"
    base_url: str = ""
    target_model: str = ""
    mode: str = "full"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    report: dict[str, Any] | None = None
    error: str | None = None


_JOBS: dict[str, Job] = {}
_LOCK = asyncio.Lock()
# Keep strong references to background tasks so the event loop does not
# garbage-collect a running detection mid-flight.
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _new_job_id() -> str:
    # 8-char URL-safe id; secrets gives ~48 bits of entropy, fine for an
    # unguessable shareable link without auth.
    return secrets.token_urlsafe(6)


def _valid_job_id(job_id: str) -> bool:
    return isinstance(job_id, str) and bool(_JOB_ID_RE.match(job_id))


# ---------------------------------------------------------------------------
# Metadata persistence (no secrets)
# ---------------------------------------------------------------------------


def _state_dir() -> Path:
    return JOBS_DIR / _STATE_DIR_NAME


def _meta_path(job_id: str) -> Path:
    return _state_dir() / f"{job_id}.json"


def _write_meta(job: Job) -> None:
    if not _valid_job_id(job.id):
        return
    data = {
        "job_id": job.id,
        "protocol": job.protocol,
        "status": job.status,
        "base_url": job.base_url,
        "target_model": job.target_model,
        "mode": job.mode,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error": job.error,
    }
    try:
        directory = _state_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = _meta_path(job.id)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _read_meta(job_id: str) -> dict[str, Any] | None:
    if not _valid_job_id(job_id):
        return None
    try:
        data = json.loads(_meta_path(job_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _meta_to_job(meta: dict[str, Any]) -> Job:
    status = str(meta.get("status") or "error")
    if status not in ("queued", "running", "done", "error"):
        status = "error"
    job = Job(
        id=str(meta.get("job_id") or ""),
        protocol=str(meta.get("protocol") or "anthropic"),
        status=status,  # type: ignore[assignment]
        base_url=str(meta.get("base_url") or ""),
        target_model=str(meta.get("target_model") or ""),
        mode=str(meta.get("mode") or "full"),
        created_at=float(meta.get("created_at") or time.time()),
        started_at=meta.get("started_at"),
        finished_at=meta.get("finished_at"),
        error=meta.get("error"),
    )
    return job


def _mark_interrupted(job: Job) -> Job:
    job.status = "error"
    job.error = "interrupted_by_restart"
    job.finished_at = job.finished_at or time.time()
    _write_meta(job)
    return job


async def recover_interrupted() -> int:
    """Mark queued/running jobs from a previous process as interrupted.

    Called once at application startup.  Returns the number of recovered
    records.  Safe to call repeatedly.
    """
    directory = _state_dir()
    if not directory.is_dir():
        return 0
    recovered = 0
    for path in directory.glob("*.json"):
        job_id = path.stem
        if not _valid_job_id(job_id):
            continue
        meta = _read_meta(job_id)
        if not meta:
            continue
        if meta.get("status") in ("queued", "running"):
            job = _meta_to_job(meta)
            _mark_interrupted(job)
            recovered += 1
    return recovered


def cleanup_expired_reports(
    retention_days: int | None = None,
    *,
    now: float | None = None,
) -> int:
    """Delete report/image/state files older than the retention window.

    ``retention_days=0`` disables cleanup.  Returns the number of deleted
    files.  Never touches files outside ``JOBS_DIR``.
    """
    days = config.REPORT_RETENTION_DAYS if retention_days is None else retention_days
    if days is None or days <= 0 or not JOBS_DIR.is_dir():
        return 0
    now_ts = time.time() if now is None else now
    cutoff = now_ts - days * 86400
    deleted = 0
    search_dirs = [JOBS_DIR / "anthropic", JOBS_DIR / "openai", JOBS_DIR / "gemini", JOBS_DIR]
    seen: set[Path] = set()
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for pattern in ("*.json", "*.jpg"):
            for path in directory.glob(pattern):
                if path in seen:
                    continue
                seen.add(path)
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        deleted += 1
                except OSError:
                    continue
    state_dir = _state_dir()
    if state_dir.is_dir():
        for path in state_dir.glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    deleted += 1
                    # Evict matching in-memory finished job as well.
                    job_id = path.stem
                    job = _JOBS.get(job_id)
                    if job is not None and job.status in ("done", "error"):
                        _JOBS.pop(job_id, None)
            except OSError:
                continue
    return deleted


# ---------------------------------------------------------------------------
# Secret redaction helpers
# ---------------------------------------------------------------------------


def _redact_text(text: str, secret: str | None) -> str:
    if not text:
        return text
    out = text
    if secret:
        for candidate in {secret, secret.strip()}:
            if candidate:
                out = out.replace(candidate, "[REDACTED]")
    out = _SECRET_RE.sub("[REDACTED]", out)
    return out


def _scrub_value(value: Any, secret: str | None, *, key: str | None = None) -> Any:
    """Recursively remove the raw API key from any report field."""
    if isinstance(value, str):
        if key == "api_key_masked":
            return value
        return _redact_text(value, secret)
    if isinstance(value, list):
        return [_scrub_value(v, secret) for v in value]
    if isinstance(value, dict):
        return {
            k: _scrub_value(v, secret, key=str(k))
            for k, v in value.items()
        }
    return value


def _sanitize_error(exc: BaseException, secret: str | None) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    msg = _redact_text(msg, secret)
    return msg[:500]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def queue_position(job_id: str) -> int | None:
    """Return 1-based waiting position for a queued job, or None if running."""
    async with _LOCK:
        job = _JOBS.get(job_id)
        if job is None or job.status != "queued":
            return None
        waiting = [
            j for j in _JOBS.values()
            if j.status == "queued" and j.created_at <= job.created_at
        ]
        return len(waiting)


async def queue_stats() -> dict[str, int]:
    async with _LOCK:
        running = sum(1 for j in _JOBS.values() if j.status == "running")
        queued = sum(1 for j in _JOBS.values() if j.status == "queued")
        return {"running": running, "queued": queued}


def _prune_memory_locked(now: float) -> None:
    finished = [
        j for j in _JOBS.values()
        if j.status in ("done", "error")
    ]
    # Drop finished jobs older than 1 hour first.
    for j in finished:
        if (j.finished_at or 0) < now - 3600:
            _JOBS.pop(j.id, None)
    # Hard cap on retained in-memory jobs; reports remain on disk.
    if len(_JOBS) > _MAX_MEMORY_JOBS:
        ordered = sorted(
            (j for j in _JOBS.values() if j.status in ("done", "error")),
            key=lambda j: j.finished_at or j.created_at,
        )
        while len(_JOBS) > _MAX_MEMORY_JOBS and ordered:
            victim = ordered.pop(0)
            _JOBS.pop(victim.id, None)


async def submit(
    base_url: str,
    api_key: str,
    model: str,
    mode: str,
    protocol: str = "anthropic",
    include_long_context: bool = False,
    include_long_context_extreme: bool = False,
) -> str:
    """Queue a detection job and return the job id immediately.

    Raises :class:`QueueFullError` when the bounded waiting queue is full.
    """
    job_id = _new_job_id()
    display_base_url = redact_url(base_url) or base_url
    job = Job(
        id=job_id,
        protocol=protocol,
        base_url=display_base_url,
        target_model=model,
        mode=mode,
    )
    async with _LOCK:
        unfinished = sum(1 for j in _JOBS.values() if j.status in ("queued", "running"))
        if unfinished >= _MAX_INFLIGHT + _MAX_QUEUE:
            raise QueueFullError("detection queue is full")
        _prune_memory_locked(time.time())
        _JOBS[job_id] = job
        _write_meta(job)
    task = asyncio.create_task(
        _run(
            job_id, base_url, api_key, model, mode, protocol,
            include_long_context, include_long_context_extreme,
        )
    )
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return job_id


def _load_disk_report(job_id: str) -> dict[str, Any] | None:
    if not _valid_job_id(job_id):
        return None
    for path in _report_candidates(job_id):
        if not path.exists():
            continue
        try:
            if path.stat().st_size > config.MAX_REPORT_BYTES:
                continue
            report = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(report, dict):
            return report
    return None


async def get(job_id: str) -> Job | None:
    """Look up a job by id. Falls back to disk for jobs that survived a restart."""
    if not _valid_job_id(job_id):
        return None
    async with _LOCK:
        j = _JOBS.get(job_id)
    if j is not None:
        return j
    report = _load_disk_report(job_id)
    meta = _read_meta(job_id)
    if report is not None:
        if meta:
            job = _meta_to_job(meta)
            job.report = report
            job.status = "done"
            job.protocol = str(report.get("protocol", job.protocol or "anthropic"))
            job.base_url = str(report.get("base_url", job.base_url))
            job.target_model = str(report.get("target_model", job.target_model))
            job.mode = str(report.get("mode", job.mode))
            return job
        return Job(
            id=job_id,
            status="done",
            protocol=report.get("protocol", "anthropic"),
            base_url=report.get("base_url", ""),
            target_model=report.get("target_model", ""),
            mode=report.get("mode", "full"),
            created_at=time.time(),
            finished_at=time.time(),
            report=report,
        )
    if meta:
        job = _meta_to_job(meta)
        if job.status in ("queued", "running"):
            # This process does not own the job, so it cannot still be
            # running here — the previous process died mid-flight.
            _mark_interrupted(job)
        return job
    return None


def report_path(job_id: str, protocol: str) -> Path:
    protocol_dir = JOBS_DIR / protocol
    protocol_dir.mkdir(parents=True, exist_ok=True)
    return protocol_dir / f"{job_id}.json"


def image_path(job_id: str, protocol: str, lang: str | None = None) -> Path:
    protocol_dir = JOBS_DIR / protocol
    protocol_dir.mkdir(parents=True, exist_ok=True)
    suffix = f".{lang}" if lang in ("en", "ru") else ""
    return protocol_dir / f"{job_id}{suffix}.jpg"


def _report_candidates(job_id: str) -> list[Path]:
    return [
        JOBS_DIR / f"{job_id}.json",
        JOBS_DIR / "anthropic" / f"{job_id}.json",
        JOBS_DIR / "openai" / f"{job_id}.json",
        JOBS_DIR / "gemini" / f"{job_id}.json",
    ]


async def _run(
    job_id: str,
    base_url: str,
    api_key: str,
    model: str,
    mode: str,
    protocol: str,
    include_long_context: bool = False,
    include_long_context_extreme: bool = False,
) -> None:
    acquired = False
    try:
        try:
            await asyncio.wait_for(_SEMA.acquire(), timeout=_QUEUE_TIMEOUT_S)
            acquired = True
        except asyncio.TimeoutError:
            async with _LOCK:
                j = _JOBS.get(job_id)
                if j is not None:
                    j.status = "error"
                    j.error = "queue_timeout"
                    j.finished_at = time.time()
                    _write_meta(j)
            return

        async with _LOCK:
            j = _JOBS.get(job_id)
            if j is None:
                return
            j.status = "running"
            j.started_at = time.time()
            _write_meta(j)

        try:
            cfg = ExecutionConfig.for_mode(Mode(mode), max_concurrent=3)
            cfg.include_long_context = include_long_context
            cfg.include_long_context_extreme = include_long_context_extreme
            # Long-context probes blow past the regular per-mode wall-clock
            # budget (60–180s). 1M-token requests alone take 2–4 minutes
            # upstream; the extreme path may also sleep 75s per tier waiting
            # for an OpenAI/Anthropic TPM window to reset before retrying
            # rate-limited probes (see _probe_tier_with_tpm_retry).
            if include_long_context_extreme:
                cfg.overall_timeout_s = max(cfg.overall_timeout_s, 900.0)
            elif include_long_context:
                cfg.overall_timeout_s = max(cfg.overall_timeout_s, 300.0)

            # Hard per-job wall-clock cap. Long-context modes raise
            # cfg.overall_timeout_s (300s / 900s) above the default cap.
            if include_long_context or include_long_context_extreme:
                hard_timeout = max(config.JOB_HARD_TIMEOUT_S, cfg.overall_timeout_s)
            else:
                hard_timeout = config.JOB_HARD_TIMEOUT_S

            if protocol == "openai":
                outcome = await asyncio.wait_for(
                    _run_openai(base_url, api_key, model, cfg),
                    timeout=hard_timeout,
                )
                report_protocol = Protocol.OPENAI
                report_tier = DetectionTier.BEHAVIORAL
                tier_title = "行为/协议级验证"
                tier_message = (
                    "本检测无法可靠区分高配模型真品与低配模型伪装。"
                    "我们检测的是中转站接口是否符合 OpenAI Chat Completions 协议规范、"
                    "能力是否完整、usage 字段是否符合官方响应形状。"
                )
            elif protocol == "gemini":
                outcome = await asyncio.wait_for(
                    _run_gemini(base_url, api_key, model, cfg),
                    timeout=hard_timeout,
                )
                report_protocol = Protocol.GEMINI
                report_tier = DetectionTier.PROTOCOL
                tier_title = "协议级验证"
                tier_message = (
                    "本检测通过 OpenAI 兼容协议 (POST /chat/completions) 探测 Gemini 中转站,"
                    "验证响应字段、tool 调用、结构化输出、流式一致性和 usage 字段是否符合 OpenAI 规范。"
                    "它不提供加密级模型真伪证明。"
                )
            elif protocol == "anthropic":
                outcome = await asyncio.wait_for(
                    _run_anthropic(base_url, api_key, model, cfg),
                    timeout=hard_timeout,
                )
                report_protocol = Protocol.ANTHROPIC
                report_tier = DetectionTier.CRYPTOGRAPHIC
                tier_title = "加密级验证"
                tier_message = (
                    "Claude thinking signature 来自 Anthropic 服务端签名。"
                    "通过该项时,它是当前检测集中最高可信度的真伪信号。"
                )
            else:
                raise ValueError(f"unsupported protocol: {protocol}")

            run_error = fatal_run_error(outcome.results)
            score = 0.0 if run_error else compute_total(outcome.results)
            verdict = effective_verdict(score, outcome.results)
            summary = run_error or summary_text(score, verdict)

            self_id: str | None = None
            brands: list[str] = []
            for r in outcome.results:
                if r.name != "identity" or not isinstance(r.details, dict):
                    continue
                text = r.details.get("response_text")
                if isinstance(text, str) and text.strip():
                    self_id = text.strip()
                b = r.details.get("detected_non_anthropic_brands")
                if isinstance(b, list):
                    brands = [x for x in b if isinstance(x, str)]
                break

            report = DetectionReport(
                protocol=report_protocol,
                tier=report_tier,
                tier_title=tier_title,
                tier_message=tier_message,
                base_url=redact_url(base_url) or base_url,
                api_key_masked=mask_api_key(api_key),
                target_model=model,
                mode=Mode(mode),
                timestamp=datetime.now(timezone.utc),
                total_score=score,
                verdict=verdict,
                results=outcome.results,
                performance=outcome.performance,
                summary=summary,
                run_error=run_error,
                self_reported_identity=self_id,
                detected_non_anthropic_brands=brands,
            )
            report_dict = json.loads(report.model_dump_json())
            report_dict = _scrub_value(report_dict, api_key)
            encoded = json.dumps(report_dict, indent=2, ensure_ascii=False)
            if len(encoded.encode("utf-8")) > config.MAX_REPORT_BYTES:
                raise ValueError("report_too_large")

            out_path = report_path(job_id, protocol)
            tmp_path = out_path.with_name(
                f".{out_path.name}.{uuid.uuid4().hex}.tmp"
            )
            tmp_path.write_text(encoded, encoding="utf-8")
            tmp_path.replace(out_path)

            async with _LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id].status = "done"
                    _JOBS[job_id].protocol = protocol
                    _JOBS[job_id].report = report_dict
                    _JOBS[job_id].finished_at = time.time()
                    _write_meta(_JOBS[job_id])

        except Exception as e:  # noqa: BLE001 — bubble error into job state
            safe_error = _sanitize_error(e, api_key)
            async with _LOCK:
                if job_id in _JOBS:
                    _JOBS[job_id].status = "error"
                    _JOBS[job_id].error = safe_error
                    _JOBS[job_id].finished_at = time.time()
                    _write_meta(_JOBS[job_id])
    finally:
        if acquired:
            _SEMA.release()
        # Drop the local reference to the raw key as early as possible.
        api_key = ""  # noqa: F841


async def _run_anthropic(
    base_url: str,
    api_key: str,
    model: str,
    cfg: ExecutionConfig,
):
    from relay_detector.protocols.anthropic import (
        build_detectors,
        build_runner,
        make_client,
    )

    async with make_client(base_url, api_key, timeout=cfg.request_timeout_s) as client:
        runner = build_runner(client, build_detectors(cfg.mode), cfg)
        return await runner.run(model)


async def _run_openai(
    base_url: str,
    api_key: str,
    model: str,
    cfg: ExecutionConfig,
):
    from relay_detector.protocols.openai import (
        build_detectors,
        build_runner,
        make_client,
    )

    async with make_client(base_url, api_key, timeout=cfg.request_timeout_s) as client:
        runner = build_runner(client, build_detectors(cfg.mode), cfg)
        return await runner.run(model)


async def _run_gemini(
    base_url: str,
    api_key: str,
    model: str,
    cfg: ExecutionConfig,
):
    from relay_detector.protocols.gemini import (
        build_detectors,
        build_runner,
        make_client,
    )

    async with make_client(base_url, api_key, timeout=cfg.request_timeout_s) as client:
        runner = build_runner(client, build_detectors(cfg.mode), cfg)
        return await runner.run(model)
