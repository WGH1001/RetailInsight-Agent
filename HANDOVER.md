# HANDOVER · RetailInsight-Agent 项目交接与进度基线

> 最后更新：2026-12-30（全量任务卡 R01 `e9b2e23`～R10 已全部验收封卡，完成 V1.0.1～V1.0.3 `b3aa63b`～`7ff50d4` 及 V1.0.4 / R10.7 `163fc3b`～`873ddbe`；**v1.0.4 正式发版封口**：`backend/version.py`、`frontend/package.json`、`docker-compose.yml` 镜像 tag、`install.sh`、README/HANDOVER/INTERFACE/部署手册统一至 `1.0.4`，离线包 `retailinsight-deploy-1.0.4.tar.gz`）
> 全量规划见 `docs/cards/00-全量串行任务卡总览.md`；工程红线见 `AGENTS.md`；接口契约见 `INTERFACE.md`。

---

## 一、项目定位与当前状态

- **项目名称**：零售经营数据分析智能体（`RetailInsight-Agent`）
- **版本基线**：`APP_VERSION = "1.0.4"`（v1.0.4 正式发版；离线包 `retailinsight-deploy-1.0.4.tar.gz`）
- **上游依赖**：`WebOperon-Agent` V1.1.1+（W35.8 封板，确定性 24 表批量直采 API + 只读 `X-API-Key` 鉴权，最新真机批次 `bc_20261224114904_2a0238` 覆盖 `2026-12-01 ~ 2026-12-23` 与去年同期 `2025-12-01 ~ 2025-12-23`）
- **归档参考资料（`docs/reference/`）**：
  - `数据看板(1).xlsx`（客户确认的 4 页权威排版）
  - `零售经营看板原型V2.4(1).html`（历史原型基线）
  - `phase0_architecture_and_cards_draft.md`（Phase 0 评审通过的立项架构草案）
  - `零售经营看板原型V3.0.html`（基于 24 份真机数据脱敏渲染的 V3.0 静态交互原型，零 PII，已补齐浅色系为主 6 组换肤预设与顶栏「数据管理」24 表清单/版本中心视图）

---

## 二、客户最终拍板口径（2026-12-24 锁定）

1. **顶栏筛选**：全局统一称谓「运营负责人」（替代“督导”），顶栏【全部顾客类型】替换为【运营负责人】。
2. **门店同期口径**：确认为撤店差异所致，门店同期默认以 `2101_销售计划达成_店铺明细` 为准（保留规则开关可切 `4204`）。
3. **消费时长口径**：400 天以上合并为一类「无效顾客」，即 `6A / 6B / 6C / 无效(400天以上)` 4 档（与 `4302` 100% 同源）。
4. **积分消化口径**：不再使用期初积分；`积分消化率 = 消化积分 ÷ 新增积分`（`4115` 直接算清）。
5. **其他默认口径（均在 R05 规则层支持自助切换）**：
   - 品牌合并：`L → N`；管理条线：`KR组`、`N组`、`XCEM所组`；
   - 企微添加：同时提供「累计已加」与「期间新加」；
   - EC 邀约维护：默认统计核心 6 类（金卡/黑金卡常规与 30 天降级 + 即将升级准黑金卡 + 有效休眠生日维护，`9b0cd56` 起），规则页可自由勾选全部 13 类；
   - 储值充值取 `4404` 本金账户、提货消费取 `POS` 本金消费、储值余额取 `4404` 余额表；
   - 生日顾客人数默认取 `4302` 有效休眠（`9b0cd56` 起，支持切换 `4104` 全量）。
6. **已核实 BI 无独立交叉源的 2 处子项透明处理**：
   - 第 3 页「金卡生日顾客人数」显示 `—` 并在口径说明标注；
   - 第 4 页「金卡生日礼品使用率」展示 `4407` 金卡/黑金卡整体领礼与购买转化并明确标注为「金卡+礼品参考（BI 暂无单独生日礼品维度）」。

---

## 三、任务卡推进进度

