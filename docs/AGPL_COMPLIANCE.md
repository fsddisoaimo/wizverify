# AGPL-3.0-or-later 合规说明

WizVerify 是基于 `canarybyte/veridrop` 修改的衍生作品，整体继续以 **GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)** 发布。

## 已保留的内容

- 根目录 `LICENSE` 文件（GNU AGPL v3.0 完整条款）保持原样，未删除、未替换。
- `pyproject.toml` 中保留 `license = "AGPL-3.0-or-later"` 与 `license-files = ["LICENSE"]`，并保留 `Upstream = "https://github.com/canarybyte/veridrop"` 链接。
- 原项目贡献与版权不被删除或伪装成 WizVerify 原创：
  - 页脚保留“基于 canarybyte/veridrop 修改 / Based on canarybyte/veridrop / На основе canarybyte/veridrop”；
  - 新增 `/source` 页面说明上游项目与版权；
  - `README.md` / `README_EN.md` / `README_RU.md` 明确项目来源与上游仓库地址；
  - 原上游文档（`DESIGN.md`、`CHANGELOG.md`、`SECURITY.md`、`CONTRIBUTING.md`、`docs/REFACTOR_v2_PROTOCOLS.md` 等）未被删除，保留原作者信息。
- 第三方依赖许可证未被移除（`httpx`、`pydantic`、`typer`、`rich`、`rapidfuzz`、`fastapi`、`uvicorn`、`jinja2`、`pillow`、`python-multipart` 等继续按各自许可证使用）。

## AGPL 第 13 条：网络用户源代码获取

AGPL 第 13 条要求：修改版本通过网络向用户提供服务时，须向这些用户提供对应版本的完整源代码获取方式。WizVerify 的实现：

1. 页头 GitHub/源码链接与页脚“GitHub 源码 / 安全策略 / 贡献指南 / License”链接：
   - 当环境变量 `WIZVERIFY_REPO_URL` 配置时，指向该公开仓库（新仓库地址尚未确定，因此未写死在代码中）；
   - 未配置时，统一指向 `/source` 页面。
2. `/source` 页面（三语言本地化）明确说明：
   - 本部署版本在 AGPL-3.0-or-later 下发布；
   - 网络用户有权获取对应版本的完整源码；
   - 管理员可通过 `WIZVERIFY_REPO_URL` 提供公开仓库地址；未配置时用户可联系服务运营者获取源码；
   - 上游项目 canarybyte/veridrop 与许可证信息。

**运营要求**：新 GitHub 仓库地址确定后，请在 `.env` 中设置 `WIZVERIFY_REPO_URL`（并重启服务），确保 `/source` 与页脚链接指向对应版本的源码仓库。如果对代码做了进一步修改，需保证公开仓库与线上版本一致。

## 其他合规注意

- 不得从衍生版本中移除 AGPL 声明或许可证，也不得增加额外使用限制。
- 分发或部署修改版本时，需同时向网络用户提供完整对应源码（包括 `src/`、`web/`、脚本与本次修改）。
- 本项目的 `LICENSE` 文件与上游一致；第三方组件版权声明保留在各自依赖包中，未做删除。
