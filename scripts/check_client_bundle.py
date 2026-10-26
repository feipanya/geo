"""客户入口的包扫描（G-04 / G-07，M5 第 7 批）：构建后从 dist/client.html 出发，顺着脚本、样式与动态加载的引用
走遍客户能加载到的每个文件，出现系统名、数据供应商与模型名、管理端接口路径即失败。

客户视图是独立入口（第 4 批），但它复用了共用组件（图表、指标卡、格式化），这些文件不在 web/src/client/ 下，
check_code_rules.py 的源码扫描管不到；打开开发者工具就能看到的是构建产物，所以扫产物。CI 的 web 任务构建后跑。

用法：python scripts/check_client_bundle.py [dist 目录，默认 web/dist]
"""

import re
import sys
from pathlib import Path

DENIED = re.compile(r"GEO|运营后台|模力|molizhishu|mlgeo|Claude|Anthropic|/api/admin|/api/system")
REF = re.compile(r"""[\s"'(/=]((?:assets/)?[\w.-]+\.(?:js|css))(?=["')\s>])""")


def reachable(dist: Path) -> list[Path]:
    assets = dist / "assets"
    seen: dict[str, Path] = {}
    todo = [dist / "client.html"]
    while todo:
        path = todo.pop()
        if path.name in seen:
            continue
        seen[path.name] = path
        for ref in REF.findall(path.read_text(encoding="utf-8", errors="ignore")):
            target = assets / Path(ref).name
            if target.is_file() and target.name not in seen:
                todo.append(target)
    return sorted(seen.values())


def main(argv: list[str]) -> int:
    dist = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent / "web" / "dist"
    if not (dist / "client.html").is_file():
        print(f"没有 {dist / 'client.html'}：先构建前端（cd web && npm run build）", file=sys.stderr)
        return 2
    files = reachable(dist)
    hits = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in DENIED.finditer(text):
            context = text[max(m.start() - 40, 0) : m.end() + 40].replace("\n", " ")
            hits.append(f"{path.name}: 「{m.group()}」…{context}…")
    if hits:
        print("客户入口能加载到的文件里出现了系统名、供应商 / 模型名或管理端接口路径：", file=sys.stderr)
        print("\n".join(hits[:20]), file=sys.stderr)
        return 1
    scripts = sum(1 for p in files if p.suffix == ".js")
    if scripts < 5:  # 引用没跟上（比如 Vite 改了产物格式），扫描就是空转
        print(f"只找到 {scripts} 个脚本文件，引用解析可能失效了", file=sys.stderr)
        return 2
    print(f"客户入口能加载到的 {len(files)} 个文件里没有系统名与管理端接口路径")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
