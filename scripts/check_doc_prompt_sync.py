"""校验《Prompt 设计规范》与 app/prompts/ 基线文件一致（与 check_doc_sql_sync.py 同一个思路）。

每个任务最新版本的基线文件（去掉 front matter 后的正文）必须原样出现在文档的某个 ```markdown 代码块里
（比较时忽略行尾空白）。只改了文件没回写文档、或只改了文档没同步文件，CI 都会失败。
还没有基线文件的任务（如 M4 的文章生成）是设计稿，不检查。

用法：python scripts/check_doc_prompt_sync.py
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "开发文档" / "GEO系统-07-Prompt设计规范.md"
PROMPTS = ROOT / "app" / "prompts"


def normalize(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def latest_baselines() -> dict[str, tuple[str, Path]]:
    """task → (版本, 文件)，同一任务取版本号最大的。"""
    out: dict[str, tuple[str, Path]] = {}
    for f in sorted(PROMPTS.glob("v*/*.md")):
        head = f.read_text(encoding="utf-8")[4:].partition("\n---\n")[0]
        meta = dict(line.split(":", 1) for line in head.splitlines() if ":" in line)
        task, version = meta["task"].strip(), meta["version"].strip()
        if task not in out or int(version.lstrip("v")) > int(out[task][0].lstrip("v")):
            out[task] = (version, f)
    return out


def main() -> int:
    doc = DOC.read_text(encoding="utf-8").replace("\r\n", "\n")
    blocks = {normalize(b) for b in re.findall(r"```markdown\n(.*?)```", doc, re.S)}
    failed = []
    for task, (version, f) in sorted(latest_baselines().items()):
        body = f.read_text(encoding="utf-8")[4:].partition("\n---\n")[2]
        if normalize(body) not in blocks:
            failed.append(f"{task}/{version}（{f.relative_to(ROOT)}）的正文在《Prompt 设计规范》里没有逐字一致的代码块")
    for line in failed:
        print(line, file=sys.stderr)
    if failed:
        return 1
    print(f"《Prompt 设计规范》与 prompt 基线一致（{len(latest_baselines())} 个任务）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
