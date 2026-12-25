# 部署与运维

本文提供当前单机 MVP 的部署方法，并说明升级为公网生产架构前必须补齐的能力。

## 部署边界

GitHub 负责保存源码和运行 CI，不会直接运行 FastAPI、PostgreSQL、MinerU 或 Qwen3-TTS。
推荐将前端构建为静态文件，后端运行在 Linux 主机或容器平台，数据库使用托管 PostgreSQL。

当前仓库包含后端 Dockerfile、PostgreSQL Job Store 和独立 Worker，因此以下方案适合单机和受控用户内测。
API 仍建议只运行一个 Uvicorn worker；Worker 是单独进程，和 API 共享数据库、运行配置及持久化目录。

```text
浏览器
  → HTTPS / Nginx 或负载均衡
  → 前端静态文件 + /api 反向代理
  → FastAPI（1 worker）
       ├─ PostgreSQL
       ├─ 持久化磁盘
       ├─ 独立后台 Worker（PDF/OCR/批次生成）
       └─ 独立模型、OCR 和 TTS 服务
```

受保护模式现已提供服务端会话和学生邀请；外网试用仍需 HTTPS 反向代理、密钥管理、备份和监控。
当前不需要额外 Redis 才能运行首版 Worker，异步架构取舍见 [ADR-004](adr/004-postgres-job-store-and-circuit-breaker.md)。

## 服务器准备

以下示例使用 Ubuntu 22.04/24.04、Python 3.12、Node.js 22.22.2+、Nginx 和 PostgreSQL。
示例路径、用户和域名需要替换为实际值。

```bash
sudo apt update
sudo apt install -y git nginx postgresql postgresql-client rsync python3.12 python3.12-venv
sudo adduser --system --group --home /opt/dotty-tutor dotty
sudo mkdir -p /opt/dotty-tutor /srv/dotty-tutor/data
sudo chown -R dotty:dotty /opt/dotty-tutor /srv/dotty-tutor
sudo -u dotty git clone https://github.com/ningkaikok/dotty-tutor.git /opt/dotty-tutor
```

本机 PostgreSQL 示例：

```bash
sudo -u postgres createuser --pwprompt dotty_app
sudo -u postgres createdb -O dotty_app dotty_tutor
```

使用云数据库时，应创建低权限应用账号、启用 SSL 并限制网络白名单。数据库密码中的特殊
字符需要 URL 编码。不要让 PostgreSQL 直接暴露到公网。

## 后端安装

先安装 uv 与 Corepack（安装步骤见各自官方文档），并确认 dotty 用户的登录环境可执行 `uv` 和 `pnpm`。以下手动部署固定在
`apps/api` 同步依赖，创建 `apps/api/.venv`；systemd 使用该固定布局，区别于本机启动脚本的根目录环境。

```bash
sudo -H -u dotty bash -lc 'cd /opt/dotty-tutor/apps/api && uv sync --frozen --no-dev'

sudo install -d -o dotty -g dotty /etc/dotty-tutor
sudo touch /etc/dotty-tutor/api.env
sudo chown dotty:dotty /etc/dotty-tutor/api.env
sudo chmod 600 /etc/dotty-tutor/api.env
```

`/etc/dotty-tutor/api.env` 示例：

```dotenv
DATABASE_URL=postgresql+psycopg://dotty_app:replace-with-url-encoded-password@db.example.com:5432/dotty_tutor?sslmode=require
DOTTY_DATA_DIR=/srv/dotty-tutor/data
# Keep local behavior unless private remote file recovery is configured explicitly.
DOTTY_FILE_STORAGE_BACKEND=local
# DOTTY_FILE_STORAGE_BACKEND=supabase
# DOTTY_SUPABASE_URL=https://project-ref.supabase.co
# DOTTY_SUPABASE_STORAGE_BUCKET=dotty-private
# DOTTY_SUPABASE_SERVICE_ROLE_KEY=inject-from-the-server-secret-store
CORS_ORIGINS=https://tutor.example.com
TRUSTED_HOSTS=tutor.example.com

MODEL_PROVIDER=codex
MODEL_NAME=default
OLLAMA_BASE_URL=http://127.0.0.1:11434
MINERU_COMMAND=/opt/dotty-tutor/.mineru-venv/bin/mineru

REVIEW_PROVIDER=codex
REVIEW_MODEL=gpt-5.6-sol
# 可选：限制 Codex 下拉框中的订阅模型
CODEX_MODELS=default,gpt-5.6-sol,gpt-5.6-luna,gpt-5.6-terra,gpt-5.5,gpt-5.4

TTS_PROVIDER=azure
AZURE_SPEECH_KEY=replace-with-secret
AZURE_SPEECH_REGION=eastasia
AZURE_SPEECH_VOICE=zh-CN-XiaoxiaoNeural
QWEN_TTS_URL=http://127.0.0.1:8020
AUTH_MODE=protected
AUTH_COOKIE_SECURE=1
TEACHER_BOOTSTRAP_SECRET=generate-at-least-32-random-characters-and-store-as-a-secret
```

