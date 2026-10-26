"""首次部署生成 .env（scripts/init_env.py）：密钥与连接串填好、不显示值、已有的值一个都不改。"""

import base64
import os
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "init_env.py"
GENERATED = ("JWT_SECRET", "MFA_ENCRYPTION_KEY", "CALLBACK_SECRET", "GEO_APP_PASSWORD")


def run(tmp: Path, *, pg: str | None = "pg-pass-0001", redis_conf: str | None = None) -> str:
    pg_env, conf = tmp / "geo-data.env", tmp / "redis.conf"
    if pg is not None:
        pg_env.write_text(f"PG_PASSWORD={pg}\n", encoding="utf-8")
    if redis_conf is not None:
        conf.write_text(redis_conf, encoding="utf-8")
    args = ["--env-file", tmp / ".env", "--example", ROOT / ".env.example", "--pg-env", pg_env, "--redis-conf", conf]
    done = subprocess.run(  # noqa: S603  测试里运行仓库自己的脚本
        [sys.executable, "-I", SCRIPT, *map(str, args)], capture_output=True, text=True, check=True
    )
    return done.stdout + done.stderr


def test_fresh_env_is_filled_private_and_nothing_is_printed(tmp_path):
    redis_conf = "# requirepass foobared\nbind 127.0.0.1\nrequirepass r3dis/p@ss#1\n"
    out = run(tmp_path, redis_conf=redis_conf)
    env_file = tmp_path / ".env"
    assert (env_file.stat().st_mode & 0o777) == 0o600
    values = dotenv_values(env_file)  # 与应用读 .env 的方式相同
    for key in GENERATED:
        assert len(values[key]) >= 32, key
        assert values[key] not in out  # 屏幕上不出现任何生成的值
    assert len(base64.urlsafe_b64decode(values["MFA_ENCRYPTION_KEY"])) == 32
    Fernet(values["MFA_ENCRYPTION_KEY"])  # 应用用 Fernet 加密 MFA 密钥，必须是它认的格式
    assert values["DATABASE_URL"] == f"postgresql+psycopg://geo_app:{values['GEO_APP_PASSWORD']}@127.0.0.1:5432/geo"
    assert values["MIGRATION_DATABASE_URL"] == "postgresql+psycopg://postgres:pg-pass-0001@127.0.0.1:5432/geo"
    assert values["REDIS_URL"] == "redis://:r3dis%2Fp%40ss%231@127.0.0.1:6379/0"  # 特殊字符要转义
    for secret in ("pg-pass-0001", "r3dis", "p@ss"):
        assert secret not in out
    assert "换成" not in env_file.read_text(encoding="utf-8")
    assert values["ENV"] == "dev"  # 非密钥的项不动，由人在面板里改
    assert "# 至少 32 位" in env_file.read_text(encoding="utf-8")  # 行尾注释保留
    assert "已填：" in out and "没填上" not in out


def test_existing_values_are_never_changed(tmp_path):
    """MFA_ENCRYPTION_KEY 换了所有人的 MFA 都解不开、GEO_APP_PASSWORD 建库后换了应用连不上：已有的一律不动。"""
    env_file = tmp_path / ".env"
    key = Fernet.generate_key().decode()
    env_file.write_text(
        "ENV=production\n"
        f"MFA_ENCRYPTION_KEY={key}\n"
        "GEO_APP_PASSWORD=already-set-0002\n"
        "DATABASE_URL=postgresql+psycopg://geo_app:other@127.0.0.1:5432/geo\n"
        "JWT_SECRET=            # 空的才填\n",
        encoding="utf-8",
    )
    env_file.chmod(0o644)
    out = run(tmp_path, redis_conf="requirepass abc\n")
    values = dotenv_values(env_file)
    assert values["MFA_ENCRYPTION_KEY"] == key
    assert values["GEO_APP_PASSWORD"] == "already-set-0002"
    assert values["DATABASE_URL"] == "postgresql+psycopg://geo_app:other@127.0.0.1:5432/geo"
    assert len(values["JWT_SECRET"]) >= 32 and len(values["CALLBACK_SECRET"]) >= 32  # 原来没有这一行：追加
    assert values["REDIS_URL"] == "redis://:abc@127.0.0.1:6379/0"
    assert (env_file.stat().st_mode & 0o777) == 0o600  # 权限不对的顺手改成 600
    assert "MFA_ENCRYPTION_KEY" in out.split("已有值，没动：", 1)[1]

    before = env_file.read_bytes()
    mtime = env_file.stat().st_mtime_ns
    os.utime(env_file, ns=(mtime - 10**9, mtime - 10**9))
    run(tmp_path, redis_conf="requirepass abc\n")
    assert env_file.read_bytes() == before  # 重跑什么都不改
    assert env_file.stat().st_mtime_ns == mtime - 10**9  # 连文件都不重写


def test_missing_sources_are_reported_not_guessed(tmp_path):
    """PG 密码文件、Redis 的 requirepass 读不到：留着占位值，告诉人先做哪一步，不编一个。"""
    out = run(tmp_path, pg=None, redis_conf="# requirepass foobared\n")
    values = dotenv_values(tmp_path / ".env")
    assert "换成" in values["MIGRATION_DATABASE_URL"] and "换成" in values["REDIS_URL"]
    assert "MIGRATION_DATABASE_URL（" in out and "§7.3" in out
    assert "REDIS_URL（" in out and "§7.4" in out
    assert len(values["JWT_SECRET"]) >= 32  # 其余照常填
