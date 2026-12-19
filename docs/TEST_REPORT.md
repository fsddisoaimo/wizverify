# WizVerify 测试报告

测试日期：2026-12-18（本地开发环境）
最终命令：`python -m pytest -q`
最终结果：**352 passed**（0 failed），14 条第三方库弃用警告（langsmith / starlette），耗时约 15.16s。

## 1. 测试环境

- 操作系统：Windows（本地开发机）
- Python：3.14.6（项目要求 >= 3.10）
- 主要依赖：httpx 0.28.1 / httpcore 1.0.9 / FastAPI 0.141.1 / Jinja2 3.1.6 / Pillow 12.3.0
- 测试依赖：pytest 9.2.0、pytest-asyncio、respx 0.23.1（另安装了项目运行时依赖 rapidfuzz、typer、rich、python-multipart）
- 数据目录：测试通过 `VERIDROP_JOBS_DIR` / `WIZVERIFY_JOBS_DIR` 指向临时目录，不接触 `/opt` 路径。

## 2. 原项目功能回归

| 领域 | 结果 |
|---|---|
| 原测试套件（检测器、协议客户端、评分器、比较器、长上下文、排行榜、probe、限流等 20 个测试文件） | 273 passed |
| 新增 SSRF/网络防护与 Web 安全/国际化测试（`tests/test_netguard.py`、`tests/test_wizverify_web.py`） | 79 passed |
| 合计 | **352 passed** |

说明：原测试中 `respx` 拦截路径在改用 `safe_async_client()` 后仍正常工作；原 `_route`/`_seo_meta_for_report` 等被测接口保持兼容（默认语言 `zh-CN` 时 SEO 标题仍包含“存在风险”等原中文输出与模型名）。

## 3. 品牌检查

- `web/templates/*.html`：无 `\bVeridrop\b` 用户可见品牌（测试断言）。
- `web/static/app.js`、`web/static/style.css`：无 `veridrop` 字符串；内部 JS 全局名改为 `wizSetModelChoices` / `wizBestByProtocol`，sessionStorage/localStorage 键改为 `wizverify:*` / `wizverify_faq_mode`。
- `web/static/favicon.svg`：已重绘为盾形 “W” 渐变标识，旧 `<circle>` + 对勾图形已移除。
- 新 Logo `web/static/logo.svg`（深浅背景适配的 SVG 锁版）、新 `favicon.svg`、新 `web/static/og-image.png` 存在并可访问。
- 页脚/页头/页面源码无旧域名 `veridrop.org`；`robots.txt`、`llms.txt`、`sitemap.xml` 已改为新品牌并使用可配置 `WIZVERIFY_SITE_URL` 替换占位域名。
- 保留项（符合 AGPL 与来源声明要求）：
  - 页脚/`/source`/README 中的 “基于 canarybyte/veridrop 修改” 归属说明；
  - `LICENSE` 保持原样（GNU Affero General Public License v3.0）；
  - `pyproject.toml` 的 Upstream 链接；
  - 上游历史文档（`DESIGN.md`、`CHANGELOG.md`、`SECURITY.md`、`CONTRIBUTING.md`、`docs/REFACTOR_v2_PROTOCOLS.md`、`docs/SEO_AI_GEO_PLAN.md`、`reports/`、`.github/`）保留原项目信息；
  - 检测器内部探测文本 `veridrop stream check` 保留（非用户界面，保证检测行为与原有测试一致，已在差异与遗留问题中记录）。

## 4. 国际化检查

- 三份语言资源 `web/locales/{zh-CN,en,ru}.json` 结构完全一致（键集合递归对比通过）。
- 英文、俄文资源中不含中日韩统一表意文字（代码扫描通过）；俄文包含真实西里尔文内容，非机器逐字直译风格，技术术语（API、JSON、HTTP、Claude、OpenAI、Gemini、Thinking Signature、usage、stream 等）保留。
- FAQ 共 8 个分类、39 个问答，三语的分类 ID/问题 ID/顺序完全一致；锚点链接稳定。
- 页面覆盖测试：
  - `/`、`/en/`、`/ru/`、`/en/claude`、`/ru/openai`、`/en/gemini`、`/ru/faq`、`/en/leaderboard`、`/ru/source` 均返回 200、`<html lang>` 正确、对应语言标题/内容存在；英文/俄文页面除语言切换按钮中的原生“中文”外无中文 UI 残留。
  - 报告页 `/r/{id}` 在 zh-CN / en / ru 下分别渲染“检测结果 / Check result / Результат проверки”，验证等级“加密级 / Cryptographic-level / Криптографическая проверка”正确显示；英文/俄文报告注释不混入中文 `evaluation_zh`。
  - JPG 报告按语言分别生成（默认 `.jpg`、英文 `.en.jpg`、俄文 `.ru.jpg`），内容为有效 JPEG（`FF D8` 开头）。
