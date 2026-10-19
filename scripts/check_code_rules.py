"""架构纪律的静态检查（《开发执行方案》§1.2、§5）。ruff 管不到的规则在这里。

- 模力指数的字段名只允许出现在 app/providers/molizhishu/（B-01：下游只认 NormalizedAnswer）
- app/api/ 下不得出现 system_session（跨租户会话只给后台流程用）
- app/api/client/ 不得 import app.api.admin（客户端接口独立实现，防字段泄露）
- app/providers/、app/llm/、app/core/ 不得 import app.services 与 app.api（分层：反向依赖一律禁止）
- web/src/client/（客户视图，M5）不得出现系统名、数据供应商与模型名，也不得调管理端接口（白标与零泄露）

时间相关的纪律（禁止 date.today()、无时区 datetime）由 ruff 的 DTZ 规则检查。
用法：python scripts/check_code_rules.py
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"

PROVIDER_FIELDS = re.compile(r"\b(answerContent|referenceList|citationList|mentionPosition|searchKeywords)\b")
RULES = [
    (
        "模力指数字段名只能出现在 app/providers/molizhishu/",
        lambda rel: not rel.startswith("providers/molizhishu/"),
        PROVIDER_FIELDS,
    ),
    ("app/api/ 下不得使用 system_session", lambda rel: rel.startswith("api/"), re.compile(r"\bsystem_session\b")),
    (
        "providers / llm / core 不得 import services 或 api（《开发执行方案》§1.2 分层规则）",
        lambda rel: rel.startswith(("providers/", "llm/", "core/")),
        re.compile(r"^\s*(from|import)\s+app\.(services|api)\b", re.M),
    ),
    (
        "app/api/client/ 不得 import app.api.admin",
        lambda rel: rel.startswith("api/client/"),
        re.compile(r"^\s*(from|import)\s+app\.api\.admin", re.M),
    ),
]


CLIENT_WEB = ROOT / "web" / "src" / "client"
# 白标（G-07）：客户看得到的源码里不留工具痕迹；客户视图只调 /api/client 与 /api/auth
CLIENT_TRACES = re.compile(r"GEO|运营后台|模力|molizhishu|Claude|Anthropic|/api/admin|/api/system", re.I)


def main() -> int:
    problems = []
    for path in sorted(CLIENT_WEB.rglob("*")):
        if path.suffix in (".ts", ".vue"):
            source = path.read_text(encoding="utf-8")
            for match in CLIENT_TRACES.finditer(source):
                line = source.count("\n", 0, match.start()) + 1
                problems.append(f"{path.relative_to(ROOT).as_posix()}:{line}: 客户视图里出现「{match.group()}」")
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        source = path.read_text(encoding="utf-8")
        for message, applies, pattern in RULES:
            if applies(rel):
                for match in pattern.finditer(source):
                    line = source.count("\n", 0, match.start()) + 1
                    problems.append(f"app/{rel}:{line}: {message}")
    if problems:
        print("\n".join(problems))
        return 1
    print("架构纪律检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
