# R04 · Vue 3 + ECharts 四页固定交互看板、6 组浅色主调换肤与数据管理/版本快照中心

- **状态**：已完成
- **阶段**：一期 MVP
- **前置依赖**：R01（`e9b2e23`）、R02（`952babd`）、R02.1（`4c234fe`）、R03（`a746fdb`）

---

## 一、本卡目标与边界

### 本卡必须完成
1. **带口径说明的确定性 `.xlsx` 导出引擎（`core/export_excel.py`）与后端支撑（`backend/app.py`、`backend/main.py`、`backend/schemas.py`）**：
   - 新增 `build_dashboard_export_xlsx()` 与 `GET /api/v1/dashboard/export-xlsx`，支持导出 4 页任意页面（含 3 张 Sheet：`单店明细`、`汇总与结构`、`指标口径与勾稽说明`），继承当前筛选条件与 `scope_supervisors` 行级隔离，零明文 PII；
   - 新增 `GET /api/v1/auth/preferences` 与 `PUT /api/v1/auth/preferences` 持久化用户换肤偏好；
   - 增加 CORS 支持与 `frontend/dist/` 静态 SPA 托管回退，新增 `backend/main.py` 启动入口（含非生产环境首次空库引导与生产环境 fail-closed 保护）。
2. **Vue 3 + TypeScript + Vite + ECharts 5 完整前端工程（`frontend/`）**：
   - **登录与 RBAC 视图**：JWT 登录、`/api/v1/auth/me` 会话恢复、按 `ADMIN / ANALYST / VIEWER` 控制数据同步/上传/连接配置按钮可见性与提示；
   - **6 组浅色主调换肤系统（`frontend/src/themes.ts`）**：清雅青绿（默认浅色）、晴空蔚蓝、暖砂米金、晨雾薰紫、樱岚珊瑚、曜石夜幕（可选暗色）；CSS 变量与全部 ECharts 图表色板实时联动，支持 `localStorage` 与后端用户偏好双持久化；
   - **全局筛选与版本栏**：快照版本切换、管理条线、`运营负责人`（全站统一称谓）、品牌（`L` 并入 `N`）、业态及重置；
   - **4 页完整交互看板（严格对齐《数据看板(1).xlsx》与 V3.0 经确认排版）**：
     - 第 1 页 · 数据概览：7 张 KPI 卡 + 四维完成率降序平铺排名（点击交叉筛选）+ ECharts 每日全渠道/同期双线面积趋势图 + 13 列可排序/搜索单店明细 + `.xlsx` 导出；
     - 第 2 页 · 线上销售：4 张 KPI 卡 + ECharts 双商城环形图与占比总业绩表 + EC 朋友圈/群发/邀约进度 + 13 列双商城分列单店明细 + `.xlsx` 导出；
     - 第 3 页 · 会员结构：5 张 KPI 卡（`金卡生日` 透明标 `—`）+ ECharts 会员等级环形图/4×6 表（含 `4113_prior` 同比）+ 4 档消费时长表（`6A/6B/6C/无效(400天以上)`）+ 19 列二级分组表头单店明细 + `.xlsx` 导出；
     - 第 4 页 · 会员资产：6 张 KPI 卡（`积分消化率 = 消化 ÷ 新增`）+ ECharts 礼品核销转化环（`4406/4407`）+ 金卡+礼品参考环（显式标注参考口径）+ 12 列单店明细 + `.xlsx` 导出；
   - **单店综合详情抽屉**：点击任意页店铺名弹出，呈现四页核心指标卡、ECharts 23 天单店趋势图、卡级与时长结构；
   - **顶栏「数据管理」与版本快照中心**：完整承载 R02 / R02.1 能力：
     - WebOperon 上游连接配置弹窗（仅 `ADMIN` 可写，支持 **「只读 API Key（推荐）」** 与 **「账号密码 JWT」** 两种认证方式切换、连通探测、零明文回显）；
     - 一键跨机拉取 WebOperon 24 表、手动上传 ZIP 整包、手动上传单表/多表 Excel、强制重新物化计算；
     - 版本快照列表（切换激活、删除非激活版本、保护当前激活版本）与当前/选中版本的 24 表来源清单（按系统筛选、PII 脱敏/汇总行剥离标签、SHA-256 摘要、安全下载只读原件）。
