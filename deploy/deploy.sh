#!/usr/bin/env bash
# 部署新版本（《运维手册》§4.1，《开发执行方案》§6 M7 第 3 批）。在服务器上、项目目录里执行：
#
#   bash deploy/deploy.sh                  # 部署上游分支的最新提交
#   bash deploy/deploy.sh --dry-run        # 只拉取，列出将部署的提交、新迁移与依赖变化，不改任何东西
#   bash deploy/deploy.sh --allow-running  # 有排队 / 运行中的后台任务也部署（Worker 重启后它们会重跑）
#
# ① 检查（同时只能一个部署、工作区干净、没有后台任务、拿到全部计划任务的锁）→ ② 备份 → ③ 拉代码、装依赖
# → ④ 越权测试（临时 PostgreSQL 容器）→ ⑤ 前端构建到 web/dist.new → ⑥ 迁移
# → ⑦ 导入 prompt、替换前端、重启、健康检查、等 Worker、preflight
#
# 迁移之前（含迁移本身）任何一步失败：代码退回原提交、按原来的锁定重装依赖、删掉新构建的前端，不重启——
# 旧版本照常服务。迁移之后的失败不自动回退（库已是新结构），停下并打印回退步骤。
# 全程输出同时追加到 logs/deploy.log。下面这些都可以用环境变量改（模拟环境、换进程管理方式时用）。
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$ROOT/venv/bin/python}"
PG_CONTAINER="${PG_CONTAINER:-geo-pg}"
PG_DB="${PG_DB:-geo}"
BACKUP_DIR="${BACKUP_DIR:-/www/backup}"
RESTART_CMD="${RESTART_CMD:-supervisorctl restart geo-api geo-worker}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8000/api/health}"
IDOR_CONTAINER="${IDOR_CONTAINER:-geo-pg-idor}"
IDOR_PORT="${IDOR_PORT:-55433}"
LOCK_WAIT="${LOCK_WAIT:-600}"        # 计划任务正在跑时最多等它这么多秒
WAIT_SECONDS="${WAIT_SECONDS:-60}"   # 临时库就绪、健康检查、Worker 应答各自最多等这么多秒
DEPLOY_LOCK="${DEPLOY_LOCK:-/tmp/geo_deploy.lock}"

DRY_RUN=0
ALLOW_RUNNING=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --allow-running) ALLOW_RUNNING=1 ;;
    *) echo "不认识的参数：$arg" >&2; exit 2 ;;
  esac
done

STEP="准备"
PHASE="check"       # check：还没改任何东西；changed：代码或依赖已变；migrated：迁移已执行；restarted：已重启
OLD_SHA=""
NEW_SHA=""
OLD_REV=""
DUMP=""
IDOR_STARTED=0
CLOSE_LOCKS=""      # 重启命令执行时关掉锁文件描述符，免得被拉起的进程继承、一直占着计划任务的锁

step() {
  STEP="$1"
  printf '\n== %s %s\n' "$(date '+%F %T')" "$1"
}

die() {  # 打印原因后让 ERR 陷阱接手（按阶段决定退回与否）
  echo "$*"
  false
}

wait_for() {  # wait_for 说明 命令...：每 2 秒试一次，最多 WAIT_SECONDS 秒
  local what="$1" deadline=$((SECONDS + WAIT_SECONDS))
  shift
  until "$@" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$deadline" ] || die "  等了 ${WAIT_SECONDS} 秒，${what}仍未就绪"
    sleep 2
  done
}

rollback() {
  echo "  退回 ${OLD_SHA:0:7}：代码、依赖、新构建的前端；不重启，旧版本照常服务"
  git reset --hard --quiet "$OLD_SHA"
  "$PY" -m pip install --quiet --disable-pip-version-check -r requirements-dev.txt \
    || echo "  ⚠ 重装原来的依赖失败：手动执行 $PY -m pip install -r requirements-dev.txt"
  rm -rf web/dist.new
}

after_migrate_help() {
  echo "  迁移已执行，没有自动回退（库已是新结构，旧代码不一定能跑）。先看上面的报错能否就地修好；要回退："
  echo "    1. $PY -m alembic downgrade ${OLD_REV:-<部署前的版本>}（分区结构的变更不可逆，见《运维手册》§4.2）"
  echo "    2. git reset --hard $OLD_SHA && $PY -m pip install -r requirements-dev.txt"
  echo "    3. cd web && npm ci && npm run build && cd ..（前端退回旧版本）"
  echo "    4. $RESTART_CMD"
  echo "    或从部署前的备份恢复：$DUMP（pg_restore，见《运维手册》§4.2）"
}

