# R07 · AI 自然语言驱动分析视图（NL → ViewPatchSpec）与常用视角保存

- **状态**：已完成
- **阶段**：二期演进首卡（一期 R01～R06.1 封板后启动）
- **前置依赖**：R06（`03e4849`）、R06.1（`fde1441`）

---

## 一、本卡目标与边界

### 本卡必须完成
1. **受限 `ViewPatchSpec` 协议与双模式自然语言解析（`core/nl_view_service.py`）**：
   - 定义严格 `ConfigDict(extra="forbid")` 的 Pydantic v2 模型 `ViewPatchSpec`、`ViewHighlightRule` 与 `SavedViewSpec`：
     - `target_page`：仅允许 `overview` / `online_sales` / `member_structure` / `member_assets`（与全站枚举统一）；
     - 筛选补丁：`line`、`supervisor`、`brand`、`biz_type`、`hide_closed_zero`、`keyword`、`reset_filters`；
     - 排序补丁：`sort_by`、`sort_asc`（按 `target_page` 逐页严格白名单校验合法列名，拦截任意非法字符串或跨页非法列）；
     - 行高亮条件：`highlight`（含 `field`、`op` 仅限 `lt`/`lte`/`gt`/`gte`/`eq`、`value`、`label`、`tone` 仅限 `warn`/`good`/`accent`，字段严格限定对应页面合法数值列）；
     - `top_n`（可选限制前 N 家门店展示，范围 `1..200`）与 `explanation`（中文应用解释）；
   - **LLM 优先 + 有界自愈**：已配置密钥时调用 `LLMGateway.chat_structured_with_repair(..., ViewPatchSpec)`，仅注入当前版本的合法筛选候选枚举（条线/运营负责人/品牌/业态/页面列名），严禁透传任何门店明细或 PII；解析结果二次经后端白名单校准并记录 `NL_VIEW_PATCH` 费用审计日志；
   - **无 Key / 网关异常 / 仅内网拦截时优雅降级**：内置确定性中文自然语言意图解析器，覆盖高频经营问法（如“只看王宇负责的门店按完成率升序”“切到线上销售看奥特莱斯双商城业绩”“高亮完成率低于60%的K品牌门店”“看同比负增长前10家店”“恢复默认视角”等），确保未配置密钥亦可零报错流畅体验；
   - **防越权硬红线**：任何自然语言指令产出的 `supervisor` 补丁必须严格服从当前用户的 `scope_supervisors` 行级数据隔离——若受限账号尝试指定越权运营负责人，自动拦截/裁剪回其授权范围并在响应中给出明确中文提示。
2. **常用视角持久化与权限隔离（复用既有 `SavedViewORM`，零表结构变更）**：
   - 实现常用视角的保存、查询（当前用户个人视角 + 共享视角）、更新与删除；
   - 权限边界：全部登录角色可查看共享视角与保存/管理个人视角；仅 `ADMIN` / `ANALYST` 可发布或取消 `is_shared=True` 共享视角；普通用户仅可修改/删除本人创建的视角，禁止越权删除他人视角（`ADMIN` 可管理共享视角）；
   - 时间字段统一通过 `core/time_utils.py` 的 `format_cn_iso()` 输出带 `+08:00` 的北京时间。
3. **REST API 与接口契约（`backend/schemas.py`、`backend/app.py`、`INTERFACE.md`）**：
   - 新增 `POST /api/v1/ai/view-patch`、`GET /api/v1/views`、`POST /api/v1/views`、`PUT /api/v1/views/{view_id}`、`DELETE /api/v1/views/{view_id}`；
   - 所有请求输入 Pydantic 模型一律 `extra="forbid"`，同步更新 `INTERFACE.md` 与 `HANDOVER.md`。
4. **前端自然语言分析助手与常用视角交互（`frontend/`）**：
   - 新增「自然语言分析视角」轻量交互条（`NlViewBar.vue`）挂载在 4 页经营看板顶部筛选栏下方：支持自然语言输入、一键快捷示例、实时应用（自动切页 / 更新筛选 / 更新排序 / 门店行高亮与前 N 条收敛 / 展示中文视角解释胶囊与高亮命中数）、**一键撤销**（完整恢复应用前页面/筛选/排序/高亮状态）与 **保存为常用视角**；
   - 新增「常用视角」选择与管理弹层（`SavedViewsModal.vue`）：支持个人/共享分类浏览、一键应用、编辑共享状态（仅管理员/分析师）、安全删除与北京时间展示，所有请求均配 `try/catch` 中文错误提示；
   - 4 页单店明细表格支持高亮行视觉标注与 `top_n` 提示（不破坏既有三态排序复位与 Excel 导出）。
5. **双轨测试与验收**：
   - 新增 `tests/test_r07_nl_view_and_saved_views.py` 覆盖 `ViewPatchSpec` 严格 Schema 与非法列名拦截、LLM 结构化自愈与无 Key 确定性兜底、`scope_supervisors` 防越权、常用视角 CRUD 与跨用户删除 403 拦截、共享视角 RBAC 限制、北京时间序列化及 24 表真机联动；
   - 通过 `cd frontend; npm run build` 0 错误 0 告警、全量 `pytest tests/ -v --tb=short` 全绿与代码卫生检查。

### 本卡严禁触碰（边界封控）
- 不修改 `core/db_models.py` 既定 12 表结构（直接复用 `SavedViewORM` 与 `AuditLogORM`）；
- 不递增 `backend/version.py`（保持 `0.1.0`）与 `frontend/package.json`（保持 `0.1.0`）；
- 暂不编写 `README.md`（留待 R10 封板）。

---

## 二、白名单文件清单

- `docs/cards/R07-AI自然语言驱动分析视图与常用视角保存.md`、`docs/cards/00-全量串行任务卡总览.md`、`HANDOVER.md`、`INTERFACE.md`
- `core/nl_view_service.py`
- `backend/schemas.py`、`backend/app.py`
- `frontend/src/**`
- `tests/test_r07_nl_view_and_saved_views.py`

---

## 三、实测验收记录

- 前端构建：`cd frontend; npm run build`（`vue-tsc --noEmit && vite build`）→ 0 错误、0 告警（6.80s）；
- 全量测试：`pytest tests/ -v --tb=short` → `31 passed, 0 failed, 0 skipped`（302.32s，新增覆盖 `ViewPatchSpec` 严格 Schema 与跨页/非法列名拦截、无 Key 确定性解析、品牌 `L→N` 合并、LLM 结构化自愈与费用计账、确定性与 LLM 双路径 `scope_supervisors` 硬防越权、常用视角 CRUD/跨用户删除 403 隔离/共享 RBAC 限制/北京时间 `+08:00` 及 24 表真机端到端视角联动）；
- 代码卫生与版本冻结：`APP_VERSION == "0.1.0"`、`frontend/package.json == "0.1.0"`、`core/db_models.py` 零变更、`BOM=0 CRLF=0 NO_NL=0 CORE_PRINTS=0`。
