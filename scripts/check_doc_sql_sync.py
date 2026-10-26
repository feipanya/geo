"""校验迁移 SQL 与《数据库设计》一致（落实「先改文档，再改代码」）。

《数据库设计》里每个 DDL 代码块都必须原样出现在 migrations/sql/*_up.sql 或
scripts/check_privileges.sql 中（比较时忽略空白差异）。文档改了表结构而迁移没跟上、
或反过来只改了迁移，CI 都会失败。

用法：python scripts/check_doc_sql_sync.py
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "开发文档" / "GEO系统-04-数据库设计.md"

# 不是迁移内容的代码块：RLS 写法示例（010 用循环对全部租户表生效）、会话示例、归档示例、查询示例
SKIP_PREFIXES = (
    "-- 对每张带 workspace_id 的表执行",
    "SET LOCAL app.workspace_id",
    "ALTER TABLE raw_answer DETACH PARTITION",
    "SELECT\n  au.article_id",
    "SELECT keyword, SUM(occurrence)",
    "SELECT * FROM provider_task",
)
# 角色块：CREATE ROLE 的密码改为参数化传入，其余语句逐条比对
ROLE_BLOCK_PREFIX = "-- 001 由「迁移角色」执行"


def normalize(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def statements(sql: str) -> list[str]:
    code = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    return [normalize(s) for s in code.split(";") if s.strip()]


def main() -> int:
    blocks = re.findall(r"```sql\n(.*?)```", DOC.read_text(encoding="utf-8").replace("\r\n", "\n"), re.S)
    sources = sorted((ROOT / "migrations" / "sql").glob("*_up.sql")) + [ROOT / "scripts" / "check_privileges.sql"]
    haystack = normalize("\n".join(p.read_text(encoding="utf-8") for p in sources))

    problems = []
    for block in blocks:
        head = block.lstrip()
        if head.startswith(SKIP_PREFIXES):
            continue
        if head.startswith(ROLE_BLOCK_PREFIX):
            for stmt in statements(block):
                if not stmt.startswith("CREATE ROLE") and stmt not in haystack:
                    problems.append(f"角色块语句未出现在迁移中：{stmt[:80]}")
            continue
        if normalize(block) not in haystack:
            first = next(line for line in block.splitlines() if line.strip())
            problems.append(f"文档代码块未原样出现在迁移中：{first[:80]}")

    if problems:
        print("《数据库设计》与迁移 SQL 不一致：")
        print("\n".join(f"  - {p}" for p in problems))
        print("先改文档，再把对应代码块同步到 migrations/sql/ 或 scripts/check_privileges.sql。")
        return 1
    print(f"《数据库设计》与迁移 SQL 一致（{len(blocks)} 个代码块）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
