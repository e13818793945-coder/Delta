#!/usr/bin/env bash
# 陪跑作战平台 · Ubuntu 22.04 LTS 一键安装
#
# 用法：sudo bash deploy/install-ubuntu.sh
# 幂等：可重复执行，已装的组件会跳过。
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[×]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 sudo 运行"

log "安装 Docker 与 Compose 插件"
if ! command -v docker >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y -qq ca-certificates curl gnupg
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin
else
  log "Docker 已安装，跳过"
fi

log "校验 .env"
if [ ! -f .env ]; then
  cp .env.example .env
  SECRET=$(openssl rand -hex 32)
  PGPASS=$(openssl rand -hex 16)
  sed -i "s|^SECRET_KEY=.*|SECRET_KEY=${SECRET}|" .env
  {
    echo ""
    echo "# 由安装脚本生成"
    echo "POSTGRES_USER=peipao"
    echo "POSTGRES_PASSWORD=${PGPASS}"
    echo "POSTGRES_DB=peipao"
  } >> .env
  log "已生成 .env，SECRET_KEY 与数据库密码为随机值"
else
  grep -q '^SECRET_KEY=change-me' .env && die ".env 里的 SECRET_KEY 还是默认值，请先改掉"
  grep -q '^POSTGRES_PASSWORD=' .env || die ".env 缺少 POSTGRES_PASSWORD"
  log ".env 校验通过"
fi

log "校验期次日期"
grep -q '^COHORT_START=' .env || warn "未设置 COHORT_START，将用默认值 2026-09-15"

log "构建并启动"
docker compose up -d --build

log "等待应用就绪"
for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1/healthz >/dev/null 2>&1; then
    log "应用已就绪"
    break
  fi
  [ "$i" -eq 60 ] && die "启动超时，请看 docker compose logs app"
  sleep 2
done

log "初始化基础数据（管理员、3 场培训、3 场沙龙、90 天日历）"
docker compose exec -T app python -m scripts.seed

cat <<'TIP'

──────────────────────────────────────────────
安装完成。

访问        http://<服务器IP>/
管理员      admin / admin@2026   ← 请立即登录后修改密码

下一步
  1. 管理 → 数据导入 → 上传入营名单与孤儿单台账
  2. 开营当天为每位学员采集基线快照（事后无法补录）
  3. 域名备案下来后，编辑 deploy/nginx.conf 启用 443 段并放置证书
  4. 短信签名报备通过后，在 .env 中把 SMS_PROVIDER 从 console 改为真实通道

常用命令
  docker compose logs -f app        查看日志
  docker compose restart app        重启应用
  bash deploy/backup.sh             备份数据库
──────────────────────────────────────────────
TIP
