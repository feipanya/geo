"""部署脚本 deploy/deploy.sh 的流程（M7 第 3 批）：成功路径、迁移之前失败就退回、迁移之后失败不回退、各项前置检查。

临时 git 仓库当远端与服务器目录；docker、npm、curl 与 Python 解释器换成记录调用的替身（FAIL_AT 指定在哪一步失败）。
真实环境（Docker 里的生产库与临时库、真实的迁移、越权测试、前端构建与进程重启）的实跑记录见《开发执行方案》M7 第 3 批。
"""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GIT = [
    "git",
    "-c",
    "user.name=deploy-test",
    "-c",
    "user.email=deploy-test@example.com",
    "-c",
    "init.defaultBranch=main",
]

STUB_PY = r"""#!/usr/bin/env bash
echo "py $*" >> "$CALLS"
case "$*" in
  "-c "*) printf '%s\n' "$LOCK_DIR/geo_a.lock" "$LOCK_DIR/geo_b.lock" ;;
  "-m pip install"*) cp requirements-dev.txt "$STATE/installed.txt" ;;
  "scripts/idor_test.py") [ -n "${TEST_PG_ADMIN_URL:-}" ] || exit 9; [ "$FAIL_AT" = idor ] && exit 1 ;;
  "scripts/check_client_bundle.py web/dist.new") [ "$FAIL_AT" = bundle ] && exit 1 ;;
  "-m alembic current") echo "016 (head)" ;;
  "-m alembic upgrade head") [ "$FAIL_AT" = migrate ] && exit 1 ;;
  "-m app.cli preflight") [ "$FAIL_AT" = preflight ] && exit 1 ;;
esac
exit 0
"""
STUB_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
case "$*" in
  *"SELECT count(*) FROM async_job"*) echo "${RUNNING_JOBS:-0}" ;;
  *"FROM async_job"*) echo "    export #7 running 10-25 10:00" ;;
  *pg_dump*) echo "PGDUMP-DATA" ;;
  inspect*) echo "pgvector/pgvector:0.8.0-pg16" ;;
esac
exit 0
"""
STUB_NPM = r"""#!/usr/bin/env bash
echo "npm $*" >> "$CALLS"
if [ "$1" = run ]; then
  sha="$(git rev-parse --short HEAD)"
  mkdir -p dist.new/assets
  echo "build $sha" > dist.new/index.html
  echo "new" > "dist.new/assets/app-$sha.js"