| 卡号 | 卡名 | 状态 | 备注 |
|---|---|---|---|
| **R01** | 工程骨架、双驱动底座与 24 表安全解析内核 | 已完成（`e9b2e23`） | `pytest tests/ -v` `9 passed, 0 failed, 0 skipped`（39.49s）；四方总销售 `1757.377213` 万 6 位精确勾稽；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0`；同步交付 V3.0 原型 |
| **R02** | 跨机对接 WebOperon 拉数、手工上传与版本快照服务 | 已完成（`952babd`） | `pytest tests/ -v` `14 passed, 0 failed, 0 skipped`（144.78s）；合成+真机 24 表 Mock WebOperon 拉取（含单文件降级补拉、SHA-256 篡改拒收、幂等复用）与手工 ZIP/单表上传均通过，四方勾稽 `1757.377213` 万全绿；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R02.1** | 支持上游 WebOperon V1.1.1 只读 `X-API-Key` 鉴权补丁 | 已完成（`4c234fe`） | `pytest tests/ -v` `18 passed, 0 failed, 0 skipped`（177.47s）；零表结构变更（AES-256-GCM 版本化凭证信封），免 `/auth/login` 避开生产图形验证码，`X-API-Key` 探测/拉数/降级补拉/错误 Key 401/零明文回显/切回 JWT 全绿；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R03** | 确定性指标核算引擎（4 页全指标）与基础规则层 | 已完成（`a746fdb`） | `pytest tests/ -v` `17 passed, 0 failed, 0 skipped`（195.75s）；合成与 24 表真机 4 页 REST API 全部通过，四方 `1757.377213` 万、双商城 `54.05/15.88` 万、全量会员 `437,236`、储值/积分消化率 `79.40%`、礼品 `2231/950.60` 万精确对齐，零明文 PII；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R04** | Vue 3 + ECharts 四页固定交互看板与数据版本中心 | 已完成（`f8d179a`） | `vue-tsc --noEmit` 0 错误、`vite build` 零告警打包通过（6.02s）；`pytest tests/ -v` `20 passed, 0 failed, 0 skipped`（141.78s）；含 6 组浅色主调换肤、4 页交互看板、单店详情抽屉、3 工作表带口径 `.xlsx` 导出、数据管理中心（支持 WebOperon V1.1.1 只读 `X-API-Key` / 账号密码双模式配置、跨机拉数、ZIP/单表上传、24 表清单与原件下载）；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R05** | 自助规则工作台（门店归属、口径开关、预警阈值） | 已完成（`b07682d`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.34s）；`pytest tests/ -v` `21 passed, 0 failed, 0 skipped`（186.01s）；交付 5 项口径开关、EC 13 类白名单、门店归属覆写、品牌/条线/渠道字典、红黄绿阈值联动、零落库实时试算对比 Diff、规则历史一键回滚，并同步落盘五项目端口基线（后端 `8015` / Vite `5175`）；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R05.1** | 勾稽分级展示、三态排序复位与全站中文化精修 | 已完成（`51e0437`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.39s）；`pytest tests/ -v` `23 passed, 0 failed, 0 skipped`（156.63s）；完成核心四方销售勾稽分级（`4406` 刷新时差作为参考项独立提示 + 可点击多源核对明细弹窗）、顶栏版本简称与默认标题精简、四页单店表三态排序与「恢复默认排序」一键复位、全站业务中文化精修、上游连接默认 `http://10.0.2.103` 与末尾 `/collect` 自动清理；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R06** | LLM 网关、确定性异常扫描与 AI 经营简报/关注清单 | 已完成（`03e4849`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.47s）；`pytest tests/ -v` `27 passed, 0 failed, 0 skipped`（268.56s）；交付全站东八区北京时间修复（`core/time_utils.py` + `frontend/src/utils/format.ts` 兼容历史无时区 UTC 字符串）、R10 单 `docker-compose.yml` + `.env` 规划更新、`core/llm_gateway.py`（双通道 `demo` 硅基流动 / `prod` 内网网关、严格内网隔离、统一脱敏、元/百万 Tokens `Decimal` 计价、结构化自愈与无 Key 优雅降级）、`core/anomaly_detector.py`（纯确定性红黄绿异常扫描与零 PII `FactBundle`）、`core/ai_brief_service.py`（`fact_id` 确定性数值核验、缓存、审计、Markdown 导出）与前端「经营简报」视图；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R06.1** | 密钥防泄露、防幻觉自愈降级与缓存导出加固 | 已完成（`fde1441`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.34s）；`pytest tests/ -v` `28 passed, 0 failed, 0 skipped`（230.40s）；`AppSettings` 密钥升级 Pydantic `SecretStr` 屏蔽明文打印、大模型核验未通过定向回灌修正 1 次且复核仍不过自动降级确定性简报、LLM 就绪时仅复用 `llm` 缓存不被旧降级缓存阻挡、导出文件名清洗 Windows 非法字符与前端历史导出统一 `try/catch` 错误提示；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R07** | AI 自然语言驱动分析视图（NL → ViewPatchSpec）与常用视角 | 已完成（`0602d69`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.80s）；`pytest tests/ -v` `31 passed, 0 failed, 0 skipped`（302.32s）；交付 `core/nl_view_service.py`（受限 `ViewPatchSpec(extra="forbid")`、逐页排序/高亮白名单、LLM 结构化自愈 + 无 Key 确定性中文意图解析、`scope_supervisors` 硬防越权拦截、复用 `SavedViewORM` 的个人/共享常用视角 CRUD 与北京时间序列化）、5 个 R07 REST API 与前端「智能视角」交互条（快捷指令、行高亮与 Top-N、一键撤销、保存/管理常用视角弹层）；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R07.1** | 自然语言负向排序修复、连续视角保留与权限成本加固 | 已完成（`eb91e7b`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.97s）；`pytest tests/ -v` `31 passed, 0 failed, 0 skipped`（341.66s）；修复负向语义含「前 N 家」反排问题并确立显式 `按<指标>` 优先级、连续 NL 指令保留同页高亮与 Top-N 且拦截无变更撤销栈入栈、高亮胶囊区分当前可见命中与总命中、`VIEWER` 调用 `/view-patch` 强制零费用确定性解析、常用视角保存与更新强制校验 `scope_supervisors` 防越权；同步更新 `AGENTS.md` 协作提交纪律；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R08** | 自助报表微调（自定义列显隐、安全 AST 派生指标与扩展卡片） | 已完成（`7ea764f`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（7.19s）；`pytest tests/ -v` `35 passed, 0 failed, 0 skipped`（**65.81s**，经 `tests/conftest.py` 24 表会话级缓存提速，较 R07.1 的 341.66s 压缩 80.7%）；交付 `core/ast_formula.py`（禁 `eval`/`exec` 白名单四则 `Decimal` 求值与除零安全、个人列显隐/列序复用 `UserORM.preferences_json`、团队共享派生列复用 `RuleProfileORM`）、5 个 `/api/v1/report-layout*` 接口、四页动态列/派生列与 Excel 同步导出、第 1 页「周环比进度」与第 4 页「券核销统计（4411）」（真机 `3,988` 张 / `278.14` 万 / 7 类别 + 旧快照按需补刷）及前端 `ColumnConfigModal.vue`；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R08.1** | 统一模型配置、`.env` 自动加载、前端模型管理弹窗与重算/保活修复 | 已完成（`059b18d`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（7.95s）；`pytest tests/ -v` `39 passed, 0 failed, 0 skipped`（**61.16s**）；交付团队统一扁平 `config/models.yaml`（`default_env: prod`、`envs.{demo,prod}`、定价表与 `chat_options.reasoning_effort` 透传）、`.env.example`（无行尾 `#` 注释）与 `backend/main.py` 自动加载 `.env`、复用 `RuleProfileORM` 的 AES-256-GCM 加密运行时模型配置与 4 个 `/api/v1/ai/model-config*` 接口、前端 `ModelConfigModal.vue`、修复 `etl_pipeline` 重算不刷新旧快照核对状态 bug 与 `DataCenterView` 旧口径提示、以及 `App.vue` 懒挂载 + `v-show` 多页保活与账号切换重置；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R09** | 运营负责人账号与行级权限管理、后台定时自动拉数与多月历史趋势对比 | 已完成（`2532a04`） | `vue-tsc --noEmit && vite build` 0 错误 0 告警（8.50s）；`pytest tests/ -v` `43 passed, 0 failed, 0 skipped`（**64.28s**）；交付 `backend/auth.py` 管理员账号管理（`GET/POST/PUT /api/v1/admin/users*`、零密码哈希回显、防停用/降权最后活跃管理员 409、运营负责人 `scope_supervisors` 全链路隔离）、`core/auto_sync_scheduler.py`（复用 `RuleProfileORM` 存配置与东八区运行状态、全天/工作时段窗口、依赖 R02 SHA-256 幂等零下载跳过、新批次自动入库物化激活、测试默认不启线程、`GET/PUT /api/v1/upstream/auto-sync` 与 `POST /run-now`）、`core/metrics_engine.py` 跨月 `Decimal` 环比/同比趋势与 `GET /api/v1/dashboard/multi-month-trend`（单月友好基线零报错）及前端 `UserAccessModal.vue`、`DataCenterView` 自动调度卡片、`MultiMonthTrendPage.vue`；不改 12 表结构、不升版本号；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0` |
| **R10** | PG16 迁移验真、红队/精度封板、单 `docker-compose.yml` 容器化与完整文档 | 已完成 | `vue-tsc --noEmit && vite build` 0 错误 0 告警（6.57s）；`docker compose -f docker-compose.yml config --quiet` 校验通过（0）；`scripts/dev_env.ps1 -Action check` 静态端口与模板自检通过（0）；`bash -n install.sh deploy/ctl.sh` 与 PowerShell AST 语法校验全通过；`pytest tests/ -v` **`48 passed, 0 failed, 0 skipped`（66.14s）**；`pytest tests_pg/ -v` 3 项 PG16 专项回归在无测试库时清晰 skip 并输出启动命令；交付 `scripts/migrate_sqlite_to_pg.py`（12 表原子幂等迁移 + 序列同步 + 全量验真）、`scripts/bootstrap_admin.py`、`tests_pg/`、`tests/test_r10_redteam_and_sealing.py`、统一单 `docker-compose.yml`（PG 仅绑 `127.0.0.1:${POSTGRES_PORT:-15435}:5432`、固定 `:0.1.0` tag）、`deploy/` + `install.sh` + `scripts/dev_env.ps1` + `build_offline_bundle.ps1`、`README.md` 与 `docs/新服务器部署手册_内网Debian12.md`；不改 12 表结构；封卡时保持 `APP_VERSION=0.1.0` 冻结（已于 v1.0.0 正式发版递增）；`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0 INLINE_COMMENTS=[]` |
| **发版 v1.0.0** | 正式发版封口（版本号递增与离线包构建） | 已完成（`4938e53`） | 版本号统一递增至 `1.0.0`：`backend/version.py`、`frontend/package.json`/`package-lock.json`、`docker-compose.yml`（`retailinsight-app:1.0.0` / `retailinsight-nginx:1.0.0`）、`install.sh`、`README.md`、`HANDOVER.md`、`INTERFACE.md`、`docs/新服务器部署手册_内网Debian12.md`、`docs/cards/00-全量串行任务卡总览.md`；同步纳入规则默认值升级 `9b0cd56`（EC 核心 6 类、本月生日默认 `4302` 有效休眠）；构建 `retailinsight-deploy-1.0.0.tar.gz` 离线包与 `1.0.0` 源码包并输出全套验收材料至仓外 |
| **发版 v1.0.1** | 性能并发加固、思考模型适配与交互精修发版 | 已完成（`9bb9436`） | 汇总 `b3aa63b`、`93b3e35`、`f892870`：入库复用解析结果一次物化消除二次解析、进程内锁 + PostgreSQL 咨询锁防并发重算、`app` 默认 `mem_limit: 4g` 与 `UVICORN_WORKERS=2`（PG 咨询锁防多 Worker 重复轮询）；简报/智能视角 `max_tokens` 放宽至 `8192` / `2048`、清洗 `[Fxxx]`/`[ANMxxx]` 编号、表单弹窗禁点遮罩误关、24 表显式月份下拉、网关 `502/504` 中文提示、多月趋势页隐藏冗余单月选择器；四处版本号及文档同步递增至 `1.0.1`，构建 `retailinsight-deploy-1.0.1.tar.gz` 并同步仓外验收材料 |
| **发版 v1.0.2** | 完整 24 表同步门禁、残缺快照护栏与草稿自动清理发版 | 已完成（`68a22ed`） | 汇总 `5268e13`：跨机拉取行者最新批次默认携带 `complete_only=true` 自动跳过上游残缺/补采中半成品批次；双重激活护栏拦截残缺快照覆盖健康 `24/24` 激活看板（非激活草稿留存 + 数据管理页黄色提醒）；同批次上游补齐 `24/24` 并激活后自动清理旧残缺草稿（含磁盘与事实表）；定时同步新增 `partial_blocked` 状态提示；手动激活缺表快照增加二次确认；四处版本号及文档同步递增至 `1.0.2`，构建 `retailinsight-deploy-1.0.2.tar.gz` 并同步仓外验收材料 |
| **发版 v1.0.3** | R10.3～R10.6 资产 YTD / `4409`、快照治理、红队加固与批量历史月同步 | 已完成（`3a1a28b`） | 汇总 `47d148d`、`9e1190a`、`2675f13`、`7ff50d4`：会员资产新增年度累计（YTD）储值充值与提货消费及常驻「券发放与核销效率（4409）」（兼容老 24 表快照、自动识别 25 表）；数据管理页新增按月留锚点 + 当月滚动窗口自动与手动预览清理（生产默认 `SNAPSHOT_AUTO_CLEANUP_ENABLED=1`、当月 5 / 历史月 1 / 残缺 TTL 3 天）、激活置顶 / 按年筛选 / 多维排序与「批量同步历史月」弹窗（支持保持激活版不变、同批次 `24→25` 表升版清旧副本）；红队安全与 3 Worker 并发加固（行级隔离补齐、PG 写锁先物化后原子激活、防密钥挟持、清孤儿）及多月趋势导出 Excel、全角色自助改密、月度序时时间进度；不改 12 张核心表结构，四处版本号与文档同步递增至 `1.0.3` |
| **发版 v1.0.4** | R10.7 全站性能深度提速、Excel 风格月份筛选弹层与异步批量同步 | 已完成 | 汇总 `163fc3b`、`c15d326`、`873ddbe`：重构多月趋势与 YTD 为批量 SQL 聚合、消除版本列表 N+1、新增带 `materialized_at` 签名校验的有界 LRU 查询缓存并实现前端首屏并行加载；多月趋势升级「快捷胶囊 + Excel 风格竖排筛选弹层」（搜索、按年分组三态勾选、全选/全不选/反选、草稿确认与纯前端即时重算）；新增跨 3 Worker 共享进度的异步批量同步接口（复用 `RuleProfileORM` + PG 咨询锁防重入，零改表/零 Redis）与前端「后台运行 / 收起」及顶栏进度胶囊；口径弹窗补齐同比/环比/同期为 0 与自然周总环比/日均环比说明；四处版本号与文档同步递增至 `1.0.4` |

