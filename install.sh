#!/usr/bin/env bash
# ==============================================================================
# RetailInsight-Agent（零售经营数据分析智能体）Linux 服务器一键安装脚本
#
# 支持两种目录（统一单 docker-compose.yml + .env）：
#   1) 离线部署包（根目录含 *.tar 与 SHA256SUMS）：核验校验和并 docker load 后启动；
#   2) 源码仓库（根目录无离线镜像包）：docker compose up -d --build 启动。
#
# 首次运行自动完成：
#   - 基于 deploy/.env.docker.example（或 .env.example）生成 .env；
#   - 自动将入口端口 NGINX_HTTP_PORT 设为 80（可通过 --port 调整，严禁 8081）；
#   - 生成高熵随机 POSTGRES_PASSWORD、VAULT_MASTER_KEY、JWT_SECRET_KEY、PII_HASH_SALT；
#   - 缺失或不足 8 位时生成 16 位随机 BOOTSTRAP_ADMIN_PASSWORD 并写回 .env；
#   - 按本机 IP 自动写入 CORS_ALLOWED_ORIGINS，权限收紧为 chmod 600 .env；
#   - 仅对 data/app-data 执行 chown -R 10001:10001（绝不触碰 data/pgdata uid 70 权限）；
#   - 启动 postgres + app + nginx，等待 /health 200 并幂等初始化管理员账号。
#
# 用法（Debian 12 root 下直接执行，无需 sudo）：
#   ./install.sh                    # 默认 Web 入口 80
#   ./install.sh --port 8090        # 80 被占用时指定端口（严禁 8081）
#   ./install.sh --reset-password   # 按 .env 的 BOOTSTRAP_ADMIN_PASSWORD 重置管理员口令
#   ./install.sh --prepare-only     # 仅生成与校验 .env，不加载镜像、不启动容器
#   ./install.sh --skip-checksum    # 仅替换了 install.sh 时跳过 SHA256SUMS 校验
#   ./install.sh --skip-load        # 已加载过镜像时跳过 docker load
# ==============================================================================
set -euo pipefail
cd "$(dirname "$0")"

APP_VERSION="0.1.0"

PORT="80"
PORT_SET=0
RESET_PW=0
PREPARE_ONLY=0
SKIP_CHECKSUM=0
SKIP_LOAD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="${2:?--port 需要端口号}"; PORT_SET=1; shift 2 ;;
    --port=*) PORT="${1#--port=}"; PORT_SET=1; shift ;;
    --reset-password) RESET_PW=1; shift ;;
    --prepare-only) PREPARE_ONLY=1; shift ;;
    --skip-checksum) SKIP_CHECKSUM=1; shift ;;
    --skip-load) SKIP_LOAD=1; shift ;;
    -h|--help)
      echo "用法: ./install.sh [--port <端口>] [--reset-password] [--prepare-only] [--skip-checksum] [--skip-load]"
      exit 0
      ;;
    *) echo "[X] 未知参数: $1（支持 --port / --reset-password / --prepare-only / --skip-checksum / --skip-load）"; exit 1 ;;
  esac
done

case "$PORT" in
  *[!0-9]*|"") echo "[X] --port 必须为合法整数端口号"; exit 1 ;;
esac
if [ "$PORT" = "8081" ]; then
  echo "[X] 端口 8081 为全局禁用端口（VMware NAT），严禁分配。"
  exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
  echo "[X] 请使用 root 账号直接执行 ./install.sh，以便设置 data/app-data/ 权限（uid 10001）。"
  exit 1
fi
command -v docker >/dev/null 2>&1 || { echo "[X] 未检测到 docker，请先安装 Docker Engine >= 24"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "[X] 未检测到 docker compose 插件"; exit 1; }
command -v openssl >/dev/null 2>&1 || { echo "[X] 未检测到 openssl，无法生成随机密钥"; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "[X] 未检测到 curl，无法执行健康探针"; exit 1; }

OFFLINE=0
if compgen -G "*.tar" >/dev/null 2>&1; then
  OFFLINE=1
fi

get_env() {
  awk -F= -v key="$1" '
    $1 == key {
      sub(/^[^=]*=/, "", $0)
      if (length($0) > 0) v = $0
    }
    END { print v }
  ' .env 2>/dev/null || true
}

set_env() {
  local key="$1"
  local val="$2"
  if grep -q "^${key}=" .env; then
    sed -i "s|^${key}=.*|${key}=${val}|" .env
  else
    echo "${key}=${val}" >> .env
  fi
}

strip_quotes() {
  local v="$1"
  v="${v%\"}"; v="${v#\"}"
  v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}

SERVER_IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"