- 语言切换测试：
  - `/claude?lang=en` → 302 到 `/claude` 并设置 `wv_lang=en`，后续页面为英文；
  - `/lang/ru?next=/r/fixedjob01` → 303 到 `/r/fixedjob01`，报告 ID 不变且页面为俄文；
  - 刷新后 cookie 保留语言；
  - `/en/openai` 前缀 URL 优先使用英文并设置 cookie，内部链接保持 `/en/...` 前缀；
  - `next=//evil.example` 被回退到 `/`，无开放重定向；
  - 分享报告 URL 不因语言切换改变（普通模式下始终为 `/r/{id}`）。
- 布局：为语言切换器、长俄文/英文文本补充了换行策略与中等宽度断点样式；本地截图级视觉检查未在真实浏览器中进行（见遗留问题），通过 HTML 结构/样式检查与响应式规则降低溢出风险。

## 5. 核心检测功能验证方式与结果

- **原检测引擎测试**：原项目 273 项测试全部通过，覆盖 Claude/OpenAI/Gemini 检测器逻辑、长上下文、评分器、比较器、客户端、baseline、协议隔离等。
- **Web 任务全链路（模拟 runner）**：通过替换 `jobs._run_anthropic` 为测试 Outcome，验证：
  - `/api/detect/claude` 创建任务并返回 `job_id`；
  - `/api/status/{id}` 状态由 `queued` → `done`；
  - `web_data/jobs/anthropic/{id}.json` 正确保存报告；`/api/result/{id}.json` 可读取；
  - `/r/{id}`、`/r/{id}.jpg` 正常；
  - 排行榜聚合出现目标域名；`/sitemap.xml` 包含报告 URL。
- **未执行项（如实说明）**：本地环境没有可用的真实 Claude / OpenAI / Gemini API Key，因此没有向真实上游中转站发送检测请求；三协议真实检测的最终验收需要在预发环境使用测试 key 进行（详见 `docs/OPEN_ISSUES.md` 第 3 条）。没有用模拟数据冒充真实检测成功；模拟仅用于验证 Web 任务/报告/渲染/脱敏链路。

## 6. 安全测试结果