on_error() {
  local code=$?
  trap - ERR
  echo
  echo "✗ 失败于「$STEP」（退出码 $code）"
  [ -n "$DUMP" ] && rm -f "$DUMP.partial"
  case "$PHASE" in
    check) echo "  还没改任何东西，旧版本照常服务" ;;
    changed) rollback ;;
    migrated) after_migrate_help ;;
    restarted) echo "  新版本已上线并重启，失败的是上线后的检查：按上面的输出处理，处理完重跑 python -m app.cli preflight" ;;
  esac
  exit "$code"
}

cleanup() {
  if [ "$IDOR_STARTED" = 1 ]; then
    docker rm -f "$IDOR_CONTAINER" >/dev/null 2>&1 || true
  fi
}

swap_frontend() {
  # 旧版本的静态文件拷进新目录：部署时开着页面的人，懒加载的旧文件仍取得到；超过 14 天的旧文件这时清掉
  local f
  if [ -d web/dist/assets ] && [ -d web/dist.new/assets ]; then
    for f in web/dist/assets/*; do
      [ -e "web/dist.new/assets/${f##*/}" ] || cp -p "$f" web/dist.new/assets/
    done
    find web/dist.new/assets -type f -mtime +14 -delete
  fi
  rm -rf web/dist.old
  if [ -d web/dist ]; then
    mv web/dist web/dist.old
  fi
  mv web/dist.new web/dist
  rm -rf web/dist.old
}

