#!/usr/bin/env bash
# 每日备份（A-13，《部署与运维方案》§11 / §11.1）。宝塔计划任务每天 05:00 执行：
#   bash /www/wwwroot/geo/scripts/backup.sh
#
# - 用 age 公钥加密：服务器上只有公钥（BACKUP_AGE_RECIPIENT），私钥离线保存
# - 用 ossutil 上传到备份专用 bucket：ossutil 配置的是只能 PutObject 的备份子账号，
#   与应用的 OSS 凭证分开；bucket 开启 WORM 30 天 + 生命周期过期，本脚本不删远端任何东西
# - 数据库与配置（.env、Nginx）分别加密上传；成功后删除本地文件
# - 外部心跳：开始 / 成功 / 失败分别报到 HEARTBEAT_URL_BACKUP（A-15）
# - 跑完写一条备份记录（record-backup，H-17）：成功带文件名与大小，失败带出错的步骤并触发告警；
#   写记录失败不影响备份本身，外部心跳仍是兜底
set -euo pipefail   # ⚠️ 必须有 pipefail：否则 pg_dump 失败、age 成功，半截备份会被当成功

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# 与应用读 .env（python-dotenv）一致：值后面「空白 + #」起是注释，去掉首尾空白与成对引号
env_get() {
  [ -f "$ROOT/.env" ] || return 0
  grep -E "^$1=" "$ROOT/.env" | tail -1 | cut -d= -f2- \
    | sed -E 's/[[:space:]]+#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//; s/^"(.*)"$/\1/; s/^'"'"'(.*)'"'"'$/\1/' || true
}

BACKUP_AGE_RECIPIENT="${BACKUP_AGE_RECIPIENT:-$(env_get BACKUP_AGE_RECIPIENT)}"
BACKUP_OSS_BUCKET="${BACKUP_OSS_BUCKET:-$(env_get BACKUP_OSS_BUCKET)}"
HEARTBEAT_URL_BACKUP="${HEARTBEAT_URL_BACKUP:-$(env_get HEARTBEAT_URL_BACKUP)}"
BACKUP_DIR="${BACKUP_DIR:-/www/backup}"
PG_CONTAINER="${PG_CONTAINER:-geo-pg}"
PY="${PY:-$ROOT/venv/bin/python}"
CONFIG_PATHS="${CONFIG_PATHS:-$ROOT/.env /www/geo-data/.env /www/geo-data/docker-compose.yml /www/server/panel/vhost/nginx}"

: "${BACKUP_AGE_RECIPIENT:?缺少 BACKUP_AGE_RECIPIENT（备份公钥，age1 开头）}"
: "${BACKUP_OSS_BUCKET:?缺少 BACKUP_OSS_BUCKET（备份专用 bucket 名）}"

heartbeat() {  # 心跳失败只影响心跳本身，绝不影响备份
  [ -n "$HEARTBEAT_URL_BACKUP" ] || return 0
  curl -fsS -m 5 -X POST "${HEARTBEAT_URL_BACKUP%/}$1" >/dev/null 2>&1 || true
}
record() {  # 写备份记录失败只影响记录本身，绝不影响备份
  (cd "$ROOT" && "$PY" -m app.cli record-backup --started-at "$started" "$@") >/dev/null 2>&1 || true
}
started="$(date --iso-8601=seconds)"
step="准备"
trap 'heartbeat /fail; record --status failed --step "$step"; rm -f "${tmp_files[@]:-}"' ERR
tmp_files=()

heartbeat /start
mkdir -p "$BACKUP_DIR"
stamp="$(date +%F)"

# ① 数据库：先写 .partial，完整写完才改名，避免半截文件被当成备份
step="导出并加密数据库"
db_out="$BACKUP_DIR/geo_${stamp}.dump.age"
tmp_files+=("$db_out.partial")
docker exec "$PG_CONTAINER" pg_dump -U postgres -Fc geo | age -r "$BACKUP_AGE_RECIPIENT" > "$db_out.partial"
mv "$db_out.partial" "$db_out"

db_size="$(stat -c %s "$db_out")"

# ② 配置文件：里面全是密钥，同样加密
step="打包并加密配置"
cfg_out="$BACKUP_DIR/geo_config_${stamp}.tar.gz.age"
tmp_files+=("$cfg_out.partial")
existing=()
for p in $CONFIG_PATHS; do [ -e "$p" ] && existing+=("$p"); done
if [ "${#existing[@]}" -gt 0 ]; then
  tar czf - "${existing[@]}" 2>/dev/null | age -r "$BACKUP_AGE_RECIPIENT" > "$cfg_out.partial"
  mv "$cfg_out.partial" "$cfg_out"
fi

# ③ 上传；成功后删除本地文件（远端的保留与过期由 bucket 的 WORM 与生命周期规则负责）
step="上传到 OSS"
for f in "$db_out" "$cfg_out"; do
  [ -f "$f" ] || continue
  ossutil cp "$f" "oss://${BACKUP_OSS_BUCKET}/geo/$(basename "$f")"
  rm -f "$f"
done

record --status succeeded --file "$(basename "$db_out")" --size "$db_size"
heartbeat ""
echo "备份完成：geo_${stamp}（已加密并上传到 oss://${BACKUP_OSS_BUCKET}/geo/）"