---

## 四、跨智能体联调状态（WebOperon V1.1.1）

- **WebOperon `X-API-Key` 只读鉴权适配（R02.1 后端 + R04 前端已全面就绪）**：后端已适配上游 `10.0.2.103` `WebOperon V1.1.1` 只读 `X-API-Key` 鉴权（规避生产环境登录图形验证码，放行 6 个只读接口）；R04 前端「上游连接配置」弹窗（`UpstreamConnModal.vue`）已同步提供「只读 API Key（推荐）」与「账号密码 JWT」双模式切换与即时连通探测。

---

## 五、本机五项目跨仓库端口基线（禁止冲突）

- **已占用端口**：合同 `8079` / PG `15431`；标书 `8000` / PG `15432`；行者 WebOperon `8080` / PG `15433`（裸跑 `8010`）；策衡 `8084` / PG `15434`。
- **全局禁用端口**：`80`（Windows 本机 HTTP.sys，仅限独立 Linux 生产包）、`8081`（VMware NAT，严禁分配）。
- **RetailInsight-Agent 专属端口与单编排规范**：
  - 本地裸跑开发默认：后端 `uvicorn` **`8015`**、前端 Vite **`5175`**（代理默认指向 `http://127.0.0.1:8015`）；
  - R10 容器化统一采用**单个 `docker-compose.yml` + `.env`**（不再拆分 `docker-compose.prod.yml`），通过 `.env` 与 `install.sh` 区分本机与服务器环境；
  - 本机默认 `NGINX_HTTP_PORT=8085`、`POSTGRES_PORT=15435`，支持脚本探测占用自动顺序递增避让并强制跳过禁用端口 `8081`；PostgreSQL 仅绑定 `127.0.0.1:${POSTGRES_PORT:-15435}:5432`；服务器运行 `./install.sh` 时自动将入口端口写为 `80`。
