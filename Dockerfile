# WizVerify — production image (single uvicorn worker)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# fonts-noto-cjk lets the downloadable JPG reports render CJK text (zh-CN);
# ca-certificates is required for outbound HTTPS verification.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --home-dir /opt/wizverify --shell /usr/sbin/nologin wizverify

WORKDIR /opt/wizverify

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY web ./web

RUN pip install --no-cache-dir ".[web]" \
    && mkdir -p /opt/wizverify/web_data/jobs \
    && chown -R wizverify:wizverify /opt/wizverify

USER wizverify
VOLUME ["/opt/wizverify/web_data"]

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)"

# Only one worker: in-process job state / semaphore and rate limits are not
# shared across processes. Bind to loopback when Caddy runs on the host; in
# docker compose the port is published on 127.0.0.1 only.
CMD ["python", "-m", "uvicorn", "web.server:app", \
     "--host", "0.0.0.0", "--port", "8765", \
     "--workers", "1", \
     "--proxy-headers", "--forwarded-allow-ips=*", \
     "--no-server-header"]
