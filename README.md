# RetailInsight-Agent · 零售经营数据分析智能体

> 当前发版版本：**v1.0.0**（`backend/version.py` 单一事实源；离线部署包 `retailinsight-deploy-1.0.0.tar.gz`，镜像 `retailinsight-app:1.0.0` / `retailinsight-nginx:1.0.0`）
>
> 定位：面向区域零售经营场景的下游确定性数据分析与智能洞察系统，采用“**双智能体解耦 + 一机一智能体**”企业内网架构：
> - **上游采集智能体**：`WebOperon-Agent`（V1.1.1+，W35.8 封板 24 表批量直采与只读 `X-API-Key` 接口）；
> - **本项目（下游分析智能体）**：跨机自动/一键拉取（或手工 ZIP/单表上传兜底）24 份 BI / POS / EC 原始报表 → 确定性清洗、四方精确勾稽与 `Decimal` 核算 → 四页交互经营看板与多月趋势对比 → 业务自助规则配置与安全 AST 派生列 → 防幻觉 AI 经营简报与自然语言视图驱动。

---

## 一、核心功能总览

1. **数据管理与版本快照中心**：
   - 支持跨机对接 **行者采集（WebOperon V1.1.1+）**：优先采用 **只读 `X-API-Key`** 鉴权（规避生产登录图形验证码，仅访问 6 个只读接口），向后兼容账号密码 Bearer JWT；凭证经 **AES-256-GCM** 静态加密，全站零明文回显；
   - 支持 **后台定时自动轮询调度**（全天 / 工作时段窗口），依赖同批次 SHA-256 幂等去重实现无新批次零下载跳过、发现新批次自动拉取、校验、入库、物化并激活；
   - 保留手工 ZIP / 单表上传兜底，原件落盘不可变锁死，提供多源销售与汇总行分级核对明细弹窗及 24 表原件追溯下载。
2. **四页稳定经营看板 + 多月历史趋势**：
   - **第 1 页 · 数据概览**：7 张核心 KPI 卡（达成/完成率/同期/客单价与客单件/大单与一单四/新老客）、四维（管理条线 / 运营负责人 / 品牌 / 业态）按完成率降序平铺排名、全渠道与去年同期每日销售趋势、可折叠「周环比进度」扩展卡、13 列单店明细；
   - **第 2 页 · 线上销售**：双商城业绩及占比总销售与同比、企微添加率、任务执行率、邀约维护率、双商城拆解构成、13 列单店明细；
   - **第 3 页 · 会员结构**：全量会员总量/有消费会员/贡献额/人均贡献/生日回购（**本月生日顾客人数默认取 `4302` 有效休眠口径**，规则工作台可切 `4104` 全量）、4 档会员等级（含 `4113_prior` 同比）、4 档消费时长（`6A/6B/6C/无效(400天以上)`）、19 列二级分组表头单店明细；
   - **第 4 页 · 会员资产**：储值充值/提货消费/储值余额、新增与消化积分及积分消化率（`消化 ÷ 新增`）、`4406`/`4407` 礼品核销使用率、可折叠「券核销统计（4411）」扩展卡、12 列单店明细；
   - **多月趋势**：跨月快照 `Decimal` 确定性聚合与月度环比（MoM）/ 同比（YoY）组合趋势图；
   - 全站支持 **6 组浅色主调换肤**（CSS + ECharts 同步联动）、三态排序与一键复位、单店四页综合详情抽屉、带口径说明的 3 工作表 `.xlsx` 导出及切页状态保活。
3. **业务自助微调（规则工作台 + 自定义列与安全 AST 派生指标）**：
   - **自助规则工作台**：门店→运营负责人/品牌/条线/业态/撤店覆写、品牌合并（默认 `L → N`）、管理条线（`KR`/`N`/`XCEM`）、渠道归类、**EC 邀约默认白名单核心 6 类**（金卡/黑金卡常规与 30 天降级 + 即将升级准黑金卡 + 有效休眠生日维护，可自由勾选全部 13 类）、5 项口径开关（含本月生日默认 `4302` 有效休眠）、红黄绿阈值、零落库实时试算 Diff 与历史版本一键回滚；
   - **自助报表微调**：四页单店表列显隐与列序持久化、基于 Python `ast` 白名单四则运算的 **安全派生指标**（严禁 `eval`/`exec`，全程 `Decimal` 精算、除零返回 `None`，支持个人与团队共享并同步带入 `.xlsx` 导出）。
4. **防幻觉 AI 经营简报与自然语言分析视角**：
   - **LLM 统一网关**：支持团队统一扁平 `config/models.yaml`（`prod` 企业内网 / `demo` 智谱云端）、`STRICT_INNER_MODEL_ONLY` 内网硬隔离、页面可视化「模型配置」加密覆写、百万 Token `Decimal` 计账与统一敏感词/密钥脱敏；
   - **经营简报与重点关注清单**：基于纯确定性扫描生成的零 PII `FactBundle` 事实包生成阶段简报，产出后强制执行 `fact_id` 与正文数值确定性复核；核验未通过先定向回灌大模型修正 1 次，复核仍不过自动降级确定性规则简报，**确保零编造数字落盘**；
   - **智能视角（NL → `ViewPatchSpec`）**：自然语言切换页面、筛选、排序、单店行高亮与 Top-N 聚焦，支持一键撤销与个人/团队常用视角保存；`VIEWER` 角色强制走免费确定性解析控制成本。
