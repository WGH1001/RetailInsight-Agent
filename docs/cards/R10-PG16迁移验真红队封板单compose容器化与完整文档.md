# R10 · PG16 迁移验真、红队/精度封板、单 docker-compose.yml 容器化与完整文档

> 阶段：发版封板（全量任务卡最终卡）
> 依赖：R07–R09（已于 `2532a04` 复核封卡）
> 状态：已完成
> 版本冻结约束：本卡保持 `APP_VERSION = "0.1.0"` 与 `frontend/package.json` `0.1.0` 冻结，待用户逐文件复核 R10 通过后再单独执行 `v1.0.0` 正式发版与离线包构建。

---

## 一、任务目标

1. **PostgreSQL 16 迁移脚本与 `tests_pg/` 双驱动全量回归**：
   - 新增 `scripts/migrate_sqlite_to_pg.py`：支持将本地 SQLite 全部 12 张既定表（`schema="retail"`）幂等、原子迁移至 PostgreSQL 16，自动同步 12 张表自增序列，并在迁移后自动校验 12 张表行数、核心金额 `Decimal` 精确合计、加密凭证（`upstream_connections`、`llm_runtime_config`）与快照清单/勾稽一致性；
   - 新增 `tests_pg/` 回归套件：当本机 PG16 测试库未就绪时清晰 `skip` 并给出启动命令；就绪时全量跑通 PG16 12 表建表与 `NUMERIC(18, scale)` 类型校验、24 表入库物化、四方 6 位小数零误差勾稽、运营负责人行级权限隔离、安全 AST 派生列与 SQLite → PG16 迁移验真。

2. **计算精度、防幻觉与防 PII 泄密红队封板测试（`tests/test_r10_redteam_and_sealing.py`）**：
   - 精度红线：四方核心销售 6 位小数零漂移、汇总行物理剥离、加权比率严禁算术平均、分母零返回 `None`；
   - 防幻觉红线：大模型编造数字 / 无效 `fact_id` 经 1 次定向修正成功修复或仍不过则强制降级确定性简报、零编造数字落盘与导出；
   - 安全与隐私红线：全站 API 响应与导出 `.xlsx`/`.md` 零 11 位明文手机号 PII、`SecretStr` 与 AES-256-GCM 密钥零明文回显、`STRICT_INNER_MODEL_ONLY=1` 公网端点 fail-closed 拦截、AST 派生公式全类注入拦截、运营负责人 `scope_supervisors` 行级越权全路由拦截（看板四页/单店/导出/简报/智能视角/常用视角/多月趋势/公式试算/规则门店列表）；
   - 迁移校验与部署编排静检（单 `docker-compose.yml`、固定版本 tag 无 `:latest`、PG 仅绑 `127.0.0.1`、禁 `8081`、`.env` 模板零行尾 `#` 注释、Shell 脚本纯 LF）。

3. **统一单个 `docker-compose.yml` 容器化编排与离线部署脚本**：
   - 仅编写单个 `docker-compose.yml`（绝不拆分 `docker-compose.prod.yml`）：
     - `postgres`（`postgres:16.8-alpine`，仅绑定 `127.0.0.1:${POSTGRES_PORT:-15435}:5432`，挂载 `./data/pgdata`）；
     - `app`（镜像固定 tag `retailinsight-app:0.1.0`，挂载 `./data/app-data` 与只读 `./config`，健康检查 `GET /health`）；
     - `nginx`（镜像固定 tag `retailinsight-nginx:0.1.0`，托管 `frontend/dist` 并反代 `/api/` 与 `/health`，映射 `${NGINX_HTTP_PORT:-8085}:80`）；
   - 配套 `deploy/Dockerfile.app`、`deploy/Dockerfile.nginx`、`deploy/nginx/nginx.conf`、`.dockerignore`、`deploy/.env.docker.example`、`deploy/ctl.sh`、`install.sh`、`scripts/bootstrap_admin.py`、`scripts/dev_env.ps1`（自动探测避让 `8085`/`15435` 冲突并强制跳过禁用端口 `80`/`8081`，写回 `.env` 与 `CORS_ALLOWED_ORIGINS`）及 `deploy/scripts/build_offline_bundle.ps1`（`DOCKER_DEFAULT_PLATFORM=linux/amd64` 打包 `dist/retailinsight-deploy-<版本>.tar.gz` 与 `SHA256SUMS`）。

4. **封板文档收口**：
   - 编写项目根目录 `README.md` 与 `docs/新服务器部署手册_内网Debian12.md`；
   - 同步更新 `.env.example`、`INTERFACE.md`、`HANDOVER.md` 与 `docs/cards/00-全量串行任务卡总览.md`。

---

## 二、改动白名单

- 允许修改：`backend/app.py`（仅兼容同时读取 `CORS_ALLOWED_ORIGINS` 与 `CORS_ALLOW_ORIGINS`）、`.env.example`、`.gitignore`（如需忽略 `dist/` 与 `backup_*.sql`）、`INTERFACE.md`、`HANDOVER.md`、`docs/cards/00-全量串行任务卡总览.md`。
- 允许新增：
  - `docs/cards/R10-PG16迁移验真红队封板单compose容器化与完整文档.md`
  - `scripts/migrate_sqlite_to_pg.py`、`scripts/bootstrap_admin.py`、`scripts/dev_env.ps1`
  - `tests_pg/__init__.py`、`tests_pg/conftest.py`、`tests_pg/test_pg16_full_regression.py`
  - `tests/test_r10_redteam_and_sealing.py`
  - `docker-compose.yml`、`.dockerignore`、`install.sh`
  - `deploy/Dockerfile.app`、`deploy/Dockerfile.nginx`、`deploy/nginx/nginx.conf`、`deploy/.env.docker.example`、`deploy/ctl.sh`、`deploy/scripts/build_offline_bundle.ps1`
  - `README.md`、`docs/新服务器部署手册_内网Debian12.md`
- 严禁修改：`core/db_models.py` 既定 12 表结构、`backend/version.py`（冻结 `0.1.0`）、`frontend/package.json`（冻结 `0.1.0`）；严禁新增 `docker-compose.prod.yml`；严禁提交任何含真实 PII 的原始 Excel 或真实 `.env`。

---

## 三、验收标准

1. `cd frontend; npm run build` 零错误零告警通过；
2. `docker compose config` 校验通过（有效三容器编排、固定 `:0.1.0` 镜像 tag、PG 仅绑 `127.0.0.1`、无 `:latest`、无 `8081`）；
3. `pytest tests/ -v --tb=short` 全量通过（含 R10 红队与精度封板套件）；
4. `pytest tests_pg/ -v --tb=short` 在 PG16 就绪时全绿，未就绪时清晰 `skip` 并给出完整启动命令；
5. 代码与配置卫生检查：`APP_VERSION=0.1.0`、`PKG_VERSION=0.1.0`、`BOM=0`、`CRLF=0`（含全部 `.sh`/`.ps1`/`.yml`）、`CORE_PRINTS=0`、`.env.example` 与 `deploy/.env.docker.example` `INLINE_COMMENTS=[]`、`git diff --check` 零问题。
