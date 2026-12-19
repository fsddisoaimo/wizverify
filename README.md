# WizVerify

**WizVerify · AI API 中转站真伪检测与安全审计工具**  
English: WizVerify · AI API Relay Verification & Security Audit  
Русский: WizVerify · Проверка подлинности и аудит безопасности AI API-ретрансляторов

WizVerify 是开源的 AI API 中转站（relay / proxy）真伪检测与安全审计工具，支持检测 **Claude / OpenAI / Gemini** 中转站是否真实透传模型，界面支持 **简体中文 / English / Русский** 三语切换。

> **项目来源**：WizVerify 基于 [canarybyte/veridrop](https://github.com/canarybyte/veridrop) 修改而来，继续以 **AGPL-3.0-or-later** 许可发布。原项目的检测能力、检测算法、指标定义、报告数据结构与核心业务逻辑均被保留；原版权、LICENSE 与贡献记录未删除。按 AGPL 第 13 条，网络用户可通过页面 `/source`（或配置的 `WIZVERIFY_REPO_URL` 仓库）获取对应版本的完整源代码。

## 重点特性

- **三种协议**：Claude（12 个检测维度）、OpenAI（8 个）、Gemini（7 个）；支持 quick / standard / full 深度与可选长上下文检测（标准 / 极限档）。
- **验证强度区分明确**：
  - **Claude**：100 分包含**加密级** Thinking Signature 验证（Anthropic 服务端签名，中转站无法自行伪造）。
  - **OpenAI**：行为级 / 协议级验证（Chat Completions 合规、能力完整性、usage 字段后端指纹）。
  - **Gemini**：协议级验证（OpenAI 兼容路径）。
  - 每份报告页顶部明确标注本次检测的验证等级，FAQ 提供完整说明；不把协议兼容性描述成加密级真伪证明。
- **完整流程**：`/api/probe` 预探测模型 → preflight 检测可用性 → 任务队列 → 状态轮询 → HTML 报告 / JSON / JPG 分享图。
- **红黑榜与历史**：按域名聚合、贝叶斯加权排行、每域名历史详情页。
- **三语国际化**：中文、英文、俄文完整资源文件（`web/locales/*.json`），覆盖页面、FAQ、错误提示、SEO、JPG 报告；右上角切换，切换后保持当前页面和报告 ID，刷新保留选择。
- **生产加固**：SSRF / DNS Rebinding 防护（连接级 IP 固定、禁止重定向、忽略环境代理）、单 Worker 并发/队列上限、硬超时、请求频率限制、报告大小上限与保留期清理、API Key 内存使用且不落盘、报告递归脱敏、CSP/安全响应头、任务重启恢复。
- **新品牌资源**：全新 SVG Logo（盾形 W）、favicon、OG 图片 `web/static/og-image.png`；移除原 Logo 与旧品牌可见文案。
- **开源与源码获取**：AGPL-3.0-or-later；`/source` 页面 + `WIZVERIFY_REPO_URL` 配置源码仓库链接（新仓库地址尚未写死，确定后填入即可）。

## 支持的语言

| 语言 | 代码 | 示例描述 |
|---|---|---|
| 简体中文 | `zh-CN` | WizVerify · AI API 中转站真伪检测工具 |
| English | `en` | WizVerify · AI API Relay Verification & Security Audit |
| Русский | `ru` | WizVerify · Проверка подлинности и аудит безопасности AI API-ретрансляторов |

语言切换优先级：URL 前缀（`/en/...`、`/ru/...`、`/zh-CN/...`）> `?lang=` > cookie (`wv_lang`) > 浏览器 `Accept-Language` > 默认 `zh-CN`。普通模式下切换语言只更新 cookie 并重定向回同一路径，`/r/{report_id}` 分享 URL 不因语言切换改变。

## 快速开始（本地开发）

要求 Python 3.10+。

```bash
python3 -m venv venv
source venv/bin/activate             # Windows: venv\Scripts\activate
pip install -e ".[web,dev]"

cp .env.example .env
export WIZVERIFY_SITE_URL=http://127.0.0.1:8765
export WIZVERIFY_JOBS_DIR=./web_data/jobs
export WIZVERIFY_WISHLIST_PATH=./web_data/wishlist.txt

uvicorn web.server:app --host 127.0.0.1 --port 8765 --workers 1
```

打开 `http://127.0.0.1:8765/` 即可使用。**不要使用多个 Worker**：任务状态、并发信号量、限流器均在单进程内存中。

## 生产部署（Ubuntu 22.04，1 核 / 4GB，单 Worker）

推荐使用 systemd 或 Docker（仓库均已提供配置）：

- `wizverify.service`：systemd 单元，非 root 用户 `wizverify`，监听 `127.0.0.1:8765`，`--workers 1`，异常自动重启与安全加固选项。
- `Dockerfile` / `docker-compose.yml`：只读根文件系统、资源限制、端口仅发布到 `127.0.0.1:8765`、数据卷 `/opt/wizverify/web_data`。
- `Caddyfile.example`：现有 Caddy 反向代理配置示例（TLS、转发真实 IP、HSTS）。
- 配置模板：`.env.example`。

详细步骤（系统用户、目录权限、安装依赖、字体、防火墙出站建议、健康检查、更新回滚）见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)。

