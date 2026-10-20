"""Mock 大模型（开发与 CI 用，零成本）：按任务类型给出确定性的合法输出，可按顺序注入故障。

与 MockProvider 同样的思路：输出是内部测试数据，不模仿任何模型的文风；结构严格符合各任务的 Schema。
故障注入：script(task_type, ["timeout", "invalid", "refusal", "server_error", "ok", {...}])，按调用顺序消费；
dict 项原样作为输出（测试业务侧对模型输出的校验）。
"""

import json
import math
import threading
import zlib
from typing import Any

from app.llm.base import EmbedResponse, LLMRefusal, LLMRequest, LLMResponse, LLMServerError, LLMTimeout

MOCK_MODEL_SUFFIX = ""  # 实际服务的模型名与请求一致，便于测试按路由断言

_lock = threading.Lock()
_scripts: dict[str, list[str | dict]] = {}
calls: list[LLMRequest] = []  # 测试检查网关实际发出的请求


def script(task_type: str, behaviors: list[str | dict]) -> None:
    with _lock:
        _scripts[task_type] = list(behaviors)


def reset() -> None:
    with _lock:
        _scripts.clear()
        calls.clear()


def _next(task_type: str) -> str | dict:
    with _lock:
        queue = _scripts.get(task_type)
        return queue.pop(0) if queue else "ok"


