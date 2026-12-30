# 新服务器部署手册（Debian 12 · 公司内网 · RetailInsight-Agent V1.0.4）

> 当前发版版本：**1.0.4**（`APP_VERSION="1.0.4"`；离线包 `retailinsight-deploy-1.0.4.tar.gz`，镜像 `retailinsight-app:1.0.4`、`retailinsight-nginx:1.0.4` + `postgres:16.8-alpine`）。
>
> 适用场景：公司分配一台全新 IP 的最小化 Debian 12（x86_64）虚拟机/物理机，离线部署 **RetailInsight-Agent（零售经营数据分析智能体）** 三容器应用（`postgres` + `app` + `nginx`）；同时涵盖跨机对接上游行者 `WebOperon V1.1.1+`、换目录带数据无损升级、SQLite 迁入 PostgreSQL 16、日常备份恢复与 3 分钟快速回退 SOP。
>
> 端口与单编排口径：本项目全环境统一使用**单个 `docker-compose.yml` + `.env`**（不拆分 `docker-compose.prod.yml`）。独立内网服务器运行 `./install.sh` 时自动将入口端口 `NGINX_HTTP_PORT` 写为 **80**（支持 `--port <端口>` 调整）；PostgreSQL 始终仅绑定 **`127.0.0.1:${POSTGRES_PORT:-15435}:5432`**（严禁暴露 `0.0.0.0`）；全局严禁分配禁用端口 **8081**（VMware NAT）。Debian 12 默认在 `root` 会话下直接执行 `./install.sh` / `./ctl.sh`，**无需加 `sudo`**。
>
> 本版能力要点（V1.0.4）：
> - **基础与口径**：统一单个 `docker-compose.yml` 三容器编排（本机开发默认 Nginx `8085` / PG `15435`，服务器 `./install.sh` 默认入口 `80`）；前端 **「模型配置」** 弹窗加密维护运行时大模型通道与单价；规则工作台 **EC 邀约默认核心 6 类**（金卡/黑金卡常规与 30 天降级 + 即将升级准黑金卡 + 有效休眠生日维护，可自由勾选全部 13 类）；**本月生日顾客默认口径 `4302` 有效休眠**（可切 `4104` 全量）；上游对接 **WebOperon V1.1.1+ 只读 `X-API-Key`** 并支持 **定时自动轮询联动**（SHA-256 幂等去重、新批次自动入库物化激活）。
> - **性能与并发稳定性（V1.0.1）**：入库即复用解析结果完成一次物化（消除二次解析）；按版本进程内锁 + PostgreSQL 咨询锁防并发重算；`app` 容器默认 `mem_limit: 4g`；uvicorn 支持 `UVICORN_WORKERS`（默认 `2`，定时自动同步通过 PG 咨询锁防多 Worker 重复轮询）。
> - **大模型与交互精修（V1.0.1）**：简报 / 智能视角 `max_tokens` 放宽至 `8192` / `2048` 适配带思考链内网模型；彻底清洗简报正文 `[Fxxx]` / `[ANMxxx]` 内部编号；表单编辑弹窗禁点遮罩误关；报表清单支持显式月份下拉切换；网关 `502/504` 中文友好提示；多月趋势页隐藏冗余单月选择器。
> - **残缺批次防护与草稿清理（V1.0.2）**：跨机拉取行者最新批次默认携带 `complete_only=true`，自动跳过上游残缺或补采中的半成品批次；双重激活护栏——遇到上游半成品/缺表批次或数据库已存在健康完整激活版本时，严禁残缺快照自动覆盖看板，统一按非激活草稿留存并在数据管理页弹出黄色提醒；同批次上游补齐并激活后自动清理旧残缺草稿（含磁盘与事实表）；定时同步调度新增 `partial_blocked` 明确状态提示；手动激活缺表快照增加二次确认。
> - **资产洞察、快照治理与红队加固（V1.0.3 / R10.3～R10.6）**：新增会员资产**年度累计（YTD）储值充值与提货消费金额**与常驻模块 **「券发放与核销效率（4409）」**（兼容老 24 表历史快照，自动识别 25 表新批次）；数据管理页新增按月留锚点 + 当月滚动窗口自动/手动预览清理（`SNAPSHOT_AUTO_CLEANUP_ENABLED=1`、当月留 `5` 份、历史月留 `1` 份、残缺 TTL `3` 天）、激活置顶 / 按年筛选 / 多维排序与「批量同步历史月」；完成红队安全与 3 Worker 并发加固，并新增多月趋势导出 Excel、全角色自助改密与月度序时时间进度口径。
> - **全站性能深度提速与异步批量同步（V1.0.4 / R10.7 新增）**：
>   - **批量聚合与有界 LRU 缓存**：重构多月趋势与会员资产年度累计（YTD）为批量 SQL 聚合、消除版本列表 N+1 查询、新增带 `materialized_at` 签名校验的有界 LRU 查询缓存并实现前端首屏并行加载。
>   - **多月趋势 Excel 风格竖排筛选弹层**：升级为 **「快捷胶囊 + Excel 风格竖排筛选弹层」**，支持搜索过滤、按年分组三态勾选、全选/全不选/反选、草稿确认与纯前端即时重算。
>   - **历史月批量同步后台异步化**：新增跨 3 Worker 共享进度的异步批量同步接口（复用 `RuleProfileORM` + PG 咨询锁防重入，零改表/零 Redis），前端支持 **「后台运行 / 收起」** 自由切页看数与顶栏实时进度胶囊。
>   - **口径说明补齐**：口径说明弹窗补齐同比/环比/同期为 0 与自然周总环比/日均环比口径说明。
>
> 核心思路：**公司内网外网受限，系统软件源与 Docker 安装走国内镜像；应用镜像通过离线部署包带走，不在服务器上联网拉取或构建。**