要求：

- 数据库连接串和云服务密钥只放在服务器密钥文件或部署平台 Secrets 中。
- `DOTTY_DATA_DIR` 必须位于持久化磁盘。
- API 与 Worker 必须使用相同的 `DOTTY_FILE_STORAGE_BACKEND`、Supabase 项目地址、桶和服务端密钥。
- 正式 API、Worker 和业务脚本必须显式配置 PostgreSQL；`DOTTY_DATA_DIR` 只决定文件资产目录，缺少数据库配置会在启动前失败，不会回退到本机 socket 或本地文件。
- `CORS_ORIGINS` 填完整来源地址；`TRUSTED_HOSTS` 填域名，不使用任意通配符。
- 默认 `AUTH_MODE=demo` 只供可信本机操作者和完全合成数据使用，不能提供学生身份隔离。Compose 的 Web 与 PostgreSQL 端口绑定 `127.0.0.1`。
- 独立设备试用须设 `AUTH_MODE=protected`、`AUTH_COOKIE_SECURE=1` 和至少 32 字符的 `TEACHER_BOOTSTRAP_SECRET`，并只经 HTTPS 反向代理访问。缺少配置时 API 启动失败。教师凭证创建教师会话；教师签发 24 小时一次性学生邀请。服务端保存 opaque token 哈希，Cookie 为 HttpOnly/SameSite=Strict/Secure，12 小时过期；退出会撤销当前服务端会话。浏览器写请求校验来源地址。
- 学生资源按服务端会话 learnerId 校验；联网模式下客户端 learnerId 只能与会话身份相同。教师会话负责班级、发布、上传和 Runtime 管理。
- 回滚应用版本时，先撤下公网/外部入口并将服务限制到 loopback，再启动不支持 protected 会话的旧应用；不得把 `AUTH_MODE=demo` 的旧应用重新暴露到网络。认证会话、邀请和辅导幂等记录作为审计数据保留；`0014`/`0015` 的 downgrade 不删除这些表，revision 指针可回退后再迁回新版本。schema downgrade 不构成身份安全措施。
- PostgreSQL 生产库必须显式执行 Alembic 迁移；Store 运行时不会自动创建或修改表。发布前在 `apps/api` 依次执行
  `uv run python -m persistence.migration_cli preflight`、`upgrade` 和 `verify`，顺序固定为
  `backup → preflight → upgrade → verify → deploy/restart`。每个 worktree/session 使用独立 `POSTGRES_DB`，
  不得共享可写开发库。后端数据库测试统一通过专用 admin 库创建一次性 PostgreSQL 测试库；测试建库不应被当作生产升级步骤。

## 可选私有 Supabase 文件存储

默认 `DOTTY_FILE_STORAGE_BACKEND=local` 保留现有目录行为。启用 Supabase 时，先在目标项目手动创建一个**私有** Storage 桶（默认名为 `dotty-private`），再通过服务器 Secret 同时注入 API 和 Worker 的配置。首次远端读写时会按需检查桶仍为私有；服务端密钥不会发送到浏览器或业务 API 响应，也不会自动创建公开桶或购买升级套餐。

