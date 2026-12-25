# R08 · 自助报表微调（自定义列显隐、安全 AST 派生指标与扩展卡片）

- **状态**：已完成
- **阶段**：二期演进第二卡（R07.1 `eb91e7b` 复核放行后启动）
- **前置依赖**：R05（`b07682d`）、R07.1（`eb91e7b`）

---

## 一、本卡目标与边界

### 本卡必须完成
1. **安全 AST 派生指标引擎与报表布局持久化（`core/ast_formula.py`，严禁 `eval`/`exec`）**：
   - 基于 Python 标准库 `ast` 实现严格白名单四则运算表达式解析与 `Decimal` 求值器：
     - 仅允许当前页合法数值列变量名（对齐 `PAGE_NUMERIC_COLUMNS`）、数字常量、括号与 `+` / `-` / `*` / `/` 四则运算及一元负号；
     - 显式拦截函数调用（`ast.Call`）、属性访问（`ast.Attribute`）、下标访问（`ast.Subscript`）、幂运算（防大数 DoS）、lambda、推导式、导入与非法变量名，超限长度/深度/节点数直接拒收返回中文校验错误；
     - 全程 `Decimal` 精算量化输出，分母为 `0` 或任一操作数为 `None` 时安全返回 `None`（前端展示 `—`）。
   - 支持每页自定义列显隐（`store_name` 锁定不可隐藏）、列顺序及个人派生公式列（持久化至 `UserORM.preferences_json["report_layout"]`）；支持管理员/分析师通过既有 `RuleProfileORM`（`rule_type="shared_derived_columns"`）发布团队共享派生列，零表结构变更；
   - 派生列动态渲染于四页单店明细表格并随 `.xlsx` 导出（尊重隐藏列与列序，且在「指标口径与勾稽说明」页附派生公式定义）。
2. **两项确定性业务扩展卡片（零 PII，严格服从筛选与 `scope_supervisors` 隔离）**：
   - **`4411` 券核销统计扩展卡片（第 4 页「会员资产」）**：
     - 在 `core/etl_pipeline.py` 补充 `bi_4411_current` 券核销物化，复用 `FactMemberSegmentORM`（`segment_type="coupon_4411"`、`segment_key` 存券类别），并支持对既有已物化快照按需快速补刷；
     - 第 4 页展示可折叠「券核销统计（4411）」卡片：总核销张数、用券金额、带动销售额及同比、券杠杆倍数、按券类别分布表与 ECharts 柱状图。
   - **周环比进度扩展卡片（第 1 页「数据概览」）**：
     - 基于 `fact_store_daily_sales` 确定性聚合当期「近 7 天 vs 前 7 天」及自然周（第 1 周、第 2 周…）销售额、日均额、双商城额与周环比增幅（分母为 0 返回 `None`），在第 1 页每日趋势下方提供可折叠「周环比进度」卡片。
3. **后端 REST API 与导出集成（`backend/schemas.py`、`backend/app.py`、`core/export_excel.py`）**：
   - 新增 `GET /api/v1/report-layout`、`PUT /api/v1/report-layout`、`POST /api/v1/report-layout/reset`、`PUT /api/v1/report-layout/shared`（仅 `ADMIN`/`ANALYST`）、`POST /api/v1/report-layout/validate-formula`（支持对当前快照样本门店实时试算）；
   - 输入模型一律 `extra="forbid"`；`/api/v1/dashboard/export-xlsx` 自动融合当前用户的可见列、列序与派生列。
4. **前端「列设置 / 派生指标」抽屉与两项扩展卡片（`frontend/`）**：
   - 新增 `ColumnConfigModal.vue`（四页工具栏一键打开：勾选列显隐、上移/下移列顺序、新增/编辑/删除个人或团队共享派生列、一键公式试算、一键恢复默认）；
   - 四页单店明细表格按用户列设置动态渲染列显隐、列序与派生列；第 1 页增加「周环比进度」可折叠卡片，第 4 页增加「券核销统计（4411）」可折叠卡片（含 ECharts 图表）。
5. **pytest 真机测试会话级缓存提速（`tests/conftest.py`）**：
   - 将 R01 / R02 / R03 / R06 / R07 / R08 重复解析 24 表真机文件的耗时收敛至 `tests/conftest.py` 的 `session` 级只读夹具与模板库复制机制，保留全部既有真机断言零删减并显著降低全量测试耗时。
6. **测试、文档与验收**：
   - 新增 `tests/test_r08_custom_columns_ast_and_cards.py`；同步 `INTERFACE.md`、`HANDOVER.md`、`docs/cards/00-全量串行任务卡总览.md`；
   - 跑通 `cd frontend; npm run build`（0 错误 0 告警）、全量 `pytest tests/ -v --tb=short` 与代码卫生检查后，按 `AGENTS.md` 纪律直接单笔中文 `git commit` 并暂停等待复核。

### 本卡严禁触碰（边界封控）
- 不修改 `core/db_models.py` 既定 12 表结构；
- 不递增 `backend/version.py`（保持 `0.1.0`）与 `frontend/package.json`（保持 `0.1.0`）；
- 暂不编写 `README.md`（留待 R10 封板），提交后暂停等待复核不自开 R09。

---

## 二、白名单文件清单

- `docs/cards/R08-自助报表微调自定义列安全AST派生指标与扩展卡片.md`、`docs/cards/00-全量串行任务卡总览.md`、`HANDOVER.md`、`INTERFACE.md`
- `core/ast_formula.py`、`core/etl_pipeline.py`、`core/metrics_engine.py`、`core/export_excel.py`
- `backend/schemas.py`、`backend/app.py`
- `frontend/src/**`
- `tests/conftest.py`、`tests/test_r01_live_24_reports_reconciliation.py`、`tests/test_r02_live_snapshot_ingest.py`、`tests/test_r03_live_24_reports_dashboard.py`、`tests/test_r06_llm_anomaly_and_brief.py`、`tests/test_r07_nl_view_and_saved_views.py`、`tests/test_r08_custom_columns_ast_and_cards.py`