---

## 〇、部署前环境摸底

### 0.1 系统与资源

| 项目 | 最低建议 | 检查命令 |
| --- | --- | --- |
| 操作系统 | Debian 12（bookworm，amd64） | `cat /etc/os-release \| head -2` |
| CPU / 内存 | 2C4G 起步；多月快照与高频导出建议 4C8G | `nproc; free -h` |
| 磁盘空间 | 至少 20GB 可用空间（离线包 + 载入镜像 + PG16 数据 + 不可变 24 表历史快照） | `df -h /` |
| 容器运行时 | Docker Engine ≥ 24 + `docker compose` 插件 | `docker --version; docker compose version` |
| 基础工具 | `openssl`、`curl`、`tar`、`sha256sum` | `command -v openssl curl tar sha256sum` |
| 时区与时钟 | `Asia/Shanghai` 且 NTP 已同步 | `timedatectl` |

```bash
cat /etc/os-release | head -2
df -h /
free -h
nproc
timedatectl
```

### 0.2 网络三查（IP / 网关 / 上游连通）

```bash
ip -4 addr show | grep inet
ip route | head -3
cat /etc/resolv.conf

# 检查与上游行者 WebOperon（例如 10.0.2.103）和企业内网大模型网关（例如 10.0.2.81:3000）的连通性：
curl -fsS -m 5 http://10.0.2.103/health
curl -I -m 5 http://10.0.2.81:3000/v1/models
```

### 0.3 端口现状确认（服务器默认 80）

```bash
ss -tlnp | grep -E ':(80|8085|15435)\b'
docker ps -a --format 'table {{.Names}}\t{{.Ports}}\t{{.Status}}' 2>/dev/null
```

服务器按“一台机器一个智能体、一个独立 IP”分配，RetailInsight-Agent 默认使用 **80**；`8085`（Nginx）与 `15435`（PG16）为本地开发默认端口。PostgreSQL 容器在单 `docker-compose.yml` 中强制绑定 `127.0.0.1:${POSTGRES_PORT:-15435}:5432`，不向局域网/公网暴露数据库端口。

---

## 一、裸机初始化（每台新机器必做，约 10 分钟）

> **离线说明**：本章第 3~5 步需要机器临时连通阿里源或内网 APT 源安装 Docker。若目标机彻底断网，请由运维预装 Docker Engine ≥ 24 与 `docker-compose-plugin`，或直接从 ESXi 已有 Docker 的模板虚机克隆（见第五章）。

