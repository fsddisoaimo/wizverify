# 阶段 1 源码分析与风险报告

> 分析对象：`canarybyte/veridrop`（AGPL-3.0-or-later），改造目标：WizVerify。
> 分析日期：2026-12-18。本次改造的原则是保留原有检测能力、算法、指标定义和报告数据结构，仅做品牌、国际化与生产安全加固。

## 1. 原有功能清单

- **三种协议检测**
  - Claude / Anthropic：12 项检测维度（identity、behavioral_signature、thinking_signature、consistency、knowledge、pdf、structured_output、protocol、integrity、token_usage、message_id、long_context）。
  - OpenAI：8 项（basic_request、model_consistency、function_calling、structured_output、protocol、integrity、token_billing、long_context）。
  - Gemini：7 项（basic_request、model_info、function_calling、structured_output、protocol、integrity、token_usage），通过 OpenAI 兼容 `POST /chat/completions` 探测。
- **检测深度**：quick / standard / full；长上下文标准档、极限档（opt-in）。
- **Web 流程**：提交表单 → `/api/probe` 预探测模型列表 → `/api/detect/*` 预检（preflight）并入队 → 后台任务运行 → `/r/{job_id}` 状态轮询 → 检测报告（HTML + JSON + JPG）。
- **辅助功能**：跨协议一键跳转（sessionStorage handoff）、报告分享/复制链接、JPG 卡片生成、中转站红黑榜（按域名聚合、贝叶斯加权）、每域名历史详情页、FAQ（中文 39 问）、`robots.txt` / `llms.txt` / 动态 `sitemap.xml`、JSON-LD（SoftwareApplication / FAQPage / HowTo / Article / BreadcrumbList / ItemList）、wishlist 邮箱收集。
- **CLI**：`relay-detector`（保留全部原命令与检测逻辑）。

## 2. 页面与路由清单

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | Hub 首页 |
| GET | `/claude`、`/openai`、`/gemini` | 三协议检测页 |
| GET | `/leaderboard`、`/leaderboard/{domain}` | 红黑榜与域名详情 |
| GET | `/faq` | FAQ |
| GET | `/r/{job_id}` | 检测报告 / 运行状态页 |
| GET | `/r/{job_id}.jpg` | 报告 JPG |
| GET | `/api/status/{job_id}` | 任务状态 |
| GET | `/api/result/{job_id}.json` | 报告 JSON |
| POST | `/api/probe` | `/v1/models` 预探测 |
| POST | `/api/detect`、`/api/detect/claude`、`/api/detect/openai`、`/api/detect/gemini` | 提交检测 |
| POST | `/api/wishlist` | 邮箱候补 |
| GET | `/healthz`、`/robots.txt`、`/llms.txt`、`/sitemap.xml` | 运维/SEO |

改造新增：`GET /source`（AGPL 源码获取说明）、`GET /lang/{code}`（切换语言并保留当前路径/报告 ID）、语言前缀 `/zh-CN`、`/zh`、`/en`、`/ru`（中间件重写路径，优先于 cookie）。

## 3. 需要修改的文件

- 协议 HTTP 客户端：`src/relay_detector/protocols/{anthropic,openai,gemini}/client.py`（接入 SSRF 安全传输）。
- 探测模块：`web/probe.py`（安全传输、去掉明文 key 的缓存键哈希、错误响应脱敏）。
- 任务队列：`web/jobs.py`（并发/队列上限、硬超时、状态元数据、重启恢复、保留期清理、报告清洗与大小限制）。
- 限流：`web/ratelimit.py`（支持多桶）。
- 排行榜数据目录与文件大小：`web/leaderboard.py`。
- FAQ：`web/faq_data.py`（改为读取语言资源，保持旧常量和 API 兼容）。
- Web 路由：`web/server.py`（国际化、语言切换、SSRF 提交校验、请求体上限、安全响应头、错误处理、JSON-LD、图片本地化、来源页）。
- JPG 报告：`web/image_report.py`（新品牌、三语标题/状态/指标/备注、字体回退）。
- 模板：`web/templates/*.html`（全部改为 `t()` 键值渲染，移除硬编码中文与旧品牌）。
- 前端：`web/static/app.js`、`style.css`、`favicon.svg`、`llms.txt`、`robots.txt`、`sitemap.xml`。
- 配置/部署：`.env.example`、`pyproject.toml`、`deploy.sh`、`bench.sh`、`veridrop.service`（改为 `wizverify.service`）。
- 少量环境变量兼容：`token_billing.py`、`token_parity.py`。

## 4. 需要新增的文件

- `src/relay_detector/netguard.py`：SSRF + DNS Rebinding 防护（解析与连接阶段校验、IP 固定连接、禁止重定向、忽略环境代理）。
- `web/config.py`：环境变量配置（兼容 `WIZVERIFY_*` 与旧 `VERIDROP_*`）。
- `web/i18n.py`、`web/locales/zh-CN.json`、`en.json`、`ru.json`：统一的三语资源（界面、服务端消息、FAQ、SEO、JPG）。
- `web/seo.py`：本地化 JSON-LD 构建。
- `web/templates/source.html`、`web/templates/error.html`。
- `web/static/logo.svg`、`web/static/og-image.png`、新视觉 `favicon.svg`。
- `wizverify.service`、`Dockerfile`、`docker-compose.yml`、`Caddyfile.example`。
- `README_EN.md`、`README_RU.md`、`docs/*`、新增测试文件。

## 5. 需要删除或替换的品牌资源

