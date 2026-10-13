"""导出 OpenAPI，供前端用 openapi-typescript 生成类型（《API 接口规范》：前端类型不手写）。

    python scripts/export_openapi.py web/openapi.json

只为拿到接口定义，不连数据库：缺的配置用占位值补上。CI 会重新导出并比对，接口改了却没重新生成类型即失败。
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PLACEHOLDERS = {
    "ENV": "dev",
    "DATABASE_URL": "postgresql+psycopg://placeholder@localhost/placeholder",
    "MIGRATION_DATABASE_URL": "postgresql+psycopg://placeholder@localhost/placeholder",
    "JWT_SECRET": "x" * 48,
    "MFA_ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
}


def main() -> None:
    for key, value in PLACEHOLDERS.items():
        os.environ.setdefault(key, value)
    from app.main import app

    out = Path(sys.argv[1] if len(sys.argv) > 1 else "web/openapi.json")
    out.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"已导出 {out}")


if __name__ == "__main__":
    main()