```bash
# 1. 【可选】修改 root 密码
passwd

# 2. 配置 DNS（最小化 Debian 默认未配 DNS）
echo "nameserver 223.5.5.5" > /etc/resolv.conf

# 3. 切换阿里云 apt 源（注释默认 cdrom 行）
sed -i 's/^deb cdrom/#deb cdrom/' /etc/apt/sources.list
echo "deb https://mirrors.aliyun.com/debian/ bookworm main contrib non-free non-free-firmware" >> /etc/apt/sources.list
echo "deb https://mirrors.aliyun.com/debian/ bookworm-updates main contrib non-free non-free-firmware" >> /etc/apt/sources.list
apt update

# 4. 时区改为上海 + 启用 NTP（快照时间、自动同步时段窗口与 JWT 有效期高度依赖时钟准确）
timedatectl set-timezone Asia/Shanghai
apt install -y systemd-timesyncd
sed -i 's/^#*NTP=.*/NTP=ntp.aliyun.com/' /etc/systemd/timesyncd.conf
systemctl enable --now systemd-timesyncd
systemctl restart systemd-timesyncd
timedatectl status

# 5. 通过阿里镜像安装 Docker Engine 与 docker compose 插件
apt install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://mirrors.aliyun.com/docker-ce/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://mirrors.aliyun.com/docker-ce/linux/debian bookworm stable" > /etc/apt/sources.list.d/docker.list
apt update && apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# 6. 验证安装
docker --version && docker compose version
```

---

## 二、RetailInsight-Agent 离线部署

### 2.1 离线部署包目录结构

在开发机执行 `deploy/scripts/build_offline_bundle.ps1` 生成 `dist/retailinsight-deploy-1.0.4.tar.gz` 后上传服务器并解压，顶层目录结构如下：

```text
retailinsight-deploy-1.0.4/
├── retailinsight-app.tar          # FastAPI 后端镜像（retailinsight-app:1.0.4）
├── retailinsight-infra.tar        # 基础设施镜像（retailinsight-nginx:1.0.4 + postgres:16.8-alpine）
├── docker-compose.yml             # 统一单编排（固定 name: retailinsight、固定镜像 tag、全绑定目录挂载）
├── install.sh                     # 一键安装：生成/核验 .env → 校验 SHA256SUMS → docker load → 启动 → 探活 → 初始化管理员
├── ctl.sh                         # 日常运维：status/health/logs/restart/recreate/up/down/backup
├── config/
│   └── models.yaml                # 只读挂载至 app:/app/config:ro（调模型或单价无需重打镜像）
├── deploy/
│   ├── nginx/nginx.conf           # SPA 静态托管、/api 与 /health 反代与上传体积限制
│   └── .env.docker.example        # 服务器环境变量模板（install.sh 首次运行时生成 .env）
└── SHA256SUMS                     # 全部 8 项离线包文件的 SHA-256 校验清单
```

> 离线包内镜像 tag 严格锁定为当前发版版本，严禁使用 `:latest` 或在 `.env` 中覆盖镜像 tag；离线部署统一通过 `./install.sh` 或 `./ctl.sh up`（内置 `--no-build`）启动。

### 2.2 绑定持久化目录规范（严禁混改权限）

全部持久化数据均位于部署目录下的 `./data/`，不使用 Docker 命名卷，升级/备份/回退一目了然：

| 宿主机目录 | 容器内挂载点 | 属主权限要求 | 说明 |
| --- | --- | --- | --- |
| `./data/pgdata` | `postgres:/var/lib/postgresql/data` | **保持 Postgres Alpine 默认 `uid 70:70`**（严禁 `chown 10001`） | PostgreSQL 16（`retail` Schema，12 张核心表） |
| `./data/app-data` | `app:/app/data` | `10001:10001` | `./data/app-data/snapshots` 不可变原始 24 表历史快照 |
| `./config` | `app:/app/config:ro` | 只读挂载 | `models.yaml` 大模型通道与单价配置 |

### 2.3 全新一键部署