5. **账号与运营负责人行级数据权限隔离（RBAC）**：
   - 支持 `ADMIN` / `ANALYST` / `VIEWER` 三级角色与 `scope_supervisors` 运营负责人行级白名单，覆盖四页看板、单店详情、Excel 导出、经营简报、智能视角、常用视角、公式试算与多月趋势全路由硬隔离。

---

## 二、核心架构与确定性红线

```mermaid
flowchart LR
    WO["上游 WebOperon-Agent<br/>(V1.1.1+ · 24 表只读 X-API-Key)"] -->|"HTTPS/HTTP 跨机拉数<br/>或手工 ZIP 上传"| SNAP["不可变快照与解析层<br/>reset_dimensions + 汇总行剥离 + PII HMAC-SHA256"]
    SNAP --> DB[("双驱动数据库<br/>SQLite WAL / PostgreSQL 16<br/>schema='retail' · 12 张核心表")]
    DB --> MET["确定性指标与规则引擎<br/>Python Decimal 精算 · 汇总后现算比率 · 安全 AST"]
    MET --> UI["Vue 3 + ECharts 5 看板<br/>4 页看板 + 多月趋势 + 规则/列工作台"]
    MET -->|"零 PII FactBundle<br/>+ 红黄绿异常清单"| AI["LLM 统一网关<br/>内网隔离 · fact_id 复核 · 失败降级确定性"]
    AI -->|"经营简报 / ViewPatchSpec"| UI
```

- **计算确定性铁律**：所有金额全程使用 `Decimal`（内部以「元」存储，输出按 `ROUND_HALF_UP` 转万元），数据库仅存基础分子与分母，一切比率在目标维度聚合完成后现算；**严禁将原始 Excel 或未脱敏明细发给大模型**。
- **宁缺毋滥与汇总行剥离**：所有 BI 导出 `.xlsx` 强制执行 `ws.reset_dimensions()`；自带 `合计` / `整体 - 汇总` 行的报表在解析层物理剥离仅做勾稽验算；BI 无独立交叉源的子项（金卡生日人数、单独生日礼品核销）显式返回 `None` / 参考口径标注，严禁倒推编造。
- **PII 零泄露**：`4113`/`4407`/`4404`/`POS`/`2106` 顾客姓名、手机号与 unionId 在入库解析层即执行加盐 HMAC-SHA256 不可逆脱敏哈希，严禁明文 PII 进入数据库、API、导出文件、日志或大模型 Prompt；严禁将真实业务 Excel 提交进 Git。

---

## 三、本机五项目跨仓库端口基线（禁止冲突）

| 项目 / 用途 | Web / API 端口 | PostgreSQL 端口 | 说明 |
| --- | --- | --- | --- |
| Contract-Review-Agent（合同） | `8079` | `15431` | 已占用 |
| BidGuard-Agent（标书） | `8000` | `15432` | 已占用 |
| WebOperon-Agent（行者） | `8080`（裸跑 `8010`） | `15433` | 已占用（上游采集） |
| CeHeng-Agent（策衡） | `8084` | `15434` | 已占用 |
| **RetailInsight-Agent（本项目 · Docker）** | **`8085`**（可自动顺延） | **`15435`**（仅绑 `127.0.0.1`） | 单 `docker-compose.yml` 本机默认；Linux 服务器 `./install.sh` 自动设 Web 端口为 `80` |
| **RetailInsight-Agent（本项目 · 裸跑开发）** | 后端 **`8015`** / Vite **`5175`** | SQLite 默认 | Vite `/api`、`/health` 默认代理至 `http://127.0.0.1:8015` |
| **全局禁用端口** | `80`（Windows HTTP.sys）、**`8081`**（VMware NAT） | — | `80` 仅限独立 Linux 生产服务器；**`8081` 全环境严禁分配** |

---

## 四、快速开始

### 4.1 本地裸跑开发（SQLite WAL，默认 `8015` / `5175`）

```powershell
# 1. 准备环境变量（严禁在变量行尾追加 # 注释）
Copy-Item .env.example .env

# 2. 启动 Python 后端（端口 8015，启动自动加载根目录 .env）
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8015 --reload

# 3. 另开终端启动前端开发服务（端口 5175，自动代理至 8015）
cd frontend
npm install
npm run dev
```

访问 `http://127.0.0.1:5175`（开发模式未设 `BOOTSTRAP_ADMIN_PASSWORD` 且 `MODEL_ENV=demo` 时初始管理员为 `admin` / `Admin#2026`；`MODEL_ENV=prod` 时须在 `.env` 显式填写至少 8 位密码）。