main() {
  cd "$ROOT"
  trap on_error ERR
  trap cleanup EXIT
  echo "部署开始：$(date '+%F %T')，$(whoami)@$(hostname)"

  step "① 检查"
  exec 9>>"$DEPLOY_LOCK"
  flock -n 9 || die "另一个部署正在进行（$DEPLOY_LOCK）"
  [ -x "$PY" ] || die "找不到 Python 解释器 $PY（虚拟环境没建？见《运维手册》首次部署）"
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    git status --short --untracked-files=no
    die "工作区有未提交的改动（服务器上不应该改代码）"
  fi
  OLD_SHA="$(git rev-parse HEAD)"
  git fetch --quiet
  local upstream
  upstream="$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}')"
  NEW_SHA="$(git rev-parse "$upstream")"
  git merge-base --is-ancestor HEAD "$upstream" || die "当前提交不在 $upstream 的历史上：只能快进部署，不处理分叉"
  echo "  ${OLD_SHA:0:7} → $upstream ${NEW_SHA:0:7}"
  if [ "$OLD_SHA" = "$NEW_SHA" ]; then
    echo "  没有新提交：照常重新部署一遍"
  else
    git log --oneline "HEAD..$upstream" | sed 's/^/    /'
  fi

  local running
  running="$(docker exec "$PG_CONTAINER" psql -U postgres -d "$PG_DB" -tAc \
    "SELECT count(*) FROM async_job WHERE status IN ('queued', 'running')")"
  if [ "$running" != "0" ]; then
    docker exec "$PG_CONTAINER" psql -U postgres -d "$PG_DB" -tAc \
      "SELECT '    ' || job_type || ' #' || id || ' ' || status || ' ' || to_char(created_at, 'MM-DD HH24:MI') \
       FROM async_job WHERE status IN ('queued', 'running') ORDER BY id"
    if [ "$ALLOW_RUNNING" = 1 ] || [ "$DRY_RUN" = 1 ]; then
      echo "  有 $running 个后台任务排队或运行中（Worker 重启后它们会重跑）"
    else
      die "有 $running 个后台任务排队或运行中（导出、删除、报告等）：等它们跑完再部署，或加 --allow-running"
    fi
  fi

  if [ "$DRY_RUN" = 1 ]; then
    echo "  新迁移："
    git diff --name-only --diff-filter=A HEAD "$upstream" -- migrations/versions | sed 's/^/    /'
    echo "  依赖变化："
    git diff --stat HEAD "$upstream" -- requirements.txt requirements-dev.txt constraints.txt web/package-lock.json \
      | sed 's/^/    /'
    echo "（--dry-run：没有改任何东西）"
    return 0
  fi

  local locks lock fd n=0
  locks="$("$PY" -c 'from app.core.schedule import SCHEDULE; print("\n".join(j.lock_file for j in SCHEDULE))')"
  while IFS= read -r lock; do
    [ -n "$lock" ] || continue
    exec {fd}>>"$lock"
    flock -w "$LOCK_WAIT" "$fd" || die "计划任务（$lock）跑了 ${LOCK_WAIT} 秒还没结束：稍后再部署"
    CLOSE_LOCKS="$CLOSE_LOCKS $fd>&-"
    n=$((n + 1))
  done <<< "$locks"
  CLOSE_LOCKS="$CLOSE_LOCKS 9>&-"
  echo "  已拿到 $n 个计划任务的锁：部署期间它们的那一次直接跳过"

  step "② 备份"
  mkdir -p "$BACKUP_DIR"
  local old
  for old in "$BACKUP_DIR"/pre_deploy_*.dump; do
    if [ -e "$old" ]; then
      rm -f "$old"
      echo "  删掉上一次部署的明文备份 $(basename "$old")"
    fi
  done
  DUMP="$BACKUP_DIR/pre_deploy_$(date +%Y%m%d_%H%M%S)_${OLD_SHA:0:7}.dump"
  (umask 077 && docker exec "$PG_CONTAINER" pg_dump -U postgres -Fc "$PG_DB" > "$DUMP.partial")
  mv "$DUMP.partial" "$DUMP"
  echo "  $DUMP（$(du -h "$DUMP" | cut -f1)，权限 600，下次部署开始时删除）"

  step "③ 拉代码、装依赖"
  PHASE="changed"
  git merge --ff-only --quiet "$upstream"
  "$PY" -m pip install --quiet --disable-pip-version-check -r requirements-dev.txt

  step "④ 越权测试（临时 PostgreSQL 容器，不碰生产库）"
  local image password
  image="$(docker inspect -f '{{.Config.Image}}' "$PG_CONTAINER")"
  password="$(head -c 18 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  docker rm -f "$IDOR_CONTAINER" >/dev/null 2>&1 || true
  docker run -d --rm --name "$IDOR_CONTAINER" -e POSTGRES_PASSWORD="$password" -e TZ=Asia/Shanghai \
    -p "127.0.0.1:$IDOR_PORT:5432" --shm-size=256m "$image" >/dev/null
  IDOR_STARTED=1
  wait_for "临时库" docker exec "$IDOR_CONTAINER" psql -U postgres -h 127.0.0.1 -tAc 'SELECT 1'
  TEST_PG_ADMIN_URL="postgresql+psycopg://postgres:$password@127.0.0.1:$IDOR_PORT/postgres" \
    "$PY" scripts/idor_test.py
  docker rm -f "$IDOR_CONTAINER" >/dev/null
  IDOR_STARTED=0

  step "⑤ 前端构建到 web/dist.new"
  rm -rf web/dist.new
  (cd web && npm ci --no-audit --no-fund --loglevel=error && npm run build -- --outDir dist.new)
  "$PY" scripts/check_client_bundle.py web/dist.new

  step "⑥ 迁移"
  OLD_REV="$("$PY" -m alembic current 2>/dev/null | awk 'NF { print $1; exit }')"
  "$PY" -m alembic upgrade head
  PHASE="migrated"

  step "⑦ 导入 prompt、替换前端、重启、上线后检查"
  "$PY" -m app.cli sync-prompts
  swap_frontend
  eval "{ $RESTART_CMD ; } $CLOSE_LOCKS"   # 整组关掉锁描述符：重启命令里拉起的后台进程也不继承
  PHASE="restarted"
  wait_for "健康检查（$HEALTH_URL）" curl -fsS -m 3 "$HEALTH_URL"
  wait_for "Worker 应答" "$PY" -m celery -A app.tasks.celery_app inspect ping -t 3
  "$PY" -m app.cli preflight
  printf '\n✓ 部署完成：%s → %s（%s）\n' "${OLD_SHA:0:7}" "${NEW_SHA:0:7}" "$(date '+%F %T')"
}

mkdir -p "$ROOT/logs"
main 2>&1 | tee -a "$ROOT/logs/deploy.log"   # pipefail：退出码就是 main 的