关键默认限制：

- 单任务并发 `WIZVERIFY_MAX_INFLIGHT=1`，等待队列最多 `WIZVERIFY_MAX_QUEUE=4`；
- 单任务硬超时 `WIZVERIFY_MAX_JOB_SECONDS=300`（长上下文模式自动放宽到 300/900 秒）；
- 提交限流默认 3 次 / 10 分钟 / IP，probe 15 次 / 分钟 / IP；
- 报告保留 `WIZVERIFY_REPORT_RETENTION_DAYS=30` 天，自动清理；
- 未启用多 Worker；未经过压测前请保持保守配置。

## 安全设计摘要

- **SSRF / DNS Rebinding**：`src/relay_detector/netguard.py` 在提交校验与每次 TCP 连接时解析并校验全部 IP（拒绝 loopback、私网、链路本地、云元数据、保留地址、IPv6 本地/私网/映射地址等），连接固定到已校验 IP；禁止跟随重定向；忽略环境代理。详见 [`docs/SECURITY_HARDENING.md`](docs/SECURITY_HARDENING.md)。
- **API Key**：仅存在于任务内存，不写元数据/报告/日志/磁盘；错误信息与报告递归脱敏；base_url 去除 userinfo/query/fragment；probe 缓存使用加盐哈希；测试会扫描任务目录确认原始 key 不落盘。
- **报告与前端**：Jinja 自动转义、受控资源才使用 `|safe`、JSON-LD 转义 `</`、CSP 与安全响应头、请求体大小限制、job_id 白名单校验。
- **重启恢复**：元数据仅保存状态（不含 key）；服务启动时把遗留运行中任务标记为中断，已报告保持可访问，不留永久卡住的任务。

## 测试

```bash
python -m pytest -q
```

测试覆盖：原检测引擎/协议测试、SSRF/DNS Rebinding、队列/超时/重启恢复/保留期清理、API Key 不落盘、XSS 转义、三语页面与资源一致性、语言切换与报告 URL 保持、错误页与安全响应头。结果记录见 [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md)。

## CLI

原 CLI 保留：

```bash
relay-detector detect --base-url https://api.example.com --api-key sk-... --model claude-sonnet-4-6 --mode full
# 也安装了 wizverify 入口
wizverify --help
```

CLI 用于本地调试；Web 服务不通过命令行传递用户 API Key。不要在共享服务器的命令行上直接传递真实 key。

## 文档索引

- [`docs/ANALYSIS_REPORT.md`](docs/ANALYSIS_REPORT.md) — 原项目源码分析、安全/部署问题与 AGPL 义务。
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — 生产部署（systemd / Docker / Caddy / 防火墙建议）。
- [`docs/SECURITY_HARDENING.md`](docs/SECURITY_HARDENING.md) — 安全加固实现与审计方式。
- [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md) — 测试与基准结果、未覆盖项。
- [`docs/DIFF_FROM_UPSTREAM.md`](docs/DIFF_FROM_UPSTREAM.md) — 与原项目的差异说明。
- [`docs/AGPL_COMPLIANCE.md`](docs/AGPL_COMPLIANCE.md) — AGPL 合规说明。
- [`docs/OPEN_ISSUES.md`](docs/OPEN_ISSUES.md) — 未解决问题与后续事项。
- [`README_EN.md`](README_EN.md) / [`README_RU.md`](README_RU.md) — 英文 / 俄文说明。

## 许可证与来源

- License: **AGPL-3.0-or-later**（见根目录 [`LICENSE`](LICENSE)）。
- Upstream: [canarybyte/veridrop](https://github.com/canarybyte/veridrop)。
- WizVerify 的修改版本同样以 AGPL-3.0-or-later 发布，保留原作者版权与贡献；网络用户可通过 `/source` 页面获取对应版本完整源代码的说明，管理员应配置 `WIZVERIFY_REPO_URL` 指向公开仓库。
