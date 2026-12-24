# R02 · 跨机对接 WebOperon 拉数、手工上传与版本快照服务

- **状态**：已完成
- **阶段**：一期 MVP
- **前置依赖**：R01（已验收封卡 `e9b2e23`）

---

## 一、本卡目标与边界

### 本卡必须完成
1. **凭证加密原语（`core/crypto.py`）**：
   - 使用 `AES-256-GCM`（每记录独立 12 字节随机 nonce + 固定 AAD）静态加密上游 WebOperon 服务账号密码；
   - 支持 32 字节 Base64/Hex 主密钥解析与安全随机密钥生成；API 与日志零明文回显。
2. **WebOperon V1.1.0（24 表）跨机 HTTP 客户端（`core/weboperon_client.py`）**：
   - 完整对接 WebOperon W35 / W35.4 / W35.5 / W35.8 契约：`POST /api/v1/auth/login`（Bearer JWT 认证）、`GET /api/v1/bulk-collect/latest`、`GET /api/v1/bulk-collect/jobs`、`GET /api/v1/bulk-collect/jobs/{job_id}`、`GET /api/v1/bulk-collect/jobs/{job_id}/manifest`、`GET /api/v1/bulk-collect/jobs/{job_id}/archive.zip`、`GET /api/v1/bulk-collect/jobs/{job_id}/files/{report_key}`；
   - 支持流式 ZIP 拉取解压、Zip Bomb 与路径穿越/符号链接拦截、逐文件 `sha256` 强校验；
   - 若 ZIP 缺失某文件或某文件 `sha256` 异常，自动降级调用单文件 `/files/{report_key}` 补拉并复核 `sha256`；仍不匹配则 fail-closed 抛出 `IntegrityMismatchError` 拒收。
3. **不可变版本快照服务（`core/snapshot_service.py`）**：
   - 原始文件落盘于 `<snapshots_dir>/<version_id>/raw/` 后只读保护永不改写；
   - **上游同步幂等去重**：同 `upstream_job_id` 且 24 表 `sha256` 清单一致且版本已 `ready` 时幂等复用，不重复落盘；
   - **手工上传兜底**：支持整包 ZIP（自动识别内置 `manifest.json` 或按文件名规则匹配 `report_key`）及单表/多表 `.xlsx`/`.xls` 上传（支持显式传 `report_keys` 或自动按中文文件名推断）；
   - **同步解析与四方勾稽**：入库即调用 R01 `parse_report_file` + `verify_batch_reconciliation`，将 24 份文件状态、行数与四方勾稽结果持久化至 `dataset_versions` 与 `dataset_files`；
   - **版本生命周期**：列表、详情、切换激活（原历史版本完整保留）、删除非激活版本（拒绝删除当前激活版本返回冲突）、安全下载只读原件。
4. **认证、三角色 RBAC 与 REST 接口（`backend/auth.py`、`backend/schemas.py`、`backend/app.py`）**：
   - `scrypt` 密码哈希 + HMAC-SHA256 JWT + 三角色（`ADMIN` / `ANALYST` / `VIEWER`）权限矩阵 + 操作审计日志；
   - `GET /health`（含 `SELECT 1` 数据库探针与 `version = APP_VERSION`）；
   - 上游连接配置（仅 `ADMIN`）、WebOperon 探测/拉取（`ADMIN`/`ANALYST`）、手动 ZIP/文件上传（`ADMIN`/`ANALYST`）、版本查询/下载（全角色）、版本激活/删除（`ADMIN`/`ANALYST`）。
5. **双轨自动化测试**：
   - `tests/test_r02_weboperon_and_snapshots.py`：`httpx.MockTransport` 全流程仿真（登录、`/latest`、`/manifest`、`/archive.zip`、缺件降级单文件补拉、SHA-256 篡改拒收、幂等去重、手工 ZIP/单表上传、不可变原件与版本切换、RBAC 401/403/409）；
   - `tests/test_r02_live_snapshot_ingest.py`：用真实 24 份本地只读文件驱动 Mock WebOperon 拉取与手工 ZIP 上传端到端入库验真（24/24 `parse_status == "ok"`、`1757.377213` 万四方勾稽全通过）。

### 本卡严禁触碰（边界封控）
- 不实现 4 页看板指标聚合/筛选 API（留 R03）；
- 不写 `frontend/` Vue 代码（留 R04）；
- 不接入大模型调用（留 R06）；
- 不递增 `backend/version.py` 版本号（保持 `0.1.0`）；不改动 R01 已锁定的 12 张 ORM 表结构。

---

## 二、白名单文件清单

- `docs/cards/R02-跨机对接WebOperon拉数手工上传与版本快照服务.md`、`docs/cards/00-全量串行任务卡总览.md`、`HANDOVER.md`、`INTERFACE.md`
- `core/crypto.py`、`core/weboperon_client.py`、`core/snapshot_service.py`
- `backend/auth.py`、`backend/schemas.py`、`backend/app.py`
- `tests/test_r02_weboperon_and_snapshots.py`、`tests/test_r02_live_snapshot_ingest.py`

---

## 三、验收标准（机检门禁）

1. `.venv/Scripts/python.exe -m pytest tests/ -v --tb=short` 全绿（含 R01 全部 9 项 + R02 合成与真机 24 表快照入库全部通过，0 failed, 0 skipped）；
2. 代码卫生：`BOM=0`、`CRLF=0`、`NO_NL=0`、`CORE_PRINTS=0`；
3. `APP_VERSION == "0.1.0"` 未变动；仓库内无任何含 PII 原始 Excel；`git status -s` 严格落在 R02 白名单内。

---

## 四、实测验收记录（2026-12-24）

- **全量回归测试**：`pytest tests/ -v --tb=short` → **`14 passed, 0 failed, 0 skipped`**（144.78s，其中 R01 9 项 + R02 合成 4 项 + R02 真机 24 表端到端拉取与手工 ZIP 上传 1 项全部通过）。
- **真机 24 表快照入库核验**：
  - Mock WebOperon 拉取批次 `bc_20261224114904_2a0238`：24/24 `parse_status == "ok"`，`reconciliation.all_passed == True`，四方总销售 `1757.377213` 万元零误差；重复同步命中 `idempotent_reused == True`；
  - 手动 ZIP 上传 24 份真机文件：24/24 解析通过、四方勾稽通过、支持历史版本激活切换与非激活版本安全删除（拒绝删除当前激活版本返回 HTTP 409）；
  - 原始落盘文件均置只读保护，原件下载接口与原始字节 100% 一致。
- **代码卫生与边界门禁**：本项目源码/文档 `BOM=0`、`CRLF=0`、`NO_NL=0`、`CORE_PRINTS=0`；`APP_VERSION == "0.1.0"`；无任何真机 PII Excel 落盘至仓库；`git status -s` 100% 落在 R02 白名单内。
