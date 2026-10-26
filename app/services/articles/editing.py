"""编辑与修改留痕（F-11）：每次保存一条快照，记与上一版的 diff 和按字计的增删量。

「修改量」= 模型初稿之后所有人工修改的增删字数之和，是 Prompt A/B 的第二个指标（H-15）：
审核一次过但改了很多，说明 prompt 不到位。中文按字比较（difflib 的字符级匹配），整段重写也能算清楚。
"""

import difflib


def diff_stats(old: str, new: str) -> tuple[str, int, int]:
    """返回 (按行的 unified diff, 新增字数, 删除字数)。字数不计空白。"""
    lines = difflib.unified_diff(old.splitlines(), new.splitlines(), "上一版", "本版", lineterm="", n=1)
    diff = "\n".join(lines)
    a, b = "".join(old.split()), "".join(new.split())
    added = removed = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("replace", "delete"):
            removed += i2 - i1
        if op in ("replace", "insert"):
            added += j2 - j1
    return diff, added, removed