```bash
# 本地上传部署包至目标服务器（scp 或 MobaXterm 拖拽）
scp dist/retailinsight-deploy-1.0.4.tar.gz root@<服务器IP>:/opt/retailinsight/

# 服务器解压并一键安装（Debian 12 root 下直接运行，无需 sudo）
mkdir -p /opt/retailinsight
cd /opt/retailinsight
tar -xzf retailinsight-deploy-1.0.4.tar.gz
cd retailinsight-deploy-1.0.4
chmod +x install.sh ctl.sh

./install.sh                  # 默认入口端口 80
./install.sh --port 8090      # 80 被占用时指定端口（严禁 8081）
./install.sh --reset-password # 按 .env 中 BOOTSTRAP_ADMIN_PASSWORD 重置管理员密码
./install.sh --prepare-only   # 仅生成并校验 .env，不加载镜像、不启动
```

`install.sh` 将按顺序自动完成 6 步：

1. **生成/沿用 `.env`**：首次运行复制 `deploy/.env.docker.example` 为 `.env`，自动写入 `NGINX_HTTP_PORT=80`（或 `--port`）、随机高熵 `POSTGRES_PASSWORD`、`VAULT_MASTER_KEY`、`JWT_SECRET_KEY`、`PII_HASH_SALT`、16 位强随机 `BOOTSTRAP_ADMIN_PASSWORD` 及按本机 IP 生成的 `CORS_ALLOWED_ORIGINS`，权限收紧为 `chmod 600 .env`；
2. **安全前置校验**：核验 4 项必填密钥、禁用端口 `8081` 防呆、`VAULT_MASTER_KEY` 32 字节长度、`POSTGRES_PASSWORD` 安全字符集与 `NGINX_CLIENT_MAX_BODY_MB >= MAX_ZIP_UNCOMPRESSED_MB`；
3. **初始化数据目录**：创建 `./data/pgdata` 与 `./data/app-data/snapshots`，**仅**对 `./data/app-data` 执行 `chown -R 10001:10001`；
4. **校验与启动**：执行 `sha256sum -c SHA256SUMS` 校验离线包完整性 → `docker load -i *.tar` → `docker compose up -d --no-build`；
5. **健康探活**：等待 `http://127.0.0.1:${NGINX_HTTP_PORT}/health` 返回 HTTP 200 并核对 `version` 与 `db_dialect=postgresql`；
6. **幂等初始化管理员**：在 `app` 容器内调用 `scripts/bootstrap_admin.py` 核对/创建初始 `admin` 账号，最后打印访问 URL 与初始口令。

### 2.4 生产环境 `.env` 核心说明（改 `.env` 后必须 `./ctl.sh recreate`）

> **`.env` 语法硬红线**：所有中文说明必须**独立成行写在变量上方**，**严禁在 `KEY=VALUE` 行尾追加 `# 注释`**。

| 关键变量 | 作用说明 | 注意事项 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | PostgreSQL 16 库口令 | 仅在 `./data/pgdata` 首次初始化生效；禁止含 `@ # / ? :` 与空白 |
| `VAULT_MASTER_KEY` | AES-256-GCM 静态加密主密钥（加密上游只读 Key 与运行时 LLM Key） | 必须恰好 32 字节（64 位 Hex 或 43/44 位 Base64）；**必须离线冷备份，首次启动后切勿随意更换** |
| `JWT_SECRET_KEY` | 用户登录 JWT 签名密钥 | 更换会使当前所有会话失效需重新登录 |
| `PII_HASH_SALT` | 顾客 PII 不可逆 HMAC-SHA256 哈希盐值 | 首次入库后保持固定，确保跨批次匿名去重一致 |
| `NGINX_HTTP_PORT` | Web 入口端口（服务器默认 `80`） | 修改后需同步更新 `CORS_ALLOWED_ORIGINS` 并 `./ctl.sh recreate nginx app` |
| `CORS_ALLOWED_ORIGINS` | 浏览器访问 Origin 白名单（如 `http://<服务器IP>`） | 必须与实际访问地址一致，否则接口被 CORS 拒绝 |
| `UVICORN_WORKERS` | 后端 uvicorn 工作进程数（默认 `2`） | 从旧版本无损升级沿用旧 `.env` 时会完整保留既有调优值（如 `3`）；定时自动同步与写入操作通过 PostgreSQL 咨询锁防多 Worker 并发冲突；`app` 容器默认 `mem_limit: 4g` |
| `SNAPSHOT_AUTO_CLEANUP_ENABLED` / `SNAPSHOT_KEEP_*` / `SNAPSHOT_INCOMPLETE_TTL_DAYS` | 快照按月留锚点与当月滚动窗口自动清理 | 生产编排默认开启（`1` / 当月留 `5` 份 / 历史月留 `1` 份 / 残缺草稿 TTL `3` 天），沿用旧 `.env` 自动生效；绝不删除激活版与手工上传包 |
| `MODEL_ENV` / `PRIVATE_API_KEY` | 大模型默认通道（内网生产为 `prod`）与企业内网网关密钥 | 留空不影响启动（自动降级确定性简报）；亦可登录后直接在网页 **「模型配置」** 弹窗加密维护 |
| `STRICT_INNER_MODEL_ONLY` / `INNER_LLM_HOST_WHITELIST` | 严格内网模型隔离（服务器生产默认 `true`）与自定义域名白名单 | 为 `true` 时硬拦截非内网模型端点；如需放行经审批的自定义公网模型域名，可将域名填入 `INNER_LLM_HOST_WHITELIST`（逗号分隔）或将 `STRICT_INNER_MODEL_ONLY` 设为 `false`，改后执行 `./ctl.sh recreate app` |