| 测试项 | 结果 |
|---|---|
| SSRF：loopback / 127.0.0.0/8 / 私网 / 169.254.169.254 / CGNAT / 组播 / 保留地址 / IPv6 本地、ULA、link-local、IPv4-mapped、6to4、Teredo、NAT64 | 全部判定为禁止（`test_netguard.py`） |
| 特殊表达式：`0`、十进制整数 IP `2130706433`、localhost、metadata、单标签主机、userinfo、非 http(s)、fragment、非法端口、控制字符 | 解析/校验阶段拒绝（`test_netguard.py` + API 400 测试） |
| DNS 混合公网/私网结果 | 整体拒绝，不会只挑公网 IP 继续 |
| DNS Rebinding | 提交校验返回公网 IP、连接时解析变为 `127.0.0.1` → `GuardedAsyncBackend.connect_tcp` 抛出 `ConnectError`，未调用底层连接 |
| 连接级 IP 固定 | 模拟解析为 `93.184.216.34`，底层 `connect_tcp` 收到的是 IP 字面量而非主机名 |
| 重定向 / 环境代理 | `safe_async_client` 断言 `follow_redirects is False`、`trust_env is False`、使用 `GuardedAsyncHTTPTransport` |
| 路由级 SSRF 拒绝 | `/api/detect/claude` 对 9 类内网/元数据/凭据/非 http 地址均返回 400 且不会到达 `jobs.submit`；`/api/probe` 对 `127.0.0.1` 返回 `ok=false` 且不调用 `probe_relay` |
| DNS 失败本地化错误 | 返回 400 且英文错误包含 “resolve” |
| API Key 日志/磁盘泄漏 | 任务报告 JSON、状态 JSON、`_state/*.json` 元数据、JPG、HTML 页面、API 响应均不含原始 key 或片段；异常信息中的 key 被替换为 `[REDACTED]`；`base_url` 的 query 参数不进入报告或状态 |
| XSS | 恶意 `<script>` 作为模型名与 `evaluation_zh` 注入报告时被 HTML 转义（`&lt;script&gt;`），页面不出现原始 `<script>alert(...)</script>` |
| 并发/队列限制 | 慢任务运行时达到队列上限（`_MAX_QUEUE=0`）再次提交抛出 `QueueFullError`（API 层对应 429）；释放后新任务可正常完成 |
| 硬超时 | `WIZVERIFY_MAX_JOB_SECONDS=0.05` 时挂起 runner 在 2 秒内被终止并标记 `error`，`queue_stats()["running"]==0`，信号量释放后后续任务正常完成 |
| 报告体积上限 | `MAX_REPORT_BYTES=50` 时任务失败为 `report_too_large`，不写报告文件 |
| 服务重启 | 预置 `running` 元数据后启动应用，`/api/status/{id}` 返回 `status=error` 与本地化 `interrupted_by_restart` 提示，`/r/{id}` 正常返回状态页 |
| 过期任务清理 | 10 天前报告/JPG 在保留期 1 天时被删除，新文件保留；`retention_days=0` 不删除任何文件 |
| 请求体限制 | 超 64KB POST 返回 413 与本地化提示 |
| 安全响应头 | 页面返回 CSP（含 `default-src 'self'`、`frame-ancestors 'none'`）、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy`、`Cache-Control: no-cache, must-revalidate` |
| 路径/ID 校验 | 非法 job_id 返回 404；路径穿越形式无效 |

## 7. 性能测试（本地模拟任务）

测试方式：在本地单进程内使用模拟 runner（每次 `await asyncio.sleep(0.02)` 模拟异步等待），连续提交 5 个 `standard` 任务，统计从提交到全部完成的墙钟时间、进程 CPU 时间与 Windows 进程峰值工作集（`GetProcessMemoryInfo`）：

| 指标 | 结果 |
|---|---|
| 任务数 / 完成状态 | 5 / 5 全部 `done` |
| 连续 5 任务墙钟时间 | 约 0.38s（另一次运行约 0.68s，受解释器启动/环境波动影响） |
| CPU 时间（峰值参考值） | 约 0.16s（另一次约 0.11s） |
| 进程峰值工作集（Windows 开发环境，含依赖导入） | 约 48.3 MB（导入后基线 47.9 MB） |
| 模拟报告文件大小 | 约 1.4 KB（精简模拟结果；真实报告取决于上游响应字段与长上下文探测，可能更大，已受 `MAX_REPORT_BYTES` 限制） |
| 排队行为 | 默认 `MAX_INFLIGHT=1`、`MAX_QUEUE=4`，第 6 个未完成任务被拒绝（队列满） |
| 服务重启后报告读取 | 已验证（测试中读取磁盘报告与元数据恢复） |
| 外部 API 请求数量 | 未实测（无真实 key，不向真实上游发送）；原完整模式的请求数量取决于协议/模式与长上下文选项，受单任务超时与并发限制保护 |

**结论与边界**：上述数据只反映 Web 层/队列/报告序列化开销，不代表真实检测耗时。真实检测的耗时与内存主要取决于外部 API 响应时间与长上下文输入体积。未在本机之外的目标 Ubuntu 22.04 1 核 4GB 服务器上压测，因此**不宣称支持的具体并发用户数**；当前保持 1 并发 + 4 排队，需按 `docs/OPEN_ISSUES.md` 在目标主机复测并记录。

## 8. 尚未验证 / 遗留项

- 使用真实 API Key 的 Claude / OpenAI / Gemini 真实上游端到端验收（本地无 key）。
- 目标 Ubuntu 22.04 生产主机的真实 CPU/内存/耗材/防火墙复测。
- 真实浏览器中的俄文长文本视觉回归（已做 HTML 扫描与响应式样式约束，未做截图对比）。
- 新 GitHub 仓库地址配置与 `/source` 实际链接确认（需运营提供地址）。
- 其它原项目遗留问题见 `docs/OPEN_ISSUES.md`。
