# WizVerify 生产部署说明

目标环境：Ubuntu 22.04，1 核 CPU，约 4GB RAM，已有 Docker、Caddy 和其他业务容器。WizVerify 作为 WizModel 站点上的公开服务运行，WizVerify 自身不引入 Redis/数据库等重型基础设施。

> 关键约束：任务队列、并发信号量、限流器与运行中任务状态都在**单进程内存**中。除非先完成跨进程共享改造与测试，否则必须保持 **单 Uvicorn Worker**。

## 1. 环境变量

复制示例并修改（`chmod 600 .env`，不要提交真实密钥）：

```bash
cp .env.example .env
```

至少设置：

```dotenv
WIZVERIFY_SITE_URL=https://你的域名/benchmark
WIZVERIFY_REPO_URL=https://github.com/your-org/wizverify   # 新仓库地址就绪后填写；留空时页面使用 /source
WIZVERIFY_JOBS_DIR=/opt/wizverify/web_data/jobs
WIZVERIFY_WISHLIST_PATH=/opt/wizverify/web_data/wishlist.txt
WIZVERIFY_MAX_INFLIGHT=1
WIZVERIFY_MAX_QUEUE=4
WIZVERIFY_MAX_JOB_SECONDS=300
WIZVERIFY_REPORT_RETENTION_DAYS=30
```

全部变量见 `.env.example`。

### 1.1 子路径部署（`/benchmark`）

`WIZVERIFY_SITE_URL` 可以带路径前缀，例如 `https://你的域名/benchmark`。应用启动时会从该 URL 提取 `BASE_PATH=/benchmark`，并自动为页面链接、静态资源、表单/API 请求、语言切换重定向、canonical/OG、sitemap、robots 以及 API 返回的 `status_url` / `result_url` / `image_url` / `json_url` 加上该前缀。

推荐拓扑仍是 Caddy 在公网接收请求并剥离前缀后转发给回环上的应用（见第 4 节）：

- 公网访问 `https://你的域名/benchmark/...`，Caddy 用 `handle_path /benchmark/*` 将前缀剥掉，再代理到 `127.0.0.1:8765`。
- 应用内部路由仍从 `/` 开始；不要求改动 `app.mount("/static")`、systemd 启动命令或健康检查。
- 应用也能直接接受带前缀的请求（例如本地验证 `http://127.0.0.1:8765/benchmark/claude`），但生产环境请保持由 Caddy 剥离前缀。
- 如果部署在根路径，保持 `WIZVERIFY_SITE_URL=https://你的域名` 即可，原有行为不变。
- 不要把 `WIZVERIFY_SITE_URL` 只写成源站 `https://你的域名`，否则页面会生成根路径链接。

`/robots.txt` 与 `/sitemap.xml`：应用在子路径下生成的内容已包含 `/benchmark` 前缀。搜索引擎通常只抓取域名根目录的 `robots.txt`；如果该域名没有其他站点占用这两个路径，可按 `Caddyfile.example` 中的可选配置把根目录 `/robots.txt`、`/sitemap.xml` 也转发到应用。若根目录由其他站点管理，请在该站点的 robots 中引用 `https://你的域名/benchmark/sitemap.xml`。

## 2. 方案 A：systemd（推荐）

### 2.1 系统用户与目录

```bash
sudo useradd --system --home-dir /opt/wizverify --shell /usr/sbin/nologin wizverify
sudo mkdir -p /opt/wizverify /opt/wizverify/web_data/jobs
sudo chown -R wizverify:wizverify /opt/wizverify
```

### 2.2 安装代码与依赖

```bash
# 将项目源码放到 /opt/wizverify（例如通过 git clone 或 rsync）
cd /opt/wizverify
sudo python3 -m venv venv
sudo ./venv/bin/pip install --upgrade pip
sudo ./venv/bin/pip install -e ".[web]"
sudo chown -R wizverify:wizverify /opt/wizverify

# 可选中文字体，用于 JPG 报告渲染（推荐）
sudo apt-get update && sudo apt-get install -y fonts-noto-cjk
```

### 2.3 配置与启动

```bash
sudo cp .env.example .env
sudo nano .env                  # 填入站点 URL、仓库 URL 等
sudo chmod 600 .env
sudo chown wizverify:wizverify .env

sudo cp wizverify.service /etc/systemd/system/wizverify.service
sudo systemctl daemon-reload
sudo systemctl enable --now wizverify
sudo systemctl status wizverify
```

`wizverify.service` 的启动参数（锁定为单 Worker 且只监听回环）：

```
/opt/wizverify/venv/bin/python -m uvicorn web.server:app \
  --host 127.0.0.1 --port 8765 \
  --workers 1 \
  --log-level info \
  --proxy-headers \
  --forwarded-allow-ips=127.0.0.1 \
  --no-server-header
```

- `Restart=on-failure`、`RestartSec=3`：异常退出自动重启。
- 服务以非 root 用户 `wizverify` 运行，启用 `NoNewPrivileges`、`ProtectSystem=strict`、`ReadWritePaths=/opt/wizverify/web_data` 等加固项。
- 应用端口只绑定 `127.0.0.1:8765`，绝不直接对公网开放。

### 2.4 健康检查

```bash
curl -fsS http://127.0.0.1:8765/healthz
# {"ok":true,"ts":...}
```

## 3. 方案 B：Docker / Docker Compose

仓库根目录提供 `Dockerfile` 与 `docker-compose.yml`：

