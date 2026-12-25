# R06 · LLM 统一网关、确定性异常扫描、AI 经营简报与全站东八区时区修复

- **状态**：已完成
- **阶段**：一期收官（R05.1 后，完成一期全部规划交付）
- **前置依赖**：R05（`b07682d`）、R05.1（`51e0437`）

---

## 一、本卡目标与边界

### 本卡必须完成
1. **全站东八区（北京时间 `UTC+8`）时区修复**：
   - 新增 `core/time_utils.py`，统一提供 `CN_TZ`、`now_cn()`、`to_cn_datetime()`、`format_cn_iso()`（输出带 `+08:00` 的 ISO 字符串，自动将 SQLite 丢失时区后缀的 naive UTC 视为 UTC 后转 `UTC+8`）与 `format_cn_display()`；
   - 修复 `core/snapshot_service.py`（`_new_version_id()` 改为北京时间，快照 `created_at`、上游连接 `updated_at`、审计日志 `created_at` 统一带 `+08:00`）、`core/rules_store.py`（规则历史 `updated_at` 统一带 `+08:00`）、`core/export_excel.py`（导出时间改北京时间）及 R06 简报时间；
   - 在 `frontend/src/utils/format.ts` 新增 `fmtDateTimeCn()` 与 `fmtShortTimeCn()`（兼容历史 SQLite 无时区后缀的 UTC 字符串自动补 `Z` 再按东八区格式化），全站替换 `GlobalFilterBar.vue`、`DataCenterView.vue`、`RuleWorkbenchView.vue` 与新简报页的时间展示。
2. **同步更新 R10 容器化规划（不写 `README.md`，留待 R10 封板）**：
   - 更新 `AGENTS.md`、`HANDOVER.md`、`docs/cards/00-全量串行任务卡总览.md`：R10 统一采用单个 `docker-compose.yml` + `.env`（不再拆分 `docker-compose.prod.yml`），由 `.env` 与 `install.sh` 区分本机与服务器环境（本机默认 `NGINX_HTTP_PORT=8085`、`POSTGRES_PORT=15435`，探测占用自动递增避让并跳过 `8081`；PostgreSQL 仅绑定 `127.0.0.1:${POSTGRES_PORT:-15435}:5432`；服务器运行 `./install.sh` 自动将入口端口设为 `80`）。
3. **LLM 统一网关（`core/llm_gateway.py` + `config/models.yaml`）**：
   - 双通道路由：`demo` 硅基流动（`https://api.siliconflow.cn/v1`、`SILICONFLOW_API_KEY`）与 `prod` 企业内网网关（`http://10.0.2.81:3000/v1`、`PRIVATE_API_KEY`）；
   - `STRICT_INNER_MODEL_ONLY=1` 时强制内网/白名单主机校验（非内网域名 fail-closed 拦截）；
   - 统一出网脱敏（手机号、身份证、密钥/Bearer Token）与元/百万 Tokens `Decimal`（`0.0001` 元精度）计价及审计账本记录；
   - 支持结构化 Pydantic 输出与有界报错回灌自愈 `chat_structured_with_repair()`（供 R06 简报与 R07 `ViewPatchSpec` 复用）；
   - 未配置密钥或网关不可达时优雅降级为确定性规则简报（0 报错、0 幻觉、0 Token 成本）。
4. **纯确定性异常扫描与结构化 `FactBundle`（`core/anomaly_detector.py`）**：
   - 100% 确定性扫描四页聚合指标与可配置 `AlertThresholds`（目标完成率、销售同比、企微添加率、朋友圈/群发执行率、EC 邀约维护率、会员消费/生日回购、储值充值/净流出、积分消化率、礼品核销转化与库存）；
   - 生成唯一 `fact_id` 索引的结构化 `FactBundle` 与按红/黄/绿严重度排序的 `AnomalyItem` 清单，严禁透传原始明细或任何 PII。