- 旧 Logo 图形（base.html 内联圆环+对勾、`favicon.svg` 圆环+对勾）→ 全部替换为新的盾形 “W” 标识（渐变青绿→蓝、独立 SVG + 内联实现，适配深浅背景）。
- 旧品牌文案 `Veridrop`、`veridrop.org`、`canarybyte/veridrop` 在前端页面/脚本/样式的可见引用 → 替换为 `WizVerify` 与可配置 `WIZVERIFY_SITE_URL`。
- 原项目 Google Analytics ID `G-LWRPQF2182`、`deploy.sh` 中硬编码服务器 IP `156.227.236.49` → 移除；分析 ID 改为可选环境变量，部署脚本改为必须显式传 host。
- `veridrop.service` → 替换为 `wizverify.service`。

## 6. 原有安全问题（改造前）

1. **SSRF / DNS Rebinding**：`base_url` 仅检查 `http(s)://` 前缀，没有限制 localhost、私网、链路本地、云元数据（169.254.169.254）、IPv6 本地/私网、特殊 IP；客户端直接用 `httpx.AsyncClient` 连接，未防护 DNS 重绑定；未禁止/校验重定向。
2. **任务并发与资源**：`_MAX_INFLIGHT=6`，无等待队列上限；`_run` 没有整体硬超时；无提交频率限制；无请求体大小限制；报告无大小上限；完成后内存 `_JOBS` 无上限清理。
3. **任务恢复**：仅完成报告落盘，进行中/排队任务只存在内存；服务重启后 `/api/status` 返回 404，无法区分“不存在”与“被重启中断”。
4. **报告存储与隐私**：报告永久保存、无自动清理；报告直接保存上游响应文本，未递归清除可能回显的原始 key；`base_url` 未去除 query/userinfo。
5. **API Key 处理**：报告仅用 `mask_api_key` 脱敏，但错误字符串 `f"{type(e).__name__}: {e}"` 未脱敏；probe 缓存用未加盐 SHA-256(key) 作键；`token_billing` 读取 `/opt/veridrop/.env`；`probe` 上游错误摘录可能回显 key。
6. **XSS / 注入**：Jinja2 默认自动转义总体安全，但 `faq.html` 使用 `|safe`（内容为受控资源）；FAQ JSON-LD 直接嵌入 `<script>` 未对 `</` 转义；缺少 CSP 等安全响应头。
7. **路径与输入**：`job_id` 直接拼路径（路由限制单段，但仍缺少严格白名单校验）；`base_url`/`api_key` 无长度上限；存在未鉴权的 `/api/wishlist` 无频率限制。
8. **服务配置**：systemd 以 `root` 运行；`--forwarded-allow-ips='*'` 盲目信任 XFF；无 `NoNewPrivileges` 等加固项。
9. **文档不一致**：旧页面存在 “MIT 许可” 文案与 AGPL-3.0 冲突；部分功能数量文案（11/12 项、7/8 项）不一致，已统一修正面向用户的说明。

## 7. 生产部署问题（改造前）

- 单 worker 约束源于进程内任务状态/信号量/限流器，但原 systemd 使用 root 且默认绑定路径 `/opt/veridrop`。
- 缺少 Dockerfile、compose、Caddy 示例与完整 `.env.example`。
- 默认配置硬编码生产域名 `veridrop.org`、sitemap/robots 站点域名；站点 URL 不可配置。
- 缺少报告保留策略、清理任务、备份/权限说明。
- 部署脚本 `deploy.sh` 含真实 IP 并使用 `rsync --delete`，存在误删风险；已脱敏并要求显式主机。
- JPG 字体依赖系统 Noto CJK（原注释已提及）；Docker 镜像中已安装 `fonts-noto-cjk`，Windows 本地增加字体回退。

## 8. AGPL-3.0-or-later 需要遵守的事项

1. 保留 `LICENSE`（GNU AGPL-3.0）与 AGPL-3.0-or-later 声明，不得移除。
2. 保留原作者版权与贡献声明；README、页脚、`/source` 页面明确说明“基于 canarybyte/veridrop 修改”。
3. 通过网络提供服务的修改版本，须按 AGPL 第 13 条向网络用户提供对应版本的完整源代码获取方式：`/source` 页面 + 页脚/导航源码链接，仓库地址通过 `WIZVERIFY_REPO_URL` 配置（暂未写死新仓库地址）。
4. 衍生作品整体继续以 AGPL-3.0-or-later 发布，不增加额外限制；第三方依赖许可证不受影响。
5. 不得将原作者贡献伪装成 WizVerify 原创；`pyproject.toml` 保留 Upstream 链接。

## 9. 技术说明与真实实现的一致性核对

- **Claude**：`web/jobs.py` 将 anthropic 报告标记为 `DetectionTier.CRYPTOGRAPHIC`，`thinking_signature` 检测项验证 Claude thinking 块 `signature` 字段（Anthropic 服务端签名），权重 25%。与“100 分包含加密级 Thinking Signature 验证”一致。
- **OpenAI**：`DetectionTier.BEHAVIORAL`，检查 Chat Completions 协议、能力、usage 形状与后端指纹（不验证服务端签名）。与“行为/协议级”描述一致。
- **Gemini**：`DetectionTier.PROTOCOL`，实际通过 OpenAI 兼容 `/chat/completions` 探测，不提供加密级真伪证明。**注意事项**：原项目部分 Gemini 检测说明文案（结果页/FAQ 历史文案）沿用了 Gemini 原生字段（如 `generateContent`、`candidates`、`safetyRatings`）的描述，而实际客户端走的是 OpenAI 兼容协议；本次改造保留原检测逻辑，不伪造能力，仅在文档中如实标注该差异（见 `docs/OPEN_ISSUES.md`）。
- 加密级声明仅用于 Claude，未将 OpenAI / Gemini 描述为加密签名验证。
