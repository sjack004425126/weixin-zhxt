---
name: gitea-local-deploy
description: Self-hosted Gitea+Gitea Actions auto-deploy on a single intranet server (no GitHub, no cloud, zero cost). Covers Gitea+act_runner Docker setup, direct-git deploy.yml (no actions/checkout), backend Dockerfile/compose with domestic mirrors, host-network build and public DNS runtime, backend/frontend deploy scripts, OpenResty site config, push-and-verify workflow. Use when the user wants code+runner on the same LAN server, push-to-main auto rebuild, or to scaffold a second project reusing this pattern.
---

# 内网单机 Gitea 自动部署（push 即上线）

模型：`push 到本机 Gitea main` → 本机 Runner 直连拉代码 → 后端重建容器 → 前端容器化构建 dist。

```text
本地 push ──▶ Gitea(172.16.100.102:3090/htadmin/<proj>.git, main)
  └─ Runner(hostexecutor, label <proj>-prod)
       ├─ bash scripts/deploy-backend.sh    # rsync → docker compose up -d --build
       └─ bash scripts/deploy-frontend.sh   # node:22 容器构建 → 覆盖 OpenResty root
```

全程不经过 github.com（连 checkout 动作都不用它，见 Step 3 陷阱）。

## Step 0 — 前置信息（先问清再动手）

| 项 | 说明 | 本项目实例 |
|---|---|---|
| 项目名/线上目录 | 决定 compose `name`、镜像名、容器名 | `head-teacher` → `/www/wwwroot/head-teacher/{backend,frontend}` |
| 后端端口 | 须与反代一致，查 `docker ps` 防冲突 | `4096`（3088/3000 已被占） |
| 域名 | 泛域名证书 `*.qdndd.com.cn` 子域 | `my.qdndd.com.cn` |
| 外部服务 | DB/Redis/MinIO 现成 IP 直连，不进 compose | SQL Server `172.16.100.101` / Redis+MinIO `172.16.100.102` |
| Gitea 地址 | 本机 Web+SSH 端口 | `http://172.16.100.102:3090/` + SSH `2222` |
| Runner 标签 | 每项目独立，workflow 与 runner 必须**精确相等** | `head-teacher-prod` |

## Step 1 — Gitea + Runner 搭建（服务器 `~/gitea/docker-compose.yml`）

```yaml
name: gitea-infra
services:
  gitea:
    image: gitea/gitea:1.22.3
    container_name: gitea
    restart: unless-stopped
    ports:
      - "3090:3000"   # 3000 被 new-api 占用，改 3090
      - "2222:22"
    volumes:
      - ./gitea-data:/data
      - /etc/localtime:/etc/localtime:ro
    environment:
      TZ: Asia/Shanghai
      GITEA__server__ROOT_URL: http://172.16.100.102:3090/
      GITEA__server__SSH_DOMAIN: 172.16.100.102
      GITEA__server__SSH_PORT: 2222
      GITEA__actions__ENABLED: "true"
  runner:
    build: { context: ., dockerfile: runner.Dockerfile, network: host }
    image: head-teacher-runner:0.2.11   # 固化后的镜像，改 Dockerfile 后重建
    container_name: gitea-runner
    restart: unless-stopped
    network_mode: host                 # 桥接容器连不上内网 DNS，必须 host
    environment:
      TZ: Asia/Shanghai
      CONFIG_FILE: /config.yaml
      GITEA_INSTANCE_URL: http://172.16.100.102:3090/
      GITEA_RUNNER_REGISTRATION_TOKEN: "<注册页复制的一次性token>"
      GITEA_RUNNER_NAME: gitea-runner-102
      GITEA_RUNNER_LABELS: "head-teacher-prod:host"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock   # 直接操纵宿主机 docker
      - /www/wwwroot/head-teacher:/www/wwwroot/head-teacher
      - ./runner-data:/data
      - ./runner-config.yaml:/config.yaml
    depends_on: [gitea]
```

`runner.Dockerfile`（Alpine，必须换国内源；`network: host` 构建否则 apk 超时）：

```dockerfile
FROM gitea/act_runner:0.2.11
USER root
RUN echo https://mirrors.tuna.tsinghua.edu.cn/alpine/v3.20/main > /etc/apk/repositories \
 && echo https://mirrors.tuna.tsinghua.edu.cn/alpine/v3.20/community >> /etc/apk/repositories \
 && apk update && apk add --no-cache docker-cli docker-cli-compose nodejs-current npm gcompat libstdc++ rsync curl git bash \
 && npm config set registry https://registry.npmmirror.com && node -v && npm -v && docker compose version
```

`runner-config.yaml` 要点：`capacity: 2`、`host.workdir_parent: /tmp/act`、
`container.valid_volumes` 放行线上目录。

初始化管理员（未安装时 `gitea admin user create` 会报 not installed，
改调安装接口，sqlite3 建库）：