5. **AI 经营简报服务与 `fact_id` 确定性数值核验（`core/ai_brief_service.py`）**：
   - 基于 `FactBundle` + `AnomalyList` 生成阶段经营总结、亮点、重点关注风险与落地行动建议，落盘复用既有 `AiReportORM` 表（零表结构变更），按 `(version_id, rule_hash, filter_hash)` 缓存并支持强制刷新、纯规则快速生成、历史查阅与 Markdown 导出；
   - 强制执行 `fact_id` 锚点与数值确定性核验（拦截无效 `fact_id` 与未经 `FactBundle` 佐证的编造数值）。
6. **REST API 与前端看板集成**：
   - 后端暴露 `/api/v1/ai/status`、`/api/v1/ai/brief/current`、`/api/v1/ai/brief/generate`、`/api/v1/ai/brief/history`、`/api/v1/ai/brief/{report_id}`、`/api/v1/ai/brief/{report_id}/export`（严格执行 `scope_supervisors` 行级数据隔离）；
   - 前端新增「经营简报」视图（`AiBriefView.vue`），联动顶栏全局筛选与版本切换，支持一键生成、纯规则快速生成、复制粘贴发群、导出 Markdown、红黄绿异常筛选、点击异常门店直达单店详情抽屉、事实核验底表展开与历史简报切换。
7. **测试与验收**：
   - 新增 `tests/test_r06_llm_anomaly_and_brief.py` 覆盖时区（新旧记录东八区）、LLM 网关双通道/内网拦截/脱敏/百万 Token Decimal 计价/结构化自愈/无 Key 降级、确定性异常扫描（联动 R05 阈值）、`fact_id` 幻觉数值拦截、REST API 权限与行级隔离及 24 表真机简报生成；
   - 通过 `cd frontend; npm run build` 0 错误 0 告警与全量 `pytest tests/ -v --tb=short` 全绿。

### 本卡严禁触碰（边界封控）
- 不修改 `core/db_models.py` 既定 12 表结构（直接复用 `AiReportORM` 与 `AuditLogORM`）；
- 不递增 `backend/version.py`（保持 `0.1.0`）与 `frontend/package.json`（保持 `0.1.0`）；
- 不提前编写 `README.md` 与 R07 自然语言视图补丁前端对话功能。

---

## 二、白名单文件清单

- `docs/cards/R06-LLM网关确定性异常扫描与AI经营简报.md`、`docs/cards/00-全量串行任务卡总览.md`、`AGENTS.md`、`HANDOVER.md`、`INTERFACE.md`
- `config/models.yaml`
- `core/time_utils.py`、`core/settings.py`、`core/snapshot_service.py`、`core/rules_store.py`、`core/export_excel.py`、`core/llm_gateway.py`、`core/anomaly_detector.py`、`core/ai_brief_service.py`
- `backend/schemas.py`、`backend/app.py`
- `frontend/src/**`
- `tests/test_r06_llm_anomaly_and_brief.py`

---

## 三、实测验收记录

- 前端构建：`cd frontend; npm run build`（`vue-tsc --noEmit && vite build`）→ 0 错误、0 告警（6.47s）；
- 前端时区直测：`node --input-type=module` 直接导入 `frontend/src/utils/format.ts` 验证 `naive_utc` / `space_utc` / `aware_utc` / `aware_cn` 均精确输出北京时间 `2026-12-25 11:02:53` 与 `12-25 11:02`；
- 全量测试：`pytest tests/ -v --tb=short` → `27 passed, 0 failed, 0 skipped`（268.56s，覆盖东八区时区、LLM 双通道/内网强拦截/脱敏/Decimal 百万 Token 计价/结构化自愈/无 Key 降级、`fact_id` 幻觉数值拦截、R05 阈值联动、RBAC/负责人行级隔离、Markdown 导出及 24 表真机端到端简报）；
- 代码卫生与版本冻结：`APP_VERSION == "0.1.0"`、`frontend/package.json == "0.1.0"`、`core/db_models.py` 零变更、`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0`。