fi
"""
STUB_CURL = """#!/usr/bin/env bash
echo "curl $*" >> "$CALLS"
"""


@pytest.fixture
def world(tmp_path: Path) -> dict:
    """远端（裸仓库）、服务器目录（停在旧提交、已有旧前端）、开发者推了一个新提交。"""
    origin, server, dev = tmp_path / "origin.git", tmp_path / "server", tmp_path / "dev"
    stubs, state, locks, backup = tmp_path / "stubs", tmp_path / "state", tmp_path / "locks", tmp_path / "backup"
    for d in (stubs, state, locks, backup):
        d.mkdir()
    subprocess.run([*GIT, "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run([*GIT, "clone", "-q", str(origin), str(dev)], check=True)
    (dev / "deploy").mkdir()
    shutil.copy(ROOT / "deploy" / "deploy.sh", dev / "deploy" / "deploy.sh")
    (dev / "web").mkdir()
    (dev / "web" / "package.json").write_text("{}\n")
    (dev / ".gitignore").write_text("web/dist/\nweb/dist.new/\nlogs/\n")
    (dev / "requirements-dev.txt").write_text("version=old\n")
    subprocess.run([*GIT, "-C", str(dev), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(dev), "commit", "-qm", "旧版本"], check=True)
    subprocess.run([*GIT, "-C", str(dev), "push", "-q", "origin", "main"], check=True)
    subprocess.run([*GIT, "clone", "-q", str(origin), str(server)], check=True)
    old = subprocess.run(["git", "-C", str(server), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    (dev / "requirements-dev.txt").write_text("version=new\n")
    (dev / "migrations.txt").write_text("017\n")
    subprocess.run([*GIT, "-C", str(dev), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(dev), "commit", "-qm", "新版本：加一个迁移"], check=True)
    subprocess.run([*GIT, "-C", str(dev), "push", "-q", "origin", "main"], check=True)
    new = subprocess.run(["git", "-C", str(dev), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    dist = server / "web" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("build old\n")
    (dist / "assets" / "app-old.js").write_text("old\n")
    ancient = dist / "assets" / "app-ancient.js"
    ancient.write_text("ancient\n")
    month_ago = time.time() - 30 * 86400
    os.utime(ancient, (month_ago, month_ago))
    (backup / "pre_deploy_20261001_000000_abcdef0.dump").write_text("上一次部署的明文备份\n")
    (state / "installed.txt").write_text("version=old\n")

    for name, body in (("py", STUB_PY), ("docker", STUB_DOCKER), ("npm", STUB_NPM), ("curl", STUB_CURL)):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "PY": str(stubs / "py"),
        "BACKUP_DIR": str(backup),
        "RESTART_CMD": f"echo restarted >> {state}/restarts",
        "DEPLOY_LOCK": str(locks / "deploy.lock"),
        "CALLS": str(state / "calls"),
        "STATE": str(state),
        "LOCK_DIR": str(locks),
        "FAIL_AT": "",
        "WAIT_SECONDS": "2",
        "LOCK_WAIT": "1",
    }
    return {"server": server, "old": old, "new": new, "env": env, "state": state, "backup": backup, "locks": locks}


def deploy(world: dict, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "deploy/deploy.sh", *args],
        cwd=world["server"], env={**world["env"], **env}, capture_output=True, text=True, timeout=60,
    )  # fmt: skip


def head(world: dict) -> str:
    return subprocess.run(
        ["git", "-C", str(world["server"]), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()


def calls(world: dict) -> list[str]:
    path = world["state"] / "calls"
    return path.read_text().splitlines() if path.exists() else []


def restarts(world: dict) -> int:
    path = world["state"] / "restarts"
    return len(path.read_text().splitlines()) if path.exists() else 0


def test_successful_deploy(world):
    r = deploy(world)
    assert r.returncode == 0, r.stdout + r.stderr
    assert head(world) == world["new"]
    assert (world["state"] / "installed.txt").read_text() == "version=new\n"
    web = world["server"] / "web"
    assert (web / "dist" / "index.html").read_text() == f"build {world['new'][:7]}\n"
    assets = {p.name for p in (web / "dist" / "assets").iterdir()}
    assert assets == {f"app-{world['new'][:7]}.js", "app-old.js"}  # 旧文件留着给开着页面的人，14 天前的清掉
    assert not (web / "dist.new").exists()
    dumps = list(world["backup"].glob("pre_deploy_*.dump"))
    assert len(dumps) == 1 and dumps[0].read_text() == "PGDUMP-DATA\n"  # 上一份明文备份删掉了
    assert dumps[0].stat().st_mode & 0o777 == 0o600
    assert restarts(world) == 1
    order = [c for c in calls(world) if c.startswith("py ")]
    idx = {c: i for i, c in enumerate(order)}
    assert idx["py scripts/idor_test.py"] < idx["py -m alembic upgrade head"]
    assert idx["py scripts/check_client_bundle.py web/dist.new"] < idx["py -m alembic upgrade head"]
    assert order[-1] == "py -m app.cli preflight"
    assert any("docker run -d --rm --name geo-pg-idor" in c for c in calls(world))
    assert "✓ 部署完成" in (world["server"] / "logs" / "deploy.log").read_text()
    for lock in ("geo_a.lock", "geo_b.lock", "deploy.lock"):  # 锁都放掉了
        assert subprocess.run(["flock", "-n", str(world["locks"] / lock), "true"]).returncode == 0


@pytest.mark.parametrize("fail_at", ["idor", "bundle", "migrate"])
def test_failure_before_migration_rolls_back_without_restart(world, fail_at):
    r = deploy(world, FAIL_AT=fail_at)
    assert r.returncode != 0
    assert head(world) == world["old"]
    assert (world["state"] / "installed.txt").read_text() == "version=old\n"  # 按原来的锁定重装
    web = world["server"] / "web"
    assert (web / "dist" / "index.html").read_text() == "build old\n"
    assert not (web / "dist.new").exists()
    assert restarts(world) == 0
    assert "不重启，旧版本照常服务" in r.stdout
    assert "docker rm -f geo-pg-idor" in calls(world)  # 临时库不留下
    if fail_at == "idor":
        assert "py -m alembic upgrade head" not in calls(world)


def test_failure_after_restart_does_not_roll_back(world):
    r = deploy(world, FAIL_AT="preflight")
    assert r.returncode != 0
    assert head(world) == world["new"] and restarts(world) == 1
    assert "新版本已上线并重启" in r.stdout


def test_restart_failure_prints_manual_rollback(world):
    r = deploy(world, RESTART_CMD="false")
    assert r.returncode != 0
    assert head(world) == world["new"]  # 迁移之后不自动回退
    assert "迁移已执行，没有自动回退" in r.stdout and "alembic downgrade 016" in r.stdout
    assert "pre_deploy_" in r.stdout


def test_restart_command_does_not_inherit_locks(world):
    """重启命令里拉起的后台进程不能继承计划任务的锁，否则部署结束后计划任务一直被跳过。"""
    r = deploy(world, RESTART_CMD=f"sleep 5 & echo restarted >> {world['state']}/restarts")
    assert r.returncode == 0, r.stdout
    assert subprocess.run(["flock", "-n", str(world["locks"] / "geo_a.lock"), "true"]).returncode == 0


def test_running_jobs_block_deploy(world):
    r = deploy(world, RUNNING_JOBS="2")
    assert r.returncode != 0 and "--allow-running" in r.stdout and "export #7" in r.stdout
    assert head(world) == world["old"]
    assert not any("pg_dump" in c for c in calls(world))
    r = deploy(world, "--allow-running", RUNNING_JOBS="2")
    assert r.returncode == 0 and head(world) == world["new"]


def test_dirty_tree_and_concurrent_deploy_refused(world):
    (world["server"] / "requirements-dev.txt").write_text("改了服务器上的文件\n")
    r = deploy(world)
    assert r.returncode != 0 and "未提交的改动" in r.stdout and "还没改任何东西" in r.stdout
    subprocess.run(["git", "-C", str(world["server"]), "checkout", "--", "."], check=True)
    holder = subprocess.Popen(["flock", str(world["locks"] / "deploy.lock"), "sleep", "10"])
    try:
        time.sleep(0.3)
        r = deploy(world)
        assert r.returncode != 0 and "另一个部署正在进行" in r.stdout
    finally:
        holder.kill()
    assert head(world) == world["old"]


def test_busy_scheduled_job_blocks_deploy(world):
    holder = subprocess.Popen(["flock", str(world["locks"] / "geo_b.lock"), "sleep", "10"])
    try:
        time.sleep(0.3)
        r = deploy(world)
    finally:
        holder.kill()
    assert r.returncode != 0 and "稍后再部署" in r.stdout
    assert head(world) == world["old"] and not any("pg_dump" in c for c in calls(world))


def test_dry_run_changes_nothing(world):
    r = deploy(world, "--dry-run", RUNNING_JOBS="1")
    assert r.returncode == 0, r.stdout
    assert "新版本：加一个迁移" in r.stdout and "requirements-dev.txt" in r.stdout and "没有改任何东西" in r.stdout
    assert head(world) == world["old"] and restarts(world) == 0
    assert len(list(world["backup"].glob("pre_deploy_*.dump"))) == 1  # 上一份也没删