```bash
curl -s -X POST http://127.0.0.1:3090/ \
  -d "db_type=sqlite3&admin_name=htadmin&admin_passwd=<强密码>&admin_email=a@b.c&..." 
# 进 Web → Actions 页取 Runner 注册 token → 填入 compose → up -d
```

改 `runner.Dockerfile` 后必须重建并**固化**（否则容器内 `apk add` 的东西重启即丢）：

```bash
docker compose up -d --build
docker exec gitea-runner docker compose version   # 验证插件
docker commit gitea-runner head-teacher-runner:0.2.11
```

## Step 2 — 后端 Dockerfile + compose（国内源是硬性要求）

沿用 `docker-deploy-cn` 八原则，补充本项目三条：

1. **构建期 `network: host`**（`backend/docker-compose.yml:20`）：桥接容器经内嵌 DNS
   转发到内网 DNS `172.16.100.102` 不通，apt 卡 `Ign` 重试；host 直接用宿主机网络栈。
2. **运行时 `dns: [223.5.5.5, 119.29.29.29]`**（同文件 `:60` 注释）：内网依赖全 IP 直连，
   改公网 DNS 不影响；否则微信/短信域名 `Failed to resolve`。
3. **`DB_ODBC_DRIVER` 用字面量**（同文件 `:50`）：`${...}` 缺失会插值成空串，
   且 `environment` 优先级高于 `env_file`，会把 `.env` 正确值覆盖成空
   → `Could not parse SQLAlchemy URL from string ''`。

Dockerfile 要点：`ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/`、
`ARG APT_MIRROR=mirrors.aliyun.com`（deb822 改 `debian.sources`，不是 `sources.list`）、
builder 装编译链、runtime 装 `unixodbc/msodbcsql18/中文字体`、
`COPY --from=builder` 后用 `pyodbc.drivers()` + bcrypt 真实往返做构建期自检、
结尾 `USER app` + 单 worker（`--workers 1`，文件型任务队列多 worker 会重跑）。

## Step 3 — workflow：直连本机 Gitea，禁用 actions/checkout

**陷阱**：`uses: actions/checkout@v4` 每次去 github.com 下载动作代码，
国内常 `TLS handshake timeout`（run 3 即如此挂）。代码本来就在本机 Gitea，
直接 git 直连，全程只走 `172.16.100.102:3090`：

```yaml
name: deploy-prod
on:
  push: { branches: [main] }
  workflow_dispatch: {}
jobs:
  deploy:
    runs-on: [head-teacher-prod]   # 精确匹配，勿加 self-hosted，否则排队
    steps:
      - name: 拉取代码（直连本机 Gitea）
        run: |
          set -e
          rm -rf "$GITHUB_WORKSPACE" && mkdir -p "$GITHUB_WORKSPACE"
          cd "$GITHUB_WORKSPACE" && git init -q
          git remote add origin "http://x-access-token:${{ secrets.GITHUB_TOKEN }}@172.16.100.102:3090/htadmin/head-teacher.git"
          git fetch --no-tags --prune --depth=1 origin "$GITHUB_SHA"
          git checkout --force "$GITHUB_SHA"
      - name: 后端部署
        run: bash scripts/deploy-backend.sh
      - name: 前端构建发布
        run: bash scripts/deploy-frontend.sh
```

## Step 4 — scripts（构建逻辑只放这里，yml 只调度）

`scripts/deploy-backend.sh`：rsync 同步（`--delete` + 排除
`.env*/__pycache__/logs/*.log/task_store/exports/export_temp/`），
`chmod -R a+rwX` 运行时目录（bind 盖掉镜像内 chown，容器 uid 999 vs 宿主 ubuntu），
兼容 `docker compose` / `docker-compose`（缺一即 exit 125），
`up -d --build` 日志落 `$DST/logs/deploy-*.log`，随后轮询 `/health` 30×5s。

`scripts/deploy-frontend.sh`：**不用 Runner 自带 node**。
Alpine 官方源最高只有 node 20.15，而 vite8 要求 `^20.19 || >=22.12`
（缺 binding 报 `Cannot find module @rolldown/binding-linux-x64-musl`）。
改用宿主机 `node:22-bookworm-slim` 容器构建（daemon.json 已配国内加速，pull 很快）：

```bash
docker run --rm --dns 223.5.5.5 --dns 119.29.29.29 \
  -v "$STAGE:/build" -w /build -e NPM_CONFIG_REGISTRY=https://registry.npmmirror.com \
  node:22-bookworm-slim bash -lc 'node -v && npm -v && npm ci --no-audit --no-fund && npm run build'
```

（容器同样要显式 `--dns`，原因同 Step 2.2，否则 npm 卡死。）
构建完 `grep -rq <开发IP> dist/` 防 `.env.production` 写错，再 `cp dist/{assets,index.html} $DST/`。
`frontend/.env.production` 中 `VITE_API_BASE_URL` 留空，走同域相对路径经 nginx `/api/` 反代，无跨域。

