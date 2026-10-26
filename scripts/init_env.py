"""首次部署：生成 .env 里的密钥、拼好三个连接串，屏幕上不显示任何值（《运维手册》§7.5）。

    venv/bin/python scripts/init_env.py

- .env 不存在时从 .env.example 复制，权限 600
- 只填空着的、或还是占位值（含「换成」）的项，已有的值一个都不改：MFA_ENCRYPTION_KEY 换了，所有人的 MFA
  都解不开；GEO_APP_PASSWORD 建库后换了，应用就连不上。所以随时可以重跑
- 生成 JWT_SECRET、MFA_ENCRYPTION_KEY、CALLBACK_SECRET、GEO_APP_PASSWORD，用 GEO_APP_PASSWORD 拼 DATABASE_URL；
  从 /www/geo-data/.env 读 PG_PASSWORD 拼 MIGRATION_DATABASE_URL；从宝塔 Redis 的配置文件读 requirepass 拼 REDIS_URL
- 只打印填了哪几项、哪几项还要手填，不打印值
- 只用标准库：装依赖之前也能跑
"""

import argparse
import base64
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
PLACEHOLDER = "换成"
LINE = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=(?P<rest>.*)$")


def generate() -> dict[str, str]:
    return {
        "JWT_SECRET": secrets.token_urlsafe(48),
        # 与 cryptography 的 Fernet.generate_key() 相同：32 字节随机数的 URL 安全 base64
        "MFA_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "CALLBACK_SECRET": secrets.token_urlsafe(32),
        "GEO_APP_PASSWORD": secrets.token_urlsafe(32),
    }


def split_value(rest: str) -> tuple[str, str]:
    """按 python-dotenv 的规则把「值 + 行尾注释」拆开：未加引号的值里，空白之后的 # 起是注释。"""
    m = re.match(r"^\s*(?P<q>['\"])(?P<v>.*?)(?P=q)\s*(?P<c>#.*)?$", rest)
    if m:
        return m["v"], m["c"] or ""
    m = re.match(r"^(?P<v>.*?)(?:\s+(?P<c>#.*))?$", rest)
    return (m["v"].strip(), m["c"] or "") if m else (rest.strip(), "")


def read_env(lines: list[str]) -> dict[str, str]:
    values = {}
    for line in lines:
        if m := LINE.match(line):
            values[m["key"]] = split_value(m["rest"])[0]
    return values


def missing(value: str | None) -> bool:
    return not value or PLACEHOLDER in value


def set_value(lines: list[str], key: str, value: str) -> None:
    for i, line in enumerate(lines):
        if (m := LINE.match(line)) and m["key"] == key:
            comment = split_value(m["rest"])[1]
            lines[i] = f"{key}={value}" + (f"  {comment}" if comment else "")
            return
    lines.append(f"{key}={value}")


def file_value(path: Path, pattern: str) -> str | None:
    """配置文件里最后一个匹配行的值（与 Redis、dotenv 一样后写的生效）；读不到返回 None。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.findall(pattern, text, re.M)
    if not found:
        return None
    value = found[-1].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value or None


def write_private(path: Path, text: str) -> None:
    """先写同目录的临时文件（600）再改名：写到一半中断也不会留下半截 .env。"""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def run(env_file: Path, example: Path, pg_env: Path, redis_conf: Path) -> list[str]:
    report = []
    if env_file.exists():
        text = env_file.read_text(encoding="utf-8")
    else:
        text = example.read_text(encoding="utf-8")
        report.append(f"{env_file}：新建（从 {example.name} 复制，权限 600）")
    lines = text.splitlines()
    current = read_env(lines)
    filled, kept, todo = [], [], []

    for key, value in generate().items():
        if missing(current.get(key)):
            set_value(lines, key, value)
            current[key] = value
            filled.append(key)
        else:
            kept.append(key)

    pg_password = file_value(pg_env, r"^PG_PASSWORD=(.*)$")
    redis_password = file_value(redis_conf, r"^\s*requirepass\s+(.+)$")
    urls = {
        "DATABASE_URL": (
            f"postgresql+psycopg://geo_app:{quote(current['GEO_APP_PASSWORD'], safe='')}@127.0.0.1:5432/geo",
            None,
        ),
        "MIGRATION_DATABASE_URL": (
            pg_password and f"postgresql+psycopg://postgres:{quote(pg_password, safe='')}@127.0.0.1:5432/geo",
            f"{pg_env} 里没有 PG_PASSWORD：先做 §7.3",
        ),
        "REDIS_URL": (
            redis_password and f"redis://:{quote(redis_password, safe='')}@127.0.0.1:6379/0",
            f"{redis_conf} 里没有生效的 requirepass：先做 §7.4",
        ),
    }
    for key, (url, why_not) in urls.items():
        if not missing(current.get(key)):
            kept.append(key)
        elif url:
            set_value(lines, key, url)
            filled.append(key)
        else:
            todo.append(f"{key}（{why_not}，再重跑本脚本）")

    new_text = "\n".join(lines) + "\n"
    if new_text != text or not env_file.exists() or (env_file.stat().st_mode & 0o777) != 0o600:
        write_private(env_file, new_text)
    report.append("已填：" + ("、".join(filled) if filled else "无"))
    if kept:
        report.append("已有值，没动：" + "、".join(kept))
    report += [f"没填上：{t}" for t in todo]
    report.append("其余配置项（域名、大模型、对象存储、告警、备份）在宝塔文件管理器里打开 .env 填，见《运维手册》§7.5")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--example", type=Path, default=ROOT / ".env.example")
    parser.add_argument("--pg-env", type=Path, default=Path("/www/geo-data/.env"), help="PG_PASSWORD 所在的文件")
    parser.add_argument(
        "--redis-conf", type=Path, default=Path("/www/server/redis/redis.conf"), help="宝塔 Redis 的配置文件"
    )
    args = parser.parse_args()
    for line in run(args.env_file, args.example, args.pg_env, args.redis_conf):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