备份 `.env`（含所有密钥，严禁外传）：

```bash
chmod 600 .env
mkdir -p /opt/backup
cp .env /opt/backup/retailinsight-env-$(date +%F).bak
chmod 600 /opt/backup/retailinsight-env-$(date +%F).bak
```

### 2.5 跨机对接行者 WebOperon V1.1.1+（只读 `X-API-Key`）

1. 确认行者服务器（如 `10.0.2.103`）已按其手册配置 `BULK_COLLECT_READ_API_KEY` 与 `BULK_COLLECT_READ_API_TENANT_ID=tenant_a`；
2. 浏览器访问 `http://<本机IP>/`，用 `admin` 登录后进入 **「数据管理」 → 「上游连接配置」**：
   - 服务地址：`http://10.0.2.103`
   - 认证方式：**只读密钥（推荐）**，填入 `BULK_COLLECT_READ_API_KEY`
   - 区域编码：`QY1201`
   - 点击 **「测试连通」** → **「保存配置」**；
3. 点击 **「一键从上游拉取」** 验证 24 表拉取（默认携带 `complete_only=true` 自动跳过上游残缺或补采中的半成品批次）、四方销售零误差核对与看板出数；按需开启 **「定时自动同步调度」**（支持全天或工作时段窗口，可设轮询间隔如每 30 分钟）：调度按同批次 SHA-256 幂等去重，无新批次零下载跳过，遇半成品批次以 `partial_blocked` 状态拦阻自动激活并留存非激活草稿，待上游补齐 `24/24` 后自动物化激活并清理同批次旧残缺草稿；
4. 验证最新口径默认值：第 2 页「邀约维护」默认统计 **EC 核心 6 类**；第 3 页「本月生日顾客」默认取 **`4302` 有效休眠**（可在「规则工作台」切换 `4104` 全量或自由勾选 13 类邀约任务）。

### 2.6 上线验收五连

```bash
cd /opt/retailinsight/retailinsight-deploy-1.0.4

# ① 三容器均 Up / healthy，且镜像 tag 与发版版本一致
./ctl.sh status

# ② 健康探针：status=ok、database=ok、db_dialect=postgresql、version 与安装包一致
./ctl.sh health

# ③ 确认 PostgreSQL 仅监听 127.0.0.1（未暴露 0.0.0.0）
ss -tlnp | grep ':15435'

# ④ 检查启动日志无异常报错
docker compose logs --tail=100 app nginx

# ⑤ 浏览器验证全链路：
#    登录 -> 数据管理配置上游只读 Key 并拉取 24 表 -> 四页看板核对数值与换肤 ->
#    导出 Excel -> 规则配置试算（EC 默认核心 6 类 / 生日默认 4302 有效休眠）-> 顶栏「模型配置」弹窗加密维护 ->
#    经营简报与智能视角 -> 账号权限为运营负责人建受限账号复验隔离 -> 数据管理开启定时自动同步调度
```

---