### 4.2 本机 Docker 一键启停（单 `docker-compose.yml` + 自动避让端口冲突）

本项目采用**统一单个 `docker-compose.yml` + `.env`**（不再拆分 `docker-compose.prod.yml`），本机使用 `scripts/dev_env.ps1` 自动探测 `8085` / `15435` 占用并按顺序递增避让（强制跳过 `80` 与 `8081`），同步更新 `.env` 与 `CORS_ALLOWED_ORIGINS`：

```powershell
# 静态端口基线与配置自检
powershell -ExecutionPolicy Bypass -File scripts/dev_env.ps1 -Action check

# 一键构建并启动（postgres + app + nginx）
powershell -ExecutionPolicy Bypass -File scripts/dev_env.ps1 -Action up -Build

# 查看运行状态与健康探针 / 查看日志 / 停止容器（保留 ./data）
powershell -ExecutionPolicy Bypass -File scripts/dev_env.ps1 -Action status
powershell -ExecutionPolicy Bypass -File scripts/dev_env.ps1 -Action logs -Service app
powershell -ExecutionPolicy Bypass -File scripts/dev_env.ps1 -Action down
```

### 4.3 内网 Debian 12 服务器离线部署

请详见完整运维手册：[新服务器部署手册_内网Debian12.md](docs/新服务器部署手册_内网Debian12.md)。核心步骤：

```bash
tar -xzf retailinsight-deploy-1.0.0.tar.gz
cd retailinsight-deploy-1.0.0
chmod +x install.sh ctl.sh
./install.sh                  # 自动设入口 80、生成高熵密钥、校验 SHA256SUMS、载入离线镜像并初始化管理员
./ctl.sh health               # 查看三容器状态与 /health 版本号/PG方言
```

### 4.4 跨机对接上游 WebOperon V1.1.1+（只读 `X-API-Key` 推荐流程）

1. 在上游行者服务器（如 `10.0.2.103`）的 `.env` 中配置 `BULK_COLLECT_READ_API_KEY=<32字节随机串>` 与 `BULK_COLLECT_READ_API_TENANT_ID=tenant_a`，并执行 `./ctl.sh recreate app`；
2. 使用管理员账号登录 RetailInsight-Agent → 顶栏进入 **「数据管理」** → 点击 **「上游连接配置」**：
   - 服务地址填写 `http://10.0.2.103`（自动剔除误粘贴的末尾 `/collect`）；
   - 认证方式选择 **「只读密钥（推荐）」**，填入上述 `BULK_COLLECT_READ_API_KEY`；
   - 点击 **「测试连通」** 验证成功并保存（密钥经 AES-256-GCM 静态加密存储，零明文回显）；
3. 点击 **「一键从上游拉取」** 即刻同步最新 24 表并自动物化激活；亦可在数据管理页开启 **「定时自动同步调度」** 实现无人值守增量更新。

---

## 五、SQLite 迁移 PostgreSQL 16 与测试回归

### 5.1 本地 SQLite 数据一键迁移至 PostgreSQL 16

```powershell
# 预检（不写目标库）
.\.venv\Scripts\python.exe scripts/migrate_sqlite_to_pg.py --sqlite-path data/retailinsight.db --pg-url "postgresql+psycopg://retailinsight:<口令>@127.0.0.1:15435/retailinsight" --dry-run

# 原子迁移全部 12 张表并自动执行行数、Decimal 精度、AES-GCM 密文与快照清单全量验真
.\.venv\Scripts\python.exe scripts/migrate_sqlite_to_pg.py --sqlite-path data/retailinsight.db --pg-url "postgresql+psycopg://retailinsight:<口令>@127.0.0.1:15435/retailinsight"
```

### 5.2 全量回归与 PostgreSQL 16 双驱动测试

```powershell
# 前端类型检查与生产构建
cd frontend; npm run build; cd ..

# 全量离线 + 真机 24 表 + 红队精度/防幻觉/防 PII 回归测试
.\.venv\Scripts\python.exe -m pytest tests/ -v --tb=short

# PostgreSQL 16 专项回归（需指向 *_test 专用测试库；未就绪时自动清晰 skip 并提示启动命令）
$env:RETAILINSIGHT_PG_TEST_URL = "postgresql+psycopg://retailinsight:retailinsight_test_pw@127.0.0.1:15435/retailinsight_test"
.\.venv\Scripts\python.exe -m pytest tests_pg/ -v --tb=short
```

---

## 六、关键工程文档索引

- 工程红线与协作纪律：[AGENTS.md](AGENTS.md)
- 全量模块与 REST 接口契约：[INTERFACE.md](INTERFACE.md)
- 进度与交接基线：[HANDOVER.md](HANDOVER.md)
- 串行任务卡总览：[docs/cards/00-全量串行任务卡总览.md](docs/cards/00-全量串行任务卡总览.md)
- 内网 Debian 12 服务器部署手册：[docs/新服务器部署手册_内网Debian12.md](docs/新服务器部署手册_内网Debian12.md)