echo "[1/6] 准备 .env..."
if [ ! -f .env ]; then
  if [ -f deploy/.env.docker.example ]; then
    cp deploy/.env.docker.example .env
  elif [ -f .env.example ]; then
    cp .env.example .env
  else
    echo "[X] 未找到环境变量模板（deploy/.env.docker.example 或 .env.example）"
    exit 1
  fi

  DB_PW="$(openssl rand -hex 24)"
  VAULT_KEY="$(openssl rand -hex 32)"
  JWT_KEY="$(openssl rand -hex 32)"
  PII_SALT="$(openssl rand -hex 24)"

  set_env COMPOSE_PROJECT_NAME "retailinsight"
  set_env MODEL_ENV "prod"
  set_env STRICT_INNER_MODEL_ONLY "true"
  set_env POSTGRES_PASSWORD "$DB_PW"
  set_env VAULT_MASTER_KEY "$VAULT_KEY"
  set_env JWT_SECRET_KEY "$JWT_KEY"
  set_env PII_HASH_SALT "$PII_SALT"
  set_env NGINX_HTTP_PORT "$PORT"

  if [ -n "${SERVER_IP}" ]; then
    if [ "$PORT" = "80" ]; then
      ORIGIN="http://${SERVER_IP}"
    else
      ORIGIN="http://${SERVER_IP}:${PORT}"
    fi
    set_env CORS_ALLOWED_ORIGINS "$ORIGIN"
  fi
  chmod 600 .env
  echo "      已生成 .env（入口端口=${PORT}，数据库口令与全部加密密钥已随机生成）。"
else
  echo "      检测到已有 .env，沿用现有配置。"
  if [ "$PORT_SET" -eq 1 ]; then
    set_env NGINX_HTTP_PORT "$PORT"
    if [ -n "${SERVER_IP}" ]; then
      if [ "$PORT" = "80" ]; then
        set_env CORS_ALLOWED_ORIGINS "http://${SERVER_IP}"
      else
        set_env CORS_ALLOWED_ORIGINS "http://${SERVER_IP}:${PORT}"
      fi
    fi
    echo "      已按 --port 更新 NGINX_HTTP_PORT=${PORT} 与 CORS_ALLOWED_ORIGINS。"
  fi
fi

INIT_USER="$(strip_quotes "$(get_env BOOTSTRAP_ADMIN_USERNAME)")"
INIT_USER="${INIT_USER:-admin}"
INIT_PW="$(strip_quotes "$(get_env BOOTSTRAP_ADMIN_PASSWORD)")"
if [ "${#INIT_PW}" -lt 8 ]; then
  INIT_PW="$(openssl rand -hex 8)"
  set_env BOOTSTRAP_ADMIN_PASSWORD "$INIT_PW"
  echo "      BOOTSTRAP_ADMIN_PASSWORD 缺失或不足 8 位，已生成 16 位强口令并写入 .env。"
fi

echo "[2/6] 检查必填密钥、端口与上传护栏..."
for key in POSTGRES_PASSWORD VAULT_MASTER_KEY JWT_SECRET_KEY PII_HASH_SALT; do
  val="$(strip_quotes "$(get_env "$key")")"
  [ -n "$val" ] || { echo "[X] .env 缺少必填安全项 ${key}"; exit 1; }
done

EFF_PORT="$(strip_quotes "$(get_env NGINX_HTTP_PORT)")"
EFF_PORT="${EFF_PORT:-80}"
if [ "$EFF_PORT" = "8081" ]; then
  echo "[X] .env 中 NGINX_HTTP_PORT 严禁使用全局禁用端口 8081"
  exit 1
fi

POSTGRES_PASSWORD_VAL="$(strip_quotes "$(get_env POSTGRES_PASSWORD)")"
case "$POSTGRES_PASSWORD_VAL" in
  *@*|*#*|*/*|*\?*|*:*|*" "*|*"	"*)
    echo "[X] POSTGRES_PASSWORD 严禁包含 @、#、/、?、: 或空白字符，请使用 hex/URL-safe Base64"; exit 1 ;;
esac

VAULT_KEY_VAL="$(strip_quotes "$(get_env VAULT_MASTER_KEY)")"
case "${#VAULT_KEY_VAL}" in
  43|44|64) ;;
  *) echo "[X] VAULT_MASTER_KEY 必须为 43/44 位 URL-safe Base64 或 64 位 Hex（32 字节）"; exit 1 ;;
esac

MAX_ZIP_MB="$(strip_quotes "$(get_env MAX_ZIP_UNCOMPRESSED_MB)")"
MAX_ZIP_MB="${MAX_ZIP_MB:-256}"
NGINX_BODY_MB="$(strip_quotes "$(get_env NGINX_CLIENT_MAX_BODY_MB)")"
NGINX_BODY_MB="${NGINX_BODY_MB:-260}"
case "$MAX_ZIP_MB$NGINX_BODY_MB" in
  *[!0-9]*) echo "[X] MAX_ZIP_UNCOMPRESSED_MB / NGINX_CLIENT_MAX_BODY_MB 必须为整数"; exit 1 ;;