```bash
cp .env.example .env
# 填写 WIZVERIFY_SITE_URL / WIZVERIFY_REPO_URL 等（不要把 .env 打进镜像）
docker compose up -d --build
curl -fsS http://127.0.0.1:8765/healthz
```

特点：

- 应用容器同样为单 Worker（`--workers 1`）。
- 端口仅发布到宿主机回环 `127.0.0.1:8765:8765`，公网流量只能经 Caddy。
- 报告目录使用命名卷 `wizverify_data` 挂载到 `/opt/wizverify/web_data`。
- 容器只读根文件系统（`read_only: true`），限制 `mem_limit: 1g`、`cpus: 1.0`、`pids_limit: 128`，丢弃全部 capability。
- 镜像内置 `fonts-noto-cjk` 以支持中文 JPG 报告。

注意：容器内 uvicorn 使用 `--forwarded-allow-ips=*` 是为了接收宿主机 Caddy 经 `127.0.0.1:8765` 映射进来的 `X-Forwarded-For`。因为端口只发布到宿主机回环，外部客户端无法直连该端口。若希望更严格，可改用 `network_mode: host` 并把监听地址设为 `127.0.0.1`，再将 `--forwarded-allow-ips` 改为 `127.0.0.1`。

## 4. Caddy 反向代理示例

示例文件见仓库根目录 `Caddyfile.example`。子路径部署（对应 `WIZVERIFY_SITE_URL=https://你的域名/benchmark`）：

```caddyfile
wizverify.example {
    encode zstd gzip

    redir /benchmark /benchmark/ 308

    handle_path /benchmark/* {
        reverse_proxy 127.0.0.1:8765 {
            header_up X-Forwarded-For {remote_host}
            header_up X-Forwarded-Proto {scheme}
        }
    }

    # 可选：若根目录没有其他站点占用，可让爬虫也在域名根访问
    handle /robots.txt {
        reverse_proxy 127.0.0.1:8765
    }
    handle /sitemap.xml {
        reverse_proxy 127.0.0.1:8765
    }

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        -Server
    }
}
```

根路径部署则去掉 `redir` 与 `handle_path /benchmark/*`，改为：

```caddyfile
wizverify.example {
    encode zstd gzip
    handle {
        reverse_proxy 127.0.0.1:8765 {
            header_up X-Forwarded-For {remote_host}
            header_up X-Forwarded-Proto {scheme}
        }
    }
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        -Server
    }
}
```

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Caddy 负责 TLS 与 HTTP→HTTPS 跳转；应用本身也会输出 CSP、`X-Frame-Options`、`Referrer-Policy` 等安全响应头（见 `docs/SECURITY_HARDENING.md`）。

## 5. 主机防火墙建议（限制出站）

WizVerify 需要向用户提交的公开 API 地址发起 HTTPS 请求。在主机防火墙层面限制服务进程出站，可进一步降低被滥用为内网探测代理的风险。

示例（nftables，按实际网卡与 Caddy/其他容器规则调整，切勿直接照搬覆盖现有规则）：

```nft
# 仅允许 wizverify 服务出站到公网 80/443，拒绝到内网/元数据网段
# 具体实现需结合现有 Docker/其他业务规则，建议用独立 cgroup 匹配或网络命名空间
# 至少确保：127.0.0.0/8、10.0.0.0/8、172.16.0.0/12、192.168.0.0/16、
#           169.254.0.0/16、fc00::/7、fe80::/10 对应用出站不可达
```

应用层已经实现更细粒度的出站校验（IP 固定连接 + 重定向禁止），防火墙作为纵深防御。

## 6. 更新与回滚

```bash
sudo systemctl stop wizverify
# 备份 web_data（报告、状态、wishlist）
sudo rsync -a /opt/wizverify/web_data/ /opt/wizverify-web_data-backup/
# 更新代码并同步依赖
sudo ./venv/bin/pip install -e ".[web]"
sudo systemctl start wizverify
sudo journalctl -u wizverify -n 100 --no-pager
```

- 报告默认保留 `WIZVERIFY_REPORT_RETENTION_DAYS=30` 天，后台每小时清理一次；如需长期展示更多历史，请同时评估单核 4GB 下的 `leaderboard.aggregate()` 扫描开销与磁盘占用。
- 重启后，原进程中未完成的 `queued/running` 任务会从 `web_data/jobs/_state/*.json` 识别并标记为 `interrupted_by_restart`，不会永久卡住；已完成报告仍可通过 `/r/{job_id}` 访问。

## 7. 上线前自检

```bash
curl -I http://127.0.0.1:8765/                    # 检查安全响应头
curl -Is http://127.0.0.1:8765/benchmark/         # 子路径应用也能直接响应
curl -fsS http://127.0.0.1:8765/healthz
python -m pytest -q                               # 本地/预发环境
```

子路径部署额外检查：

```bash
curl -I http://127.0.0.1:8765/benchmark/claude
curl -I https://你的域名/benchmark/
curl -s http://127.0.0.1:8765/benchmark/robots.txt | grep '/benchmark'
curl -s http://127.0.0.1:8765/benchmark/sitemap.xml | grep 'https://你的域名/benchmark/'
```

重点验证：

1. 公网域名通过 Caddy 访问，`8765` 端口从外网不可达；子路径部署时 `/benchmark` 自动跳转到 `/benchmark/`，静态资源与 API 均带前缀。
2. 提交 `http://127.0.0.1`、云元数据地址被 400 拒绝。
3. 提交频率限制、队列满 429、单任务超时与重启恢复符合预期。
4. 报告目录权限仅 `wizverify` 可读写；`.env` 权限 600。