## 三、日常运维、无损升级、数据迁移与 3 分钟快速回退 SOP

### 3.1 `./ctl.sh` 运维命令与全量备份

| 命令 | 说明 |
| --- | --- |
| `./ctl.sh status` | 查看三容器运行与健康状态 |
| `./ctl.sh health` | 打印容器状态并请求 `/health` 核验版本与数据库状态 |
| `./ctl.sh logs [app\|nginx\|postgres]` | 实时查看容器日志（默认 `app`） |
| `./ctl.sh restart [服务名]` | 重启容器（不重读 `.env` 变更；修改 `./config/models.yaml` 后执行 `./ctl.sh restart app` 即生效） |
| `./ctl.sh recreate [服务名]` | 修改 `.env` 后重建指定容器使其生效（默认 `app`） |
| `./ctl.sh up` | 离线拉起全部容器（`docker compose up -d --no-build`） |
| `./ctl.sh down` | 停止并移除容器（安全保留 `./data/` 目录） |
| `./ctl.sh backup` | 导出 PostgreSQL 全量 SQL 逻辑备份并输出恢复命令 |

冷备份全量数据目录与 `.env`：

```bash
mkdir -p /opt/backup
./ctl.sh backup
tar czf /opt/backup/retailinsight-full-$(date +%F).tgz data .env config
chmod 600 /opt/backup/retailinsight-full-$(date +%F).tgz
```

### 3.2 换目录带数据无损升级（保留旧目录用于随时回退）

以下以从 **`retailinsight-deploy-1.0.3`** 无损升级到 **`retailinsight-deploy-1.0.4`** 为例（沿用旧 `.env` 时会完整保留已调优的 `UVICORN_WORKERS` 等生产配置，无需手改 `.env`；`SNAPSHOT_AUTO_CLEANUP_*` 与跨 Worker 异步批量同步均为零改表/零 Redis 直接生效）：

```bash
OLD_DIR="/opt/retailinsight/retailinsight-deploy-1.0.3"
NEW_TAR="/opt/retailinsight/retailinsight-deploy-1.0.4.tar.gz"
NEW_DIR="/opt/retailinsight/retailinsight-deploy-1.0.4"

# 1. 在旧目录做一次 SQL 逻辑备份并优雅停机（严禁运行中直接拷贝 PG 物理文件）
cd "${OLD_DIR}"
./ctl.sh backup
./ctl.sh down

# 2. 解压新版部署包到平级新目录（切勿覆盖旧目录！）
cd /opt/retailinsight
tar -xzf "${NEW_TAR}"

# 3. 带权限完整复制 .env 与 ./data/（-a 保留 postgres uid 70 与 app uid 10001）
cp -a "${OLD_DIR}/.env" "${NEW_DIR}/.env"
mkdir -p "${NEW_DIR}/data"
cp -a "${OLD_DIR}/data/." "${NEW_DIR}/data/"
# 若旧目录曾调整过 config/models.yaml，按需核对合并至 ${NEW_DIR}/config/models.yaml

# 4. 在新目录执行安装并验收
cd "${NEW_DIR}"
chmod +x install.sh ctl.sh
./install.sh
./ctl.sh health
```

### 3.3 本地 SQLite 历史数据迁入服务器 PostgreSQL 16（可选）

若需将试运行阶段的 SQLite 库（`retailinsight.db`）及历史快照迁入新部署的 PG16 容器：

```bash
# 1. 将本地 snapshots 目录拷入 ./data/app-data/snapshots 并修复属主
chown -R 10001:10001 ./data/app-data

# 2. 将 retailinsight.db 临时复制到 ./data/app-data/migrate_src.db 后在 app 容器内执行迁移与 12 表验真
docker compose exec -T app python scripts/migrate_sqlite_to_pg.py \
  --sqlite-path /app/data/migrate_src.db \
  --pg-url "$DATABASE_URL"
# 确认输出 "12 表验真结果: PASS（完全一致）" 后删除临时文件 ./data/app-data/migrate_src.db
```

### 3.4 3 分钟快速回退 SOP

升级后若发现健康检查失败、版本不符或业务异常，立即执行回退：

