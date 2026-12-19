# 未解决问题与后续事项清单

## 需要运营配置 / 后续提供

1. **新 GitHub 仓库地址**：按要求未写死。新地址确定后请在 `.env` 设置 `WIZVERIFY_REPO_URL` 并重启服务，页头/页脚/`/source` 将自动指向该仓库（AGPL 第 13 条源码提供）。未配置时 `/source` 提示联系运营者。
2. **`WIZVERIFY_SITE_URL`**：默认值为占位域名 `https://wizverify.example`，上线前必须设置为真实站点域名，否则 canonical/OG/sitemap/报告归属会使用占位域名。支持带子路径，例如 `https://你的域名/benchmark`（应用自动提取 base path，Caddy 用 `handle_path /benchmark/*` 剥离前缀，详见 `docs/DEPLOYMENT.md` 第 1.1 与第 4 节）。
3. **真实外部 API 验证**：本次在本地环境未持有用户的真实 Claude / OpenAI / Gemini API Key，核心检测的成功路径使用模拟 runner 验证了任务/报告/渲染/脱敏流程；三协议的真实上游请求、错误码与检测分数需在有可用测试 key 的预发环境再跑一次验收（不得用模拟数据冒充真实检测成功）。
4. **Ubuntu 目标机性能复测**：本地基准在 Windows Python 3.14 开发环境以模拟 runner 测得（5 个连续任务 CPU 峰值时间约 0.16s、进程峰值工作集约 48MB、报告约 1.4KB/3KB），真实检测的耗时/内存主要来自外部 API 等待与真实响应体积，需在目标 Ubuntu 22.04 单核 4GB 主机上复测并记录实际 CPU/内存峰值。不要据此宣称可支持的并发用户数；当前配置保守为 1 并发 + 4 排队。

## 原项目遗留 / 文档与实现差异

5. **Gemini 检测说明与实际协议差异（已如实标注）**：源码中 Gemini 客户端实际通过 OpenAI 兼容 `POST /chat/completions` 探测；原项目结果页/FAQ 部分历史文案描述了 Gemini 原生字段（`generateContent`、`candidates`、`safetyRatings`、`usageMetadata`），但实际检测走 OpenAI 兼容字段。本次保留原检测逻辑与文案结构，在 `docs/ANALYSIS_REPORT.md` 记录差异；后续如需让说明完全贴合实现，应在确认 Gemini 协议检测器的实际字段检查后再细化文案。
6. **检测项数量文案**：Claude 有 12 个展示维度（含 opt-in 的 `long_context`），原文档/FAQ 中不同位置出现 11/12 项混用；OpenAI 有 8 个维度（含 opt-in `long_context`），原 FAQ 个别位置写 7 项。已在新语言资源中尽量统一为实际维度数，仍需在后续维护中保持一致。
7. **内部检测 Prompt 字符串**：`integrity` 检测器的 `veridrop stream check` 文本保留以保持检测行为和原有测试兼容；若未来更名，需要同步修改检测器与相关测试并重新做基线对照。
8. **Gemini 的“原生能力”相关检测项**：`model_info` 等检测器在原实现中检查部分 Gemini 风格字段；本次未改动任何检测算法或权重，真实效果仍以目标中转站实际响应为准。
9. **`token_billing` / `token_parity` 的基线校准**：仍依赖可选的服务端 `OPENAI_API_KEY` 或本地参考缓存路径（已兼容 `WIZVERIFY_*` 与旧变量）；未配置时对应检测项可能 skip 或 fallback，不影响其他检测项。
10. **CLI 的 `--api-key` 参数**：上游 CLI 为本地调试保留命令行 key 参数；Web 服务不调用 CLI、不在命令行传递用户 key。若未来封装 CLI 子进程，需改为内存/环境变量方式并避免 `ps` 泄露。

## 安全与运维注意

11. **DNS 解析与主机防火墙**：SSRF 防护已在连接时解析并固定 IP、禁止重定向和代理；仍建议在主机防火墙层限制服务出站到公网 80/443，具体规则需结合现有 Docker/Caddy 防火墙实现，本次未修改宿主机防火墙。
12. **报告保留期与排行榜**：默认 30 天自动清理报告；排行榜只聚合保留期内的报告。如果业务需要长期保留历史排行，需要调整 `WIZVERIFY_REPORT_RETENTION_DAYS` 或增加归档方案，并评估单核 4GB 下 `leaderboard.aggregate()` 的扫描成本。
13. **多 Worker 扩展**：任务状态、信号量、限流器均在进程内，必须保持单 Worker；若未来需要多 Worker，需先引入共享存储（如 Redis）并完成跨进程一致性测试。
14. **报告分享公开性**：`/r/{id}` 为匿名公开链接，虽已脱敏 key 与 URL query，但仍包含用户提交的目标域名与检测结果；页面 FAQ 已提示私有中转站不要分享链接。如需私有报告，需要新增 opt-in 机制（原项目预留但未实现）。
15. **JPG 字体依赖**：中/俄文 JPG 渲染依赖系统字体（Ubuntu 需 `fonts-noto-cjk`，Docker 镜像已包含；Windows 本地加入微软雅黑/Arial 回退）。极简系统缺少字体时会退回默认字体导致非拉丁字符显示不佳。
16. **旧上游资源文件**：`DESIGN.md`、`CHANGELOG.md`、`SECURITY.md`、`CONTRIBUTING.md`、`docs/REFACTOR_v2_PROTOCOLS.md`、`docs/SEO_AI_GEO_PLAN.md`、`reports/`、`.github/` 等上游文档/模板仍保留原项目品牌与历史链接，以便保留版权与项目来源；它们不是运行时面向用户的页面。如需完全统一品牌，可在后续文档整理中逐份审校（不要删除版权/许可内容）。