`.gitattributes` 强制 LF（Windows CRLF 到 Linux 会 `bad interpreter`）：
`*.sh text eol=lf`、`.github/workflows/*.yml text eol=lf`、`Dockerfile text eol=lf`。

## Step 5 — OpenResty 站点（抄同机模板改三处）

以 `gz.qdndd.com.cn.conf` 为底（`weixin` 带内网白名单不适合对外）改：
`server_name`、`/api/ proxy_pass http://127.0.0.1:<port>`、`root /www/wwwroot/<proj>/frontend`。
证书沿用泛域名 `ssl/qdndd.com.cn/{cert.crt,cert.key}`。**陷阱**：
`snippets/proxy_buffer.conf` 已含三组 `proxy_*_timeout`，location 内勿重复写，
否则 `openresty -t` 报 duplicate directive（本次即踩中）。

```bash
cp /usr/local/openresty/nginx/conf/sites/gz.qdndd.com.cn.conf \
   /usr/local/openresty/nginx/conf/sites/<域名>.conf   # 改三处
openresty -t && openresty -s reload
curl -sk -o /dev/null -w "root:%{http_code}\n" https://<域名>/
curl -sk -o /dev/null -w "api:%{http_code}\n" https://<域名>/api/v1/deploy_probe/ping
```

根 `403 directory index forbidden` = `frontend/` 空（dist 未发布），非 WAF 拦截；
`api 404` 先确认探针路径是否存在，再看容器日志。

## Step 6 — 推送与验证（完整闭环）

```bash
git remote add gitea http://htadmin:<密码>@172.16.100.102:3090/htadmin/head-teacher.git
git add -A && git commit -m "<信息>"
git push gitea main
# 空跑验证：git commit --allow-empty -m "chore: 重跑验证" && git push gitea main
# 手动重跑：Gitea 页 Actions → run → Run workflow（workflow_dispatch）
```

查状态（status：1 成功 / 2 失败 / 3 运行中；step 同理）：

```bash
docker exec gitea sqlite3 /data/gitea/gitea.db \
  "select id,status from action_run order by id desc limit 3;"
docker exec gitea sqlite3 /data/gitea/gitea.db \
  "select task_id,name,status from action_task_step order by task_id desc,id limit 6;"
docker exec gitea tail -c 9000 /data/gitea/actions_log/htadmin/head-teacher/<run>/<job>.log
ls -lt /www/wwwroot/<proj>/frontend/ | head     # index.html+assets 即前端已发布
ls -t /www/wwwroot/<proj>/backend/logs/deploy-*.log | head -1 | xargs tail -n 60
curl -s http://127.0.0.1:<port>/health; docker ps --format "{{.Names}} {{.Status}}" | grep <proj>
```

成功标志：`Job succeeded` + `✓ built` + `前端部署完成`，
`https://<域名>/` 200、`api ping` 200、`health` 200、容器 `(healthy)`。
前端改完浏览器 `Ctrl+F5` 硬刷（`try_files` 缓存）。

## 排错速查（本次实踩）

| 现象 | 原因 | 解法 |
|---|---|---|
| Runner `docker: 'compose' is not a docker command` / exit 125 | 官方 `act_runner` 镜像无 compose 插件 | `apk add docker-cli-compose` 并 `docker commit` 固化 + 更新 Dockerfile |
| 前端 `Cannot find module @rolldown/binding-linux-x64-musl` | Runner node 20.15/21.7.3 不满足 vite8 `^20.19\|\|>=22.12` | 改用 `node:22-bookworm-slim` 容器构建（本方案 Step 4） |
| `Get .../actions/checkout ... TLS handshake timeout` | checkout 去 github.com 拉代码 | 换 Step 3 直连本机 Gitea（不再 `uses`） |
| 构建卡 `Get:xx` 不动 / `ReadTimeoutError` | 走了官方源 | pip/apt/npm 全换阿里/清华（见 Step 2），构建日志看 `/www/wwwroot/<proj>/backend/logs/deploy-*.log` |
| 桥接容器 `Failed to resolve` | 内网 DNS 只对宿主机网段开放 | 构建 `network: host`，运行 `dns: 公网`（Step 2.1/2.2） |
| `Permission denied: /app/logs/app.log` | bind 盖掉镜像 chown | 镜像 `chmod a+rwX` + 脚本再 chmod（双保险） |
| `Could not parse SQLAlchemy URL ''` | compose `${}` 插值空串覆盖 env_file | 用字面量（Step 2.3） |
| 任务一直排队不跑 | `runs-on` 与 Runner label 不精确相等 | 去掉 `self-hosted`，只留 `<proj>-prod` |
| 审批拦截 push / 空提交推不上去 | 远程分支保护 | 本地 `git commit --allow-empty` 后手工 `git push gitea main` |
| 根 403 | `frontend/` 空 | 等前端步骤完成或手工补 dist（Step 4） |