class MockLLM:
    def complete(self, req: LLMRequest) -> LLMResponse:
        task = str(req.meta.get("task_type", ""))
        with _lock:
            calls.append(req)
        behavior = _next(task)
        prompt_len = sum(len(m["content"]) for m in req.messages)
        if behavior == "timeout":
            raise LLMTimeout("模拟超时")
        if behavior == "server_error":
            raise LLMServerError("模拟 503")
        if behavior == "refusal":
            raise LLMRefusal("模拟拒答", usage=(prompt_len // 2, 0))
        if isinstance(behavior, dict):
            text = json.dumps(behavior, ensure_ascii=False)
        else:
            text = "不是 JSON 的输出" if behavior == "invalid" else _output(task, req)
        tools = {"web_search": 2} if req.options.get("web_search") and behavior == "ok" else {}
        return LLMResponse(text=text, model=req.model, input_tokens=prompt_len // 2, output_tokens=len(text) // 2,
                           stop_reason="end_turn", tool_calls=tools)  # fmt: skip

    def embed(self, model: str, texts: list[str], dimensions: int) -> EmbedResponse:
        """确定性向量：字与相邻两字哈希进各维再归一化。字面相近的文本向量也相近，检索测试才有意义。
        故障注入用 script("embed", [...])。"""
        behavior = _next("embed")
        if behavior == "timeout":
            raise LLMTimeout("模拟 embedding 超时")
        if behavior == "server_error":
            raise LLMServerError("模拟 embedding 503")
        return EmbedResponse([_vector(t, dimensions) for t in texts], sum(len(t) for t in texts) // 2)


def _vector(text: str, dimensions: int) -> list[float]:
    vec = [0.0] * dimensions
    chars = [c for c in text.lower() if not c.isspace()]
    for gram in chars + ["".join(p) for p in zip(chars, chars[1:], strict=False)]:
        vec[zlib.crc32(gram.encode()) % dimensions] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _output(task: str, req: LLMRequest) -> str:
    variables: dict[str, Any] = req.meta.get("variables") or {}
    if task == "attribution":
        return json.dumps({
            "competitor_reason": "（模拟）竞品被引用了对比评测类内容，强调了价格与口碑",
            "gap_type": "no_content",
            "gap_analysis": "（模拟）本品在多数平台的信源里没有相关内容",
            "platform_specific": None,
            "evidence_refs": [1],
            "confidence": "medium",
        }, ensure_ascii=False)  # fmt: skip
    if task == "suggestion":
        keywords = list(variables.get("_keywords") or [])[:2]
        return json.dumps({"suggestions": [{
            "type": "no_content", "text": "（模拟）按模型实际检索词写一篇对比评测，结论前置",
            "action": "create_new", "payload": {"article_url_id": None, "target_keywords": keywords,
                                                "target_platform": None},
            "expected_impact": "high",
        }]}, ensure_ascii=False)  # fmt: skip
    if task == "answer_fill":
        answer = str(variables.get("answer_text") or "")
        names = [n for n in [variables.get("brand_name"), *str(variables.get("brand_aliases") or "").split("、")] if n]
        hit = next((n for n in names if n in answer), None)
        if hit is None:
            return json.dumps({"mention_position": None, "mention_context": None, "sentiment": None})
        return json.dumps({"mention_position": 1, "mention_context": answer[:120], "sentiment": "positive"},
                          ensure_ascii=False)  # fmt: skip
    if task == "ai_detect":
        body = str(variables.get("body") or "")
        first = next((line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")), "")
        return json.dumps({
            "dimensions": {"cliche": 6, "mechanical": 12, "hollow": 8, "repetitive": 25, "impersonal": 5},
            "issues": [
                {"dimension": "repetitive", "evidence": first[:20], "suggestion": "（模拟）同一句反复出现"},
                {"dimension": "cliche", "evidence": "这句话在正文里不存在", "suggestion": "（模拟）编造的证据会丢弃"},
            ],
        }, ensure_ascii=False)  # fmt: skip
    if task == "article_gen":
        return _article(variables)
    if task == "report":
        return _report(variables)
    if task == "direction":
        brand = str(variables.get("brand_name") or "品牌")
        return "根据搜索结果整理如下：\n" + json.dumps({
            "audiences": [
                {"name": "健身新手", "profile": "（模拟）刚开始规律训练的上班族", "concerns": ["安全", "价格"],
                 "typical_questions": ["健身新手需要喝蛋白粉吗？", "蛋白粉怎么选不踩坑？"],
                 "keywords": ["新手蛋白粉", "蛋白粉怎么选"]},
                {"name": "增肌人群", "profile": "（模拟）以增肌为目标的进阶训练者", "concerns": ["蛋白含量", "吸收"],
                 "typical_questions": ["增肌期一天喝几次蛋白粉？"], "keywords": ["增肌蛋白粉"]},
            ],
            "scenarios": [{"name": "训练后补充", "description": "（模拟）训练后 30 分钟内补充蛋白", "priority": "high",
                           "keywords": ["训练后补充蛋白"]}],
            "directions": [{"name": "新手入门", "priority": 1, "reason": f"（模拟）{brand} 的主力人群"}],
            "evidence": [{"claim": "（模拟）品类公开资料", "url": "https://example.com/source"}],
        }, ensure_ascii=False)  # fmt: skip
    if task == "expand":
        keyword = str(variables.get("keyword") or "")
        count = int(variables.get("count") or 5)
        templates = [("{k}怎么选？", "category_industry"), ("{k}哪个牌子好？", "category_industry"),
                     ("新手用{k}要注意什么？", "scene_pain"), ("{k}和代餐有什么区别？", "competitor_compare"),
                     ("{b}的{k}怎么样？", "brand_core"), ("{k}一天吃多少合适？", "scene_pain"),
                     ("{k}有副作用吗？", "scene_pain"), ("{k}适合女生吗？", "scene_pain")]  # fmt: skip
        brand = str(variables.get("brand_name") or "")
        items = [{"text": t.format(k=keyword, b=brand), "category": c} for t, c in templates[:count]]
        return json.dumps({"questions": items}, ensure_ascii=False)
    if task == "classify":
        items = []
        brand = str(variables.get("brand_name") or "")
        for line in str(variables.get("questions") or "").splitlines():
            num, _, text = line.partition(". ")
            if not num.strip().isdigit():
                continue
            if brand and brand in text:
                cat = "brand_core"
            elif any(w in text for w in ("区别", "对比", "还是", "vs")):
                cat = "competitor_compare"
            elif any(w in text for w in ("推荐", "哪个", "怎么选", "排行")):
                cat = "category_industry"
            else:
                cat = "scene_pain"
            tier = "core" if cat in ("brand_core", "category_industry") else "longtail"
            items.append({"id": int(num), "category": cat, "tier": tier, "reason": "（模拟）按关键词判断"})
        return json.dumps({"items": items}, ensure_ascii=False)
    return "OK"


def _article(v: dict[str, Any]) -> str:
    """确定性的 Markdown 文章：够目标字数的六成、带一个配图位与三个备选标题，口径里必须出现的说法照写。"""
    q, brand = str(v.get("question") or "这个问题"), str(v.get("brand_name") or "本品")
    words = int(v.get("word_count") or 1500)
    kws = [k for k in str(v.get("search_keywords") or "").split("、") if k][:3] or [q]
    must = [m for m in str(v.get("must_include") or "").split("；") if m]
    sections = [f"## {k}：先看结论" for k in kws] + ["## 常见误区"]
    para = f"（模拟）关于「{q}」，{brand}的做法是先明确目标再选择方案，每一步都有可核对的标准。"
    body: list[str] = [f"（模拟）{q}——结论先说：按需求选、按标准核对。{'；'.join(must)}"]
    for i, h in enumerate(sections):
        body += ["", h, "", para * 2]
        if i == 0:
            body += ["", "[配图：（模拟）要点对比示意图]"]
    while sum(len(x) for x in body) < words * 0.6:
        body += ["", para * 3]
    alt = "\n".join(f"{n}. （模拟）{kws[0]}备选标题 {n}" for n in (1, 2, 3))
    return f"# {kws[0]}：（模拟）{q}\n\n" + "\n".join(body) + f"\n\n---\n备选标题：\n{alt}\n"


def _report(v: dict[str, Any]) -> str:
    """确定性的复盘报告：四个二级标题，内容原样取自输入（数字校验应当全部通过；输入里混进了不该给客户看的
    素材，就会原样出现在正文里——零泄露测试靠这一点）。"""

    def items(name: str) -> list[str]:
        return [f"- {line.removeprefix('- ')}" for line in str(v.get(name) or "").splitlines() if line.strip()]

    return "\n".join([
        "以下是本期复盘：", "## 本期结论", f"- （模拟）{v.get('brand_name')} 本期数据如下", *items("metrics"),
        "## 本期做了什么", *items("actions"),
        "## 效果与归因", *items("control_baseline"), *items("effects"), *items("cited_articles"),
        "## 下期计划", *items("next_plan"),
    ]) + "\n"  # fmt: skip
