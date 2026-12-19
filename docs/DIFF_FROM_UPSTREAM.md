# 原项目与 WizVerify 的差异说明

基准：`canarybyte/veridrop`（AGPL-3.0-or-later）。原则：保留检测能力、算法、指标定义、报告数据结构与核心业务逻辑；不引入重型依赖；不修改原有 API 接口路径（保留 `/api/detect` 兼容并保留 422 预检结构）。

## 一、品牌与资源

- 全站面向用户的品牌由 `Veridrop` 改为 `WizVerify`；新 Logo（盾形 “W” 渐变标识）替换原圆环+对勾图形，`favicon.svg` 重绘，生成 `og-image.png` 和 `logo.svg`。
- 页头新增右上角语言切换（中文 | English | Русский）；页脚按 WizVerify 品牌重写，保留上游版权归属行。
- 域名 `veridrop.org` 全部改为可配置 `WIZVERIFY_SITE_URL`（canonical/OG/sitemap/robots/llms/报告归属/图片）。
- 原硬编码 Google Analytics ID 移除，改为可选 `WIZVERIFY_GA_ID`（默认不启用）。
- 原 `deploy.sh` 中硬编码服务器 IP 移除，改为必须显式提供 `--host` 或环境变量。
- `veridrop.service` 替换为加固后的 `wizverify.service`；新增 `Dockerfile`、`docker-compose.yml`、`Caddyfile.example`。
- `pyproject.toml` 描述/作者/入口更新（新增 `wizverify` 命令，保留 `relay-detector`；保留 Upstream 链接；移除旧 Homepage 与旧 `veridrop` 入口）。

## 二、国际化（zh-CN / en / ru）

- 新增统一资源文件 `web/locales/{zh-CN,en,ru}.json`，覆盖：
  - 首页、Claude / OpenAI / Gemini 检测页、任务状态页、检测报告、排行榜与域名详情、FAQ、错误页/错误提示、来源页、候选项页；
  - 表单标签/占位符/按钮/表格/风险等级/检测步骤/进度/页脚/SEO Meta/JSON-LD/服务端错误与报告注释/JPG 报告文本；
  - 完整 FAQ（39 个问答，8 个分类）三语版本，锚点 ID 保持一致。
- 新增 `web/i18n.py`：服务端渲染翻译、语言检测（URL 前缀 > `?lang=` > cookie > Accept-Language > zh-CN）、`/lang/{code}` 切换、cookie 持久化（`wv_lang`）。
- 支持语言前缀路由 `/zh-CN`、`/zh`、`/en`、`/ru`；切换语言保留当前页面路径和报告 ID；普通模式下切换不改变 `/r/{id}` URL（仅设置 cookie）。
- 模板不再硬编码用户可见中文；Jinja 块由 `t()` 提供文案。`app.js` 的界面文案改为读取 `window.WV_I18N`。
- 报告页顶部验证等级与协议技术说明三语本地化：
  - Claude：加密级（Thinking Signature）；
  - OpenAI：行为/协议级；
  - Gemini：协议级；
  - 避免把协议兼容性误读为加密级真伪证明。FAQ 中同步提供完整说明。
- JPG 报告按请求语言生成并分别缓存（`.jpg` / `.en.jpg` / `.ru.jpg`），不混用语言。

## 三、安全与生产加固

- **SSRF / DNS Rebinding**：新增 `src/relay_detector/netguard.py`，三协议客户端与 probe 全部改用 `safe_async_client()`；提交时前置校验 + 连接时重新解析并固定到已校验 IP；禁止重定向、忽略环境代理；完整拦截私网/本地/链路本地/元数据/IPv6 特殊地址。
- **队列与资源**：`_MAX_INFLIGHT` 从 6 改为默认 1，新增队列上限（默认 4）、硬超时、排队超时、提交频率限制、请求体上限、报告大小上限、内存任务上限、报告保留期清理。
- **任务恢复**：新增 `_state/*.json` 元数据（不含 key），启动时把遗留 queued/running 任务标记为 `interrupted_by_restart`；`/api/status` 返回本地化中断错误。
- **API Key**：报告递归清洗、`base_url` 去除 userinfo/query/fragment、错误脱敏、probe 缓存加盐哈希、`_run` 结束清空局部引用；安全文档与测试验证不落盘。
- **Web 安全**：新增 CSP 等安全响应头、HTML 无缓存、语言 cookie、请求体 413、错误页本地化、job_id 白名单、路径穿越防护、wishlist 限流与长度限制。
- **部署**：非 root systemd + 加固选项、单 Worker 127.0.0.1:8765、Docker 只读根文件系统/资源限制、Caddy 示例、`.env.example` 完整配置。

## 四、兼容性与保留项

- 保留原 API 路径、请求字段、响应结构（`job_id`/`status_url`、422 `model_not_found` 结构）；新增字段不破坏旧响应。
- 保留 `report` JSON 字段结构；仅将 `base_url` 存储值清理为无 query/userinfo 形式，并递归清洗可能回显的 key。
- 保留原 `web.jobs` 对外函数签名（`submit`、`get`、`report_path`、`image_path`），保留测试夹具依赖的模块级 `JOBS_DIR`、`_JOBS` 等。
- 保留旧环境变量兼容：`VERIDROP_*` 仍可读取，`WIZVERIFY_*` 优先（`config.py`）。
- 保留原检测 Prompt 中的内部字符串 `veridrop stream check`（`protocols/openai/detectors/integrity.py`、`protocols/gemini/detectors/integrity.py`），因为它是检测算法/测试断言的一部分，不面向用户；修改会改变探测行为并使原测试失效。
- 原算法文件（`core/`、`detectors/`、`protocols/*/runner.py` 等）除 HTTP 客户端构造与两处环境变量路径兼容外未改动。
- 保留原 `LICENSE` 与上游文档；README 重写并新增英文、俄文版本。

## 五、文档与配置变更

- 重写 `README.md`；新增 `README_EN.md`、`README_RU.md`、`docs/ANALYSIS_REPORT.md`、`docs/DEPLOYMENT.md`、`docs/SECURITY_HARDENING.md`、`docs/AGPL_COMPLIANCE.md`、`docs/DIFF_FROM_UPSTREAM.md`、`docs/OPEN_ISSUES.md`、`docs/TEST_REPORT.md`。
- 新增测试：`tests/test_netguard.py`、`tests/test_wizverify_web.py`。
