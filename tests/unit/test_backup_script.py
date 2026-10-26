"""scripts/backup.sh 读 .env 与应用（python-dotenv）一致：行尾注释、引号不会被当成值（宝塔首次部署时发现）。"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "{log}"
case "$(basename "$0")" in
  docker) echo DUMP ;;
  age) cat ;;
esac
"""


def test_backup_reads_commented_env_values(tmp_path):
    """.env.example 里这两项后面带注释；在宝塔编辑器里把值填在 = 后面、注释照留，备份照样要成功。"""
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "backup.sh", tmp_path / "scripts" / "backup.sh")
    (tmp_path / ".env").write_text(
        "BACKUP_AGE_RECIPIENT=age1qyqszqgpqyqszqgp       # age 公钥（age1 开头）；私钥离线保存\n"
        'BACKUP_OSS_BUCKET="geo-backup"          # 备份专用 bucket\n'
        "HEARTBEAT_URL_BACKUP=   # 没配：不报到\n",
        encoding="utf-8",
    )
    bin_dir, log = tmp_path / "bin", tmp_path / "calls.log"
    bin_dir.mkdir()
    for name in ("docker", "age", "ossutil", "curl", "python"):
        stub = bin_dir / name
        stub.write_text(STUB.format(log=log), encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "BACKUP_DIR": str(tmp_path / "backup"),
        "CONFIG_PATHS": str(tmp_path / ".env"),
        "PY": str(bin_dir / "python"),
    }
    for key in ("BACKUP_AGE_RECIPIENT", "BACKUP_OSS_BUCKET", "HEARTBEAT_URL_BACKUP"):
        env.pop(key, None)
    done = subprocess.run(  # noqa: S603
        ["bash", str(tmp_path / "scripts" / "backup.sh")],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert [c for c in calls if c.startswith("age ")] == ["age -r age1qyqszqgpqyqszqgp"] * 2  # 数据库、配置各一次
    uploads = [c.split()[-1] for c in calls if c.startswith("ossutil ")]
    assert len(uploads) == 2 and all(u.startswith("oss://geo-backup/geo/geo_") for u in uploads)
    assert not any(c.startswith("curl ") for c in calls)  # 心跳地址只有注释 = 没配
    assert "备份完成" in done.stdout