esac
if [ "$NGINX_BODY_MB" -lt "$MAX_ZIP_MB" ]; then
  echo "[X] NGINX_CLIENT_MAX_BODY_MB (${NGINX_BODY_MB}) 不得小于 MAX_ZIP_UNCOMPRESSED_MB (${MAX_ZIP_MB})"
  exit 1
fi

if [ "$PREPARE_ONLY" -eq 1 ]; then
  echo "[2/6] --prepare-only：已完成 .env 生成与安全校验，未加载镜像、未启动容器。"
  exit 0
fi

echo "[3/6] 准备绑定持久化目录..."
mkdir -p data/pgdata data/app-data/snapshots
# 仅对 data/app-data 设置应用非 root uid 10001；严禁对 data/pgdata 执行 chown 10001（避免破坏 postgres uid 70）
chown -R 10001:10001 data/app-data 2>/dev/null || true

echo "[4/6] 加载与启动容器（单 docker-compose.yml）..."
if [ "$OFFLINE" -eq 1 ]; then
  if [ "$SKIP_CHECKSUM" -eq 0 ]; then
    [ -f SHA256SUMS ] || { echo "[X] 缺少 SHA256SUMS（如仅替换了 install.sh，可加 --skip-checksum）"; exit 1; }
    sha256sum -c SHA256SUMS
  else
    echo "      已跳过 SHA256SUMS 校验（--skip-checksum）。"
  fi
  if [ "$SKIP_LOAD" -eq 0 ]; then
    for img in *.tar; do
      [ -e "$img" ] || continue
      echo "      -> docker load -i $img"
      docker load -i "$img"
    done
  else
    echo "      已跳过镜像加载（--skip-load）。"
  fi
  docker compose up -d --no-build
else
  echo "      源码模式：执行 docker compose up -d --build（首次构建镜像耗时较长）。"
  docker compose up -d --build
fi

echo "[5/6] 等待 /health 返回 200（最多 180 秒）..."
READY=0
HEALTH_BODY=""
for _ in $(seq 1 60); do
  if HEALTH_BODY="$(curl -fsS "http://127.0.0.1:${EFF_PORT}/health" 2>/dev/null)"; then
    READY=1
    break
  fi
  sleep 3
done
if [ "$READY" -ne 1 ]; then
  echo "[X] 健康探针超时，请排查：docker compose ps && docker compose logs --tail=120 app nginx postgres"
  exit 1
fi
HEALTH_VER="$(printf '%s' "$HEALTH_BODY" | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"
HEALTH_DIALECT="$(printf '%s' "$HEALTH_BODY" | sed -n 's/.*"db_dialect"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"
echo "      /health 探针通过：version=${HEALTH_VER:-unknown}（期望 ${APP_VERSION}），db_dialect=${HEALTH_DIALECT:-unknown}"
if [ -n "$HEALTH_VER" ] && [ "$HEALTH_VER" != "$APP_VERSION" ]; then
  echo "      [!] 警告：运行中版本（${HEALTH_VER}）与安装脚本版本（${APP_VERSION}）不一致，请检查已加载镜像与 docker-compose.yml。"
fi

echo "[6/6] 幂等初始化管理员账号..."
BOOT_ARGS=()
if [ "$RESET_PW" -eq 1 ]; then
  BOOT_ARGS+=(--reset)
fi
BOOT_OUT="$(docker compose exec -T \
  -e BOOTSTRAP_ADMIN_USERNAME="$INIT_USER" \
  -e BOOTSTRAP_ADMIN_PASSWORD="$INIT_PW" \
  app python scripts/bootstrap_admin.py "${BOOT_ARGS[@]}" 2>&1)" || {
    echo "$BOOT_OUT"
    echo "[X] 管理员账号初始化失败，请检查上方输出。"
    exit 1
  }
echo "      $BOOT_OUT"

SHOW_HOST="${SERVER_IP:-<服务器IP>}"
if [ "$EFF_PORT" = "80" ]; then
  URL="http://${SHOW_HOST}"
else
  URL="http://${SHOW_HOST}:${EFF_PORT}"
fi

echo ""
echo "============================================================"
echo "  RetailInsight-Agent V${APP_VERSION} 部署完成"
echo "  运行版本: ${HEALTH_VER:-unknown}（期望 ${APP_VERSION}，数据库: ${HEALTH_DIALECT:-unknown}）"
echo "  访问地址: ${URL}"
echo "  管理员账号: ${INIT_USER}"
if echo "$BOOT_OUT" | grep -qE '^(created|reset) '; then
  echo "  初始密码: ${INIT_PW}（请登录后妥善保管或及时修改）"
else
  echo "  管理员账号已存在，密码保持原值；如需按 .env 重置口令请执行："
  echo "    ./install.sh --reset-password --skip-checksum --skip-load"
fi
echo "  日常运维: ./ctl.sh status | health | logs | restart | recreate | backup"
echo "============================================================"
