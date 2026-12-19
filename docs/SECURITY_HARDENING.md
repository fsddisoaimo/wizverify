# WizVerify 安全加固说明

本文档说明本次生产加固的具体实现位置、验证方式和残余风险。所有加固均在保留原检测算法与报告结构的前提下完成。

## 1. SSRF 与 DNS Rebinding 防护

实现：`src/relay_detector/netguard.py`，并接入所有出站路径：

- 三种协议 HTTP 客户端（`protocols/{anthropic,openai,gemini}/client.py`）统一改用 `safe_async_client()`；
- 预探测/预检（`web/probe.py`）使用同一安全客户端；
- 提交接口（`/api/detect*`、`/api/probe`）在入队前调用 `validate_target_url()` 做前置校验。

防护层次：

1. **URL 形状校验**：仅允许 `http://` / `https://`；拒绝包含用户名/密码（userinfo）、fragment、空白/控制字符、非法端口、超过 2048 字符的 URL；只允许合法域名或 IP 字面量。
2. **主机名黑名单**：拒绝 `localhost`、`localhost.localdomain`、`*.local`、`*.internal`、`metadata.google.internal`、`metadata`、`instance-data` 及单标签主机名（如 `redis`、`0`、十进制整数 IP `2130706433`）。
3. **DNS 解析全量校验**：解析结果的每个地址都必须是公网地址；拒绝 loopback、私有 IPv4（10/8、172.16/12、192.168/16 等）、CGNAT 100.64/10、链路本地 169.254/16（含云元数据 169.254.169.254）、保留/文档/组播网段，以及 IPv6 的 `::1`、`::`、`fc00::/7`、`fe80::/10`、`ff00::/8`、`2001:db8::/32`、NAT64 `64:ff9b::/96` 与内嵌 IPv4（IPv4-mapped / 6to4 / Teredo）。
4. **连接级 IP 固定（防 DNS Rebinding）**：`GuardedAsyncBackend.connect_tcp()` 在每次新建 TCP 连接时重新解析并校验，然后直接对**已校验通过的 IP 字面量**建立连接，而不是再次使用主机名。TLS 的 SNI 与证书校验仍由 httpcore 使用原始主机名完成，不受影响。这样即使 DNS 在校验之后被重绑定为内网地址，连接也不会被重定向。
5. **重定向**：`safe_async_client()` 显式设置 `follow_redirects=False`，3xx 不会被跟随，避免 302 跳转到内网。
6. **环境代理**：`trust_env=False`，忽略 `HTTP_PROXY`/`HTTPS_PROXY`，避免代理绕过校验。
7. **DNS 失败/被拦截处理**：前置校验返回本地化 400（`/api/probe` 返回 `ok=false`），不进入队列。

残余说明：若需要对私网端口做更严格限制，可配合主机防火墙；本实现默认允许任意公网端口（因为部分中转站使用非 443 端口），并已在部署文档给出出站防火墙建议。`probe` 与协议检测都复用该传输层，不存在绕过路径。

## 2. 并发、队列与资源限制

实现：`web/jobs.py`、`web/config.py`、`web/server.py`、`web/ratelimit.py`。

- 同时执行任务默认 **1** 个：`WIZVERIFY_MAX_INFLIGHT=1`（`_SEMA` 并发信号量）。
- 等待队列上限默认 **4**：`WIZVERIFY_MAX_QUEUE=4`；超过 `MAX_INFLIGHT + MAX_QUEUE` 时 `/api/detect*` 返回 429（队列已满），不会无限堆积任务。
- 单任务硬超时：默认 `WIZVERIFY_MAX_JOB_SECONDS=300`；长上下文标准档/极限档在 `cfg.overall_timeout_s` 提升到 300s/900s 时取 `max(配置值, cfg.overall_timeout_s)`。外层通过 `asyncio.wait_for` 包裹整个协议 runner，超时后任务标记为 `error`，信号量在 `finally` 中释放。
- 排队超时：`WIZVERIFY_QUEUE_TIMEOUT_S=600`，排队过久的任务标记为 `queue_timeout`。
- 提交频率限制：按 IP 滑动窗口，默认每 600 秒 3 次（`WIZVERIFY_DETECT_RATE_LIMIT` / `WIZVERIFY_DETECT_RATE_WINDOW_S`）；`/api/probe` 默认 15 次/60 秒；`/api/wishlist` 默认 10 次/小时（独立桶，互不影响）。
- 请求体大小：中间件拒绝 `Content-Length > WIZVERIFY_MAX_BODY_BYTES`（默认 64KB）的 POST/PUT/PATCH，返回 413。
- 输入长度：`base_url <= 2048`、`api_key 8..512`、`model <= 200`、`mode` 仅允许 `quick/standard/full`、邮箱 `<= 254`。
- 报告体积：序列化报告超过 `WIZVERIFY_MAX_REPORT_BYTES`（默认 2,000,000 字节）时任务失败（`report_too_large`），不写入磁盘；读取报告时同样跳过超大文件。
- 内存任务清理：完成/失败任务 1 小时后从内存清理，内存任务总数硬上限 `WIZVERIFY_MAX_MEMORY_JOBS=500`；报告文件保留在磁盘。
- 报告清理：`WIZVERIFY_REPORT_RETENTION_DAYS`（默认 30 天，`0` 为禁用）；启动时与之后每小时（`WIZVERIFY_CLEANUP_INTERVAL_S`）清理过期 `.json`/`.jpg`/状态文件，报告目录不会直接暴露文件系统结构。
- 任务完成后资源释放：HTTP 客户端由 `async with` 关闭；`_run` 的 `finally` 中释放信号量并清空局部 API key 引用。