3. **测试与构建验收**：
   - `tests/test_r04_export_and_preferences.py`

---

## 三、实测验收记录（2026-12-25）

- **前端类型与生产构建**：
  - `cd frontend; npm run build`（执行 `vue-tsc --noEmit && vite build`）：**0 TypeScript 错误、0 构建告警**（6.02s），分包产物：`vue` 68.50 kB、`app` 98.79 kB、`echarts` 1,036.32 kB、`css` 18.99 kB。
- **后端全量回归测试**：
  - `pytest tests/ -v --tb=short` → **`20 passed, 0 failed, 0 skipped`**（141.78s，含 R01 9 项 + R02 5 项 + R02.1 1 项 + R03 3 项 + R04 2 项，本项目代码零告警）；
  - 4 页 `.xlsx` 导出均包含「单店明细」「汇总与结构」「指标口径与勾稽说明」3 张工作表、零明文 PII，且严格执行 `scope_supervisors` 行级数据隔离；用户换肤偏好读写持久化与 SPA 托管回退均实测通过。
- **代码卫生与边界门禁**：`BOM=0`、`CRLF=0`、`NO_NL=0`、`CORE_PRINTS=0`；`APP_VERSION == "0.1.0"` 与 `frontend/package.json` 版本 `"0.1.0"` 一致；`git status -s` 全部改动严格落在 R04 白名单内（`node_modules/` 与 `dist/` 均被 `.gitignore` 忽略）。：覆盖 4 页 `.xlsx` 导出内容与口径 Sheet、零 PII、RBAC/行级权限、用户偏好持久化及 SPA/健康检查；
   - `frontend/` 通过 `npx vue-tsc --noEmit` 零错误与 `npm run build` 打包成功；
   - 全量 `pytest tests/ -v --tb=short` 全绿。

### 本卡严禁触碰（边界封控）
- 不实现自助规则可视化编辑工作台（留 R05）；
- 不接入大模型或 AI 经营简报（留 R06）；
- 不修改 `core/db_models.py` 既定 12 表结构；
- 不递增 `backend/version.py`（保持 `APP_VERSION = "0.1.0"`，`frontend/package.json` 同步锁定 `"0.1.0"`）。

---

## 二、白名单文件清单

- `docs/cards/R04-Vue3与ECharts四页固定交互看板与数据版本中心.md`、`docs/cards/00-全量串行任务卡总览.md`、`HANDOVER.md`、`INTERFACE.md`
- `core/export_excel.py`
- `backend/main.py`、`backend/schemas.py`、`backend/app.py`
- `frontend/**`（Vue 3 + TypeScript + Vite + ECharts 工程源码与配置，不含 `node_modules/` 与 `dist/`）
- `tests/test_r04_export_and_preferences.py`

---

## 三、实测验收记录（2026-12-25）

- **前端类型与生产构建**：
  - `cd frontend; npm run build`（执行 `vue-tsc --noEmit && vite build`）：**0 TypeScript 错误、0 构建告警**（6.02s），分包产物：`vue` 68.50 kB、`app` 98.79 kB、`echarts` 1,036.32 kB、`css` 18.99 kB。
- **后端全量回归测试**：
  - `pytest tests/ -v --tb=short` → **`20 passed, 0 failed, 0 skipped`**（141.78s，含 R01 9 项 + R02 5 项 + R02.1 1 项 + R03 3 项 + R04 2 项，本项目代码零告警）；
  - 4 页 `.xlsx` 导出均包含「单店明细」「汇总与结构」「指标口径与勾稽说明」3 张工作表、零明文 PII，且严格执行 `scope_supervisors` 行级数据隔离；用户换肤偏好读写持久化与 SPA 托管回退均实测通过。
- **代码卫生与边界门禁**：`BOM=0`、`CRLF=0`、`NO_NL=0`、`CORE_PRINTS=0`；`APP_VERSION == "0.1.0"` 与 `frontend/package.json` 版本 `"0.1.0"` 一致；`git status -s` 全部改动严格落在 R04 白名单内（`node_modules/` 与 `dist/` 均被 `.gitignore` 忽略）。