Dotty 把文件拆成不超过 4 MiB 的不可变对象。每个对象都低于 Supabase Free 项目的 50 MB 单对象限制；完整 PDF 不受该对象限制缩小，实际范围仍由 Dotty 的上传协议控制。[Supabase 文件限制](https://supabase.com/docs/guides/storage/uploads/file-limits)；写入通过 [Storage 对象 API](https://supabase.github.io/storage/) 完成。数据库只在所有分块上传并读回 SHA-256 校验后登记文件清单；恢复仍走 Dotty 原有的上传、课件和错题身份检查。

已有本机数据需要显式、可重复地补存。先只读盘点，再执行迁移；命令不删除本地原件，失败的记录会单独计数：

```bash
cd /opt/dotty-tutor/apps/api
uv run python -m infrastructure.files.storage_migration inspect
uv run python -m infrastructure.files.storage_migration migrate
```

`migrate` 需要有效的 PostgreSQL 配置、Supabase 私有桶和服务端密钥。运行期间仍使用本机缓存，API/Worker 重启后可以在新的 `DOTTY_DATA_DIR` 中按需恢复原 PDF、OCR/题图和错题照片；只有远端校验成功的文件才进入清单。远端未配置时不会声称已有本机文件已云端持久化。

## 启动前检查

```bash
sudo -u dotty bash -lc '
  cd /opt/dotty-tutor/apps/api
  set -a
  . /etc/dotty-tutor/api.env
  set +a
  uv run python -m uvicorn app:app --host 127.0.0.1 --port 8010
'
```

另开终端：

```bash
curl -fsS http://127.0.0.1:8010/api/health
curl -fsS http://127.0.0.1:8010/api/models
curl -fsS http://127.0.0.1:8010/api/ocr
curl -fsS http://127.0.0.1:8010/api/tts/status
```

## systemd

创建 `/etc/systemd/system/dotty-tutor-api.service`：

```ini
[Unit]
Description=Dotty Tutor FastAPI
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=dotty
Group=dotty
WorkingDirectory=/opt/dotty-tutor/apps/api
EnvironmentFile=/etc/dotty-tutor/api.env
ExecStart=/opt/dotty-tutor/apps/api/.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8010 --workers 1
Restart=on-failure
RestartSec=5
PrivateTmp=true
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dotty-tutor-api
sudo systemctl status dotty-tutor-api
sudo journalctl -u dotty-tutor-api -f
```

创建 `/etc/systemd/system/dotty-tutor-worker.service`，与 API 使用同一个环境文件和工作目录：

```ini
[Unit]
Description=Dotty Tutor background worker
After=network-online.target postgresql.service
Wants=network-online.target

[Service]
Type=simple
User=dotty
Group=dotty
WorkingDirectory=/opt/dotty-tutor/apps/api
EnvironmentFile=/etc/dotty-tutor/api.env
ExecStart=/opt/dotty-tutor/apps/api/.venv/bin/python -m worker --registry app:job_registry
Restart=on-failure
RestartSec=5
PrivateTmp=true
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dotty-tutor-worker
sudo systemctl status dotty-tutor-worker
sudo journalctl -u dotty-tutor-worker -f
```

API 的 `complete` 和批次处理接口只负责创建任务并返回 `202 + jobId`；不要再为这些接口配置数分钟的
请求超时。Worker 执行期间会续租，应用服务在合并、OCR 和题目循环的安全点检查取消请求。

生产环境不要添加 `--reload`。PDF/OCR/模型批处理已经由独立 Worker 执行，反向代理只需覆盖短请求和
任务状态轮询；Worker 的超时、租约和重试由 Job Store 控制。

## 前端构建

```bash
sudo -u dotty bash -lc '
  cd /opt/dotty-tutor/apps/web
  pnpm install --frozen-lockfile
  pnpm build
'

sudo mkdir -p /var/www/dotty-tutor
sudo rsync -a --delete /opt/dotty-tutor/apps/web/dist/ /var/www/dotty-tutor/
sudo chown -R www-data:www-data /var/www/dotty-tutor
```

## Nginx

创建 `/etc/nginx/sites-available/dotty-tutor`：

```nginx
server {
    listen 80;
    server_name tutor.example.com;

    root /var/www/dotty-tutor;
    index index.html;
    client_max_body_size 550m;

    location /api/ {
        proxy_pass http://127.0.0.1:8010;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 900s;
        proxy_send_timeout 900s;
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/dotty-tutor /etc/nginx/sites-enabled/dotty-tutor
sudo nginx -t
sudo systemctl reload nginx
```

使用 Certbot 或云负载均衡配置 HTTPS。防火墙只应开放 80/443；8010、11434、8020 和数据库
端口不能直接暴露到公网。

## Docker

Docker 部署包含：

| 文件 | 作用 |
| --- | --- |
| `compose.yaml` | 编排 PostgreSQL、一次性数据库迁移与数据卷初始化、FastAPI、后台 Worker 和前端 Nginx |
| `apps/api/Dockerfile` | 构建 API/Worker 共用的非 root 后端镜像 |
| `apps/web/Dockerfile` | 使用 Node 构建前端，再复制到 Nginx 镜像 |
| `docker/nginx.conf` | 托管 SPA 并把 `/api/` 代理到 API 容器 |
| `.env.docker.example` | Docker 环境变量模板 |
| `.dockerignore` | 排除虚拟环境、模型、数据和构建产物 |

### 一键启动

需要 Docker Engine 24+ 和 Docker Compose v2：

```bash
git clone https://github.com/ningkaikok/dotty-tutor.git
cd dotty-tutor
cp .env.docker.example .env
```

编辑 `.env`，至少替换 `POSTGRES_PASSWORD`。由于 Compose 会把密码放入数据库 URL，建议
使用较长的字母、数字、下划线和短横线组合；不要使用需要 URL 编码的字符。

PostgreSQL 默认只绑定宿主机 `127.0.0.1:15432`，便于本机数据库工具访问且不会暴露到局域网。
连接用户、密码和数据库名分别来自 `POSTGRES_USER`、`POSTGRES_PASSWORD` 和 `POSTGRES_DB`。

```bash
docker compose config
docker compose up --build --detach
docker compose ps
```

如果希望开箱即看到预置的合成演示数据（三人示范班级、已发布互动试卷、错题归因、到期复习与教师复核推翻证据，不依赖任何外部模型或真实学生数据），使用 `demo` profile 启动：

```bash
docker compose --profile demo up --build --detach
# 可选：只读验证预置演示数据
docker compose --profile demo run --rm demo-seed python /app/scripts/seed_demo_bundle.py --verify
```

`demo-seed` 仅在显式启用 `--profile demo` 时运行，幂等写入固定 ID 数据且不会删除其他记录。

打开 <http://localhost:8080>，通过 Nginx 同源访问前端和 `/api`。产品首页、学生空间、内容生产和错题陪练
分别位于 `/`、`/learn`、`/studio`、`/mistakes`。仓库的 Nginx
配置已使用 `index.html` 作为 SPA 回退，
反向代理或 CDN 也必须保留该规则，否则直接刷新子路径会返回 404。默认服务拓扑：

```text
localhost:8080
  → web（Nginx + React）
       → api:8010（FastAPI）
            → db:5432（PostgreSQL）
        worker（同镜像，消费 background_jobs）

db（健康）→ db-migrate（一次性 Alembic upgrade，成功后退出）→ api / worker
data-init（一次性运行，准备共享教材卷后退出）
```

API 和 PostgreSQL 不映射宿主端口，只在 Compose 内部网络中可见。Compose 会先等待数据库健康，
再由 `db-migrate` 将 schema 升级到 Alembic head；只有迁移与数据卷初始化都成功后才启动 API 和 Worker，
前端继续等待 API 健康。迁移失败会阻止业务服务启动，而不是让请求在缺表或缺列时返回 500。

### 日志与状态

```bash
docker compose ps
docker compose logs --follow api
docker compose logs --follow worker
docker compose logs --follow db
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/api/health
```

### 停止与更新

```bash
# 停止服务，保留 PostgreSQL 和教材资源卷
docker compose down

# 拉取代码并重建
git pull --ff-only
docker compose up --build --detach
```

不要在没有备份时执行 `docker compose down --volumes`，它会删除数据库和教材资源卷。

### 数据卷

- `postgres_data`：PostgreSQL 数据目录。
- `dotty_data`：上传 PDF、Markdown、题图和其他教材资源。

API 与后台 Worker 会同时挂载 `dotty_data`。Compose 已为该卷关闭镜像内容复制，并由一次性 `data-init`
容器串行创建 `/data/uploads`、设置非 root 运行权限；初始化成功后 API 与 Worker 才会启动。不要删除
`data-init` 或 `nocopy` 配置，否则全新环境可能出现 `file exists` 或 `permission denied`，而已有数据卷
通常无法复现这些首次启动问题。

查看实际卷名：

```bash
docker volume ls --filter name=dotty-tutor
```

生产环境建议把数据库替换为托管 PostgreSQL，并把教材资源层替换为对象存储；Compose 命名卷
主要用于单机内测。

### 连接宿主模型服务

基础 Compose 默认使用 Mock 生成和审校，确保没有 GPU 和模型权重也能启动。要连接运行在
Docker 宿主机上的 Ollama 或 Qwen3-TTS，在 `.env` 中修改：

```dotenv
MODEL_PROVIDER=ollama
MODEL_NAME=qwen2.5:3b
REVIEW_PROVIDER=ollama
REVIEW_MODEL=qwen2.5:7b
OLLAMA_BASE_URL=http://host.docker.internal:11434

TTS_PROVIDER=qwen
QWEN_TTS_URL=http://host.docker.internal:8020
```

Compose 已把 `host.docker.internal` 映射到宿主机。Ollama 和 Qwen3-TTS 必须监听 Docker
可访问的地址，并通过主机防火墙限制访问。基础 API 镜像不包含 MinerU、Qwen 权重或 Codex
CLI；这些重型运行时应部署为独立服务或通过专用镜像接入。

### 域名和 HTTPS

Docker 内的 Nginx 只提供 HTTP。公网部署时应在 Compose 前增加云负载均衡、Caddy、Traefik
或宿主 Nginx，用于 TLS 证书和域名转发，同时设置：

```dotenv
CORS_ORIGINS=https://tutor.example.com
TRUSTED_HOSTS=tutor.example.com
WEB_PORT=8080
```

只向公网开放外层代理的 443 端口，不直接暴露数据库、API 或模型服务。

## 发布验收

每次发布至少检查：

1. GitHub Actions 全部通过。
2. `/api/health` 返回正常且数据库可访问。
3. 上传一个小 PDF，验证暂停续传和首题生成。
4. 验证任务状态从 `queued` 到 `running`/`succeeded`，并验证取消与失败后的人工重试。
5. 验证题图、OCR 产物、选择/判断/画线交互和 Help。
6. 验证 TTS 以及浏览器回退。
7. 确认 `needs_review` 题目没有直接发布给真实学生。
8. 检查日志中没有密钥、数据库连接串和内部堆栈泄漏。

## 备份与恢复

PostgreSQL 和文件资源必须同时备份：

```bash
pg_dump "$DATABASE_URL" --format=custom \
  --file=/srv/backup/dotty_tutor-$(date +%F).dump

tar -czf /srv/backup/dotty-data-$(date +%F).tar.gz \
  /srv/dotty-tutor/data
```

上线前应执行一次恢复演练，确认数据库记录引用的 PDF 和题图同时恢复。

## 更新

```bash
sudo -u dotty git -C /opt/dotty-tutor pull --ff-only
sudo -H -u dotty bash -lc 'cd /opt/dotty-tutor/apps/api && uv sync --frozen --no-dev'
sudo -u dotty bash -lc 'cd /opt/dotty-tutor/apps/web && pnpm install --frozen-lockfile && pnpm build'
sudo rsync -a --delete /opt/dotty-tutor/apps/web/dist/ /var/www/dotty-tutor/
sudo systemctl restart dotty-tutor-api dotty-tutor-worker
sudo systemctl reload nginx
```

Store 运行时不执行 DDL；新库和旧库都必须通过 Alembic 升级。上述同步/重启示例只适用于 schema 已就绪的版本；
涉及迁移时先完成备份，再在加载 `api.env` 的环境中执行 `preflight → upgrade → verify`，成功后才重启 API/Worker。
受保护会话的角色约束与索引由 `0014_protected_sessions` 校准，辅导幂等回放由 `0015_tutor_turn_idempotency` 管理。
旧版数据库须先完成正式迁移，再启动 API 与 Worker。

Compose 中 Web 通过 Docker DNS 动态解析 API 服务地址；单独重建 API 后无需重建 Web。
更新验收需请求 Web 的 `/api/health`，仅检查静态 `/healthz` 不能证明后端代理可用。

## GitHub CI

`.github/workflows/ci.yml` 在推送和 Pull Request 时执行：

- 后端固定 Python 3.12 的 Ruff、Pyright、unittest 与 PostgreSQL 集成，以及离线重放；
- 前端 pnpm 锁定安装、lint、Vitest、API 类型漂移、TypeScript 与构建；
- Playwright E2E、Docker Compose 构建/健康检查与独立 CodeQL 工作流。

精确版本和执行命令以 `.github/workflows/ci.yml` 与 `AGENTS.md` 为准。

生产自动部署应使用 GitHub Environments 和 Secrets，并要求 CI 通过后才能发布。当前工作流
只验证构建，不会自动连接或修改生产服务器。