```bash
NEW_DIR="/opt/retailinsight/retailinsight-deploy-<新版本>"
OLD_DIR="/opt/retailinsight/retailinsight-deploy-<旧版本>"

# 1. 停止新版容器（不删除任何数据）
cd "${NEW_DIR}"
./ctl.sh down

# 2. 切回升级前保留的旧目录直接拉起（旧镜像仍在宿主机 Docker 缓存，旧数据未被修改）
cd "${OLD_DIR}"
./ctl.sh up

# 3. 验证健康状态与回退版本
./ctl.sh health
./ctl.sh logs app
```

- 如需从 SQL 备份恢复数据库：先确保 `postgres` 容器处于健康状态，按 `./ctl.sh backup` 输出的恢复命令导入即可：
  ```bash
  docker compose exec -T postgres psql -U retailinsight retailinsight < backup_retailinsight_<时间戳>.sql
  ```

---

## 四、常见问题速查

| 症状 | 常见原因 | 排查与解决 |
| --- | --- | --- |
| 改了 `.env` 没生效 | 只运行了 `restart` 未重建容器 | 执行 `./ctl.sh recreate app`（改入口端口或上传体积时执行 `./ctl.sh recreate nginx`） |
| `.env` 某变量解析异常 / 密钥校验失败 | 在 `KEY=VALUE` 同行末尾误加了 `# 注释` 或引号 | 将中文注释独立写在变量上方，值不加引号、无行尾 `#`，然后 `./ctl.sh recreate app` |
| `postgres` 启动报权限拒绝 | 误对 `./data/pgdata` 执行了 `chown -R 10001:10001` | 切勿触碰 `./data/pgdata`（保持 uid `70:70`），仅对 `./data/app-data` 执行 `chown -R 10001:10001` |
| 浏览器登录空白或接口 CORS 报错 | `CORS_ALLOWED_ORIGINS` 与浏览器访问地址不匹配 | 将 `.env` 中 `CORS_ALLOWED_ORIGINS` 改为 `http://<服务器IP>`（非 80 加 `:端口`），执行 `./ctl.sh recreate app` |
| 上传 24 表 ZIP 返回 `413` | `NGINX_CLIENT_MAX_BODY_MB` 偏小 | 调大 `.env` 中 `NGINX_CLIENT_MAX_BODY_MB`（默认 `260`）后 `./ctl.sh recreate nginx` |
| 忘记管理员密码 | 需要重置初始管理员口令 | 修改 `.env` 中 `BOOTSTRAP_ADMIN_PASSWORD`（≥8 位）后执行 `./install.sh --reset-password --skip-checksum --skip-load` |
| 模型连通探测返回 `403` | `STRICT_INNER_MODEL_ONLY=true` 拦截了公网模型地址 | 生产环境保持使用企业内网网关（`http://10.0.2.81:3000/v1`）；如需放行合规自定义域名/公网模型，配置 `INNER_LLM_HOST_WHITELIST` 或将 `STRICT_INNER_MODEL_ONLY=false` 后 `./ctl.sh recreate app` |
| 跨机拉取 WebOperon 报错 `401` | 上游 `BULK_COLLECT_READ_API_KEY` 未配置或填写不一致 | 核对上游 `.env` 与本系统「上游连接配置」中的只读密钥，确认上游已 `./ctl.sh recreate app` |
| 端口 80 被占用 | 宿主机已有其他 Web 服务 | 执行 `./install.sh --port 8090`（严禁 8081） |

---

## 五、在 ESXi 上创建新虚拟机参考（公司 `10.0.2.0/24` 网段）

1. **路线 A · 克隆已有 Docker 模板机（推荐，5 分钟）**：ESXi 克隆模板虚机 → 命名如 `agent-retailinsight` → 修改 `/etc/network/interfaces` 中静态 IP（避免与 `10.0.2.103` 等既有机器冲突）→ `systemctl restart networking` → 直接跳至本手册**第二章**离线部署。
2. **路线 B · 全新安装 Debian 12**：引导选 BIOS（非 EFI）、CPU ≥2 核（推荐 4 核）、内存 ≥4GB（推荐 8GB）、硬盘 ≥30GB → 安装时勾选 SSH 服务 + 标准工具 → 配好静态 IP 与 DNS 后从本手册第〇章顺序执行。