## 3. API Key 安全

- **不落盘**：`Job` 数据类与 `_state/*.json` 元数据均不保存 key；仅报告中的 `api_key_masked`（前 6 位 + 后 2 位）落盘。状态元数据只记录 `job_id/protocol/status/base_url/target_model/mode/时间戳/error`。
- **递归清洗**：报告写入前调用 `_scrub_value(report_dict, api_key)`，对全部字符串字段（除 `api_key_masked`）递归替换原始 key 为 `[REDACTED]`；`base_url` 通过 `redact_url()` 去除 userinfo、query、fragment 后再存储与展示。
- **错误脱敏**：任务异常与 preflight 上游错误文本经 `_redact_text()`，同时匹配原 key 与常见密钥前缀正则（`sk-`、`sk-ant-`、`AIza...`）并截断到 500 字符。
- **日志与响应**：`/api/detect*` 响应只返回 `job_id`/`status_url`；访问日志不记录表单；应用不打印 key。前端提交成功后会清空 `api_key` 输入框；`app.js` 的 handoff 使用 sessionStorage 且只用于一次性页面跳转，不写入报告。
- **probe 缓存**：缓存键改为 `SHA-256(每进程随机盐 + key)` 的前 16 位十六进制，不保存原始 key，也无法与离线 SHA-256 字典直接比对。
- **不在命令行参数中传递**：Web 服务不启动子进程，用户 key 仅通过内存参数传给异步客户端。上游 CLI `relay-detector --api-key` 仍保留给本地调试/CLI 用户，生产 Web 流程不使用它；部署文档明确提示不要在共享服务器命令行中传 key。
- **服务端可选 key**：`token_billing` 仅在需要 OpenAI 基线对照时读取服务端 `OPENAI_API_KEY` 环境变量或 `.env`（路径改为 `/opt/wizverify/.env`），与用户提交的 key 无关。
- **快速审计命令**：

```bash
grep -rn "api_key" web/jobs.py | grep -v "mask\|scrub\|redact\|api_key_masked"
grep -rn "logger\.\|print(" web/ src/relay_detector/ | grep -i api_key
```

`tests/test_wizverify_web.py::test_api_key_never_persisted_or_echoed` 会实际运行任务并扫描 `JOBS_DIR` 下所有文件，断言原始 key 与片段均不出现。

## 4. 报告安全与 XSS

- **存储脱敏**：见上节；`base_url` 清理 query/userinfo；`api_key_masked` 仅保留掩码；分享链接不携带 key。
- **模板转义**：Jinja2 HTML 模板默认自动转义；报告中的 `target_model`、`base_url`、上游返回文本（notes）、`run_error` 等全部作为普通变量输出。仅受控资源（语言包 `web/locales/*.json`、FAQ 数据）使用 `|safe`，任何用户输入都不会进入 `|safe` 路径。
- **JSON-LD**：`jsonld_safe()` 将 `</` 转义为 `<\/`，避免受控文本意外闭合 `<script>` 标签带来的注入风险。
- **前端 JS**：`app.js` 动态构造的 HTML 仅包含经过 `escapeHtml()` 的模型名/数量等，其余文本使用 `textContent`；移除了旧品牌相关全局标识并加上语言前缀路径处理。
- **安全响应头**（中间件统一添加）：
  - `Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'`（启用可选 GA 时仅额外放行 googletagmanager/google-analytics；默认关闭 GA）
  - `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: strict-origin-when-cross-origin`、`Permissions-Policy`
  - HTML 响应 `Cache-Control: no-cache, must-revalidate`
- **任务 ID 白名单**：`jobs._valid_job_id()` 仅接受 `^[A-Za-z0-9_-]{4,64}$`，并在 `get()`/磁盘报告读取前校验，防止路径穿越。
- **报告保留期**：默认 30 天自动清理；状态文件同步清理。私有中转站用户不应分享 URL（FAQ 已说明报告为匿名公开链接）。

## 5. 任务恢复

- 提交/运行/完成/失败时原子写入 `web_data/jobs/_state/{job_id}.json`（临时文件 + `rename`，不含 key）。
- 服务启动时 `lifespan` 调用 `jobs.recover_interrupted()`，把遗留的 `queued/running` 元数据标记为 `status=error`、`error=interrupted_by_restart`；`/api/status/{id}` 返回本地化错误信息，`/r/{id}` 页面不会永久等待。
- 已完成报告在重启后仍可访问；`get()` 会结合磁盘报告与元数据恢复状态。
- 应用不把内存运行态误认为已持久化：未完成任务的运行态本来就不持久化，重启后明确标记中断，需重新提交。
- 异常遗留任务：硬超时、排队超时、报告过大、服务重启都有终态；`_SEMA` 在 `finally` 释放，已验证超时后后续任务可正常执行（测试见 `test_report_size_limit_and_hard_timeout`）。

## 6. 推荐的主机加固

- 使用 `wizverify.service`（非 root、`NoNewPrivileges`、`ProtectSystem=strict`、只允许写 `web_data`）。
- 8765 端口只绑定 `127.0.0.1`；公网仅暴露 Caddy 443，建议启用 HSTS。
- 以 nftables/ufw 限制服务出站到必要网段（公网 80/443），阻断到 `127.0.0.0/8`、私网、`169.254.0.0/16`、`fc00::/7`、`fe80::/10` 的流量（注意与现有 Docker/Caddy 规则共存）。
- `.env` 权限 600，仅 `wizverify` 可读；不要将真实 key 写入镜像、日志或文档。
- 定期备份 `web_data`（如需要保留历史报告），注意备份同样包含用户目标域名与脱敏报告内容。
