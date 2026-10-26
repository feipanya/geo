"""复盘报告（G-01 / G-02，《开发执行方案》§6 M5 第 5 批，《Prompt 设计规范》§3.8）。

- 数据快照：起草时把用到的数字整份算好存进 report.data_snapshot；预览、PPT、数字校验、客户端都只读快照，
  已发布的报告不随后续人工校正变动（《技术方案》§9）
- 起草：先在一个已提交的事务里算快照，再在事务外调用模型（不持有数据库连接），最后写初稿
- 模型输入全部由快照拼成文字（比率都写 x/n），也存进快照：改稿后的数字校验对照的就是这一份
- 下期计划素材只给模型与审阅人：检索词只给数量、不给词本身，未发布文章的标题不进素材——报告是要给客户看的
- 两项校验（数字、工具痕迹）只标出来给审阅人看，不自动拒绝；读取时按当前正文现算
- 状态：generating → draft →（标记已审）reviewed →（发布）published；failed。已审的改稿退回 draft，
  已发布的不能改；同一周期发布新版本时旧的已发布版本自动撤回
"""

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.storage import get_storage
from app.core.timeutil import BIZ_TZ, biz_date, utcnow
from app.db.models import Article, ArticleUrl, Brand, PlatformDict, Question, RawAnswer, Report, Workspace
from app.db.session import workspace_session
from app.llm import gateway
from app.llm.base import LLMError
from app.services import analysis, competition, delivery, effect, jobs, metrics, operation
from app.services.audit import Action, Actor, record
from app.services.metrics import Counts, Filters

MAX_DAYS = 92
EFFECT_LOOKBACK_DAYS = 60  # 效果：周期结束前 60 天内发布的文章
MAX_EFFECTS = 10
MAX_CITED = 10
TOP_COMPETITORS = 5
TOP_QUESTIONS = 5
SECTIONS = ("本期结论", "本期做了什么", "效果与归因", "下期计划")
EDITABLE = ("draft", "reviewed")
RATE_LABELS = {"mention_rate": "提及率", "top1_rate": "Top1 率", "top3_rate": "Top3 率", "top10_rate": "Top10 率",
               "negative_rate": "负面率"}  # fmt: skip
SENTIMENT_LABELS = {"positive": "正面", "neutral": "中性", "negative": "负面"}
REASON_LABELS = {"significant": "显著", "within_noise": "不显著（在正常波动范围内）",
                 "insufficient_samples": "样本不足，不能判断", "no_data": "缺少一边的数据"}  # fmt: skip
CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低，仅供参考"}  # 原样进正文：不给客户英文枚举值
QUADRANT_LABELS = {"ideal": "被引用且带出品牌", "cited_no_brand": "被引用但没带出品牌",
                   "found_not_cited": "被搜到但没被引用", "not_found": "没被搜到"}  # fmt: skip
TASK_LABELS = {"operation_suggestion": "运营建议", "keyword_gap": "内容缺口", "negative_keyword": "负面应对"}
# 工具痕迹（白标，口径 6）：系统名、数据供应商、模型与厂商名。客户被监测的 AI 平台名不算（见 trace_words）
TRACE_WORDS = ("GEO", "模力", "molizhishu", "mlgeo", "Claude", "Anthropic", "Sonnet", "Opus", "Haiku", "GPT",
               "OpenAI", "prompt", "提示词", "大模型生成")  # fmt: skip


class ReportError(Exception):
    """给任务与报告看的失败原因。"""


# ---- 周期与起草入口 ------------------------------------------------------------------------


def validate_period(start: date, end: date, today: date | None = None) -> None:
    today = today or biz_date()
    if end < start:
        raise Unprocessable("结束日期不能早于开始日期", code="BAD_PERIOD")
    if end > today:
        raise Unprocessable("周期不能晚于今天", code="FUTURE_PERIOD")
    if (end - start).days + 1 > MAX_DAYS:
        raise Unprocessable(f"一份报告的周期不超过 {MAX_DAYS} 天", code="PERIOD_TOO_LONG")


def default_title(brand_name: str, start: date, end: date) -> str:
    return f"{brand_name} 复盘报告（{start.isoformat()} 至 {end.isoformat()}）"


@dataclass(frozen=True)
class Started:
    report_id: int
    job_id: int
    task_id: str


def start(
    workspace_id: int, brand_id: int, start_day: date, end_day: date, *, platforms: list[str] | None,
    title: str | None, user_id: int | None, origin: str = "manual",
) -> Started:  # fmt: skip
    """建一行 generating（版本号顺延）并建异步任务；派发 Celery 由调用方在拿到 id 之后做。"""
    validate_period(start_day, end_day)
    if jobs.active("report_generate", workspace_id, brand_id=brand_id, period=_period_key(start_day, end_day)):
        raise Conflict("这个周期的报告正在起草", code="JOB_RUNNING")
    with workspace_session(workspace_id) as s, s.begin():
        brand = s.get(Brand, brand_id)
        if brand is None or brand.deleted_at is not None:
            raise NotFound()
        if platforms:
            known = set(s.scalars(select(PlatformDict.code).where(PlatformDict.code.in_(platforms))))
            if unknown := sorted(set(platforms) - known):
                raise Unprocessable(f"未知的平台：{'、'.join(unknown)}", code="BAD_PLATFORM")
        version = (
            s.scalar(select(func.max(Report.version)).where(
                Report.brand_id == brand_id, Report.period_start == start_day, Report.period_end == end_day))
            or 0
        ) + 1  # fmt: skip
        report = Report(workspace_id=workspace_id, brand_id=brand_id, period_start=start_day, period_end=end_day,
                        platform_codes=sorted(set(platforms)) if platforms else None, version=version,
                        title=(title or "").strip() or default_title(brand.name, start_day, end_day),
                        status="generating", origin=origin, created_by=user_id)  # fmt: skip
        s.add(report)
        try:
            s.flush()
        except IntegrityError as exc:  # uq_report_version：同一周期并发起草
            raise Conflict("这个周期的报告正在起草", code="JOB_RUNNING") from exc
        report_id = report.id
    job = jobs.create("report_generate", workspace_id=workspace_id, created_by=user_id,
                      params={"report_id": report_id, "brand_id": brand_id,
                              "period": _period_key(start_day, end_day)})  # fmt: skip
    with workspace_session(workspace_id) as s, s.begin():
        s.get(Report, report_id).job_id = job.id
    return Started(report_id, job.id, str(job.public_id))


def _period_key(start_day: date, end_day: date) -> str:
    return f"{start_day.isoformat()}/{end_day.isoformat()}"


# ---- 数据快照 ------------------------------------------------------------------------------


def _rate(c: Counts, name: str) -> dict[str, Any]:
    x, n = c.rate(name)
    return {"x": x, "n": n, "value": metrics.ratio(x, n)}


def _platform_row(code: str, name: str, c: Counts) -> dict[str, Any]:
    return {"code": code, "name": name, "answers": c.n, "incomplete": c.incomplete,
            "mention_rate": _rate(c, "mention_rate"), "top3_rate": _rate(c, "top3_rate"),
            "negative_rate": _rate(c, "negative_rate"), "avg_rank": c.avg_rank}  # fmt: skip


def build_snapshot(s: Session, report: Report) -> dict[str, Any]:
    brand = s.get(Brand, report.brand_id)
    start_day, end_day = report.period_start, report.period_end
    days = (end_day - start_day).days + 1
    plats = tuple(report.platform_codes) if report.platform_codes else None
    f = Filters(brand.id, start_day, end_day, platforms=plats)
    prev_f = f.shifted(days)
    cur, prev = metrics.total(s, f), metrics.total(s, prev_f)
    th = metrics.thresholds(report.workspace_id)
    names = dict(s.execute(select(PlatformDict.code, PlatformDict.name)).all())

    rates = {}
    for name in metrics.RATE_NAMES:
        x1, n1 = cur.rate(name)
        x2, n2 = prev.rate(name)
        ch = metrics.compare(x1, n1, x2, n2, th)
        rates[name] = {"label": RATE_LABELS[name], "x": x1, "n": n1, "value": metrics.ratio(x1, n1),
                       "previous": {"x": x2, "n": n2, "value": metrics.ratio(x2, n2)}, "change_pp": ch.change_pp,
                       "significant": ch.significant, "direction": ch.direction, "reason": ch.reason}  # fmt: skip
    by_platform = [_platform_row(p, names.get(p, p), c)
                   for (p,), c in sorted(metrics.aggregate(s, f, ["platform_code"]).items()) if c.n]  # fmt: skip
    platform_codes = list(plats) if plats else [row["code"] for row in by_platform]

    ctl_f = Filters(brand.id, start_day, end_day, ("control",), plats)
    ctl, ctl_prev = metrics.total(s, ctl_f), metrics.total(s, ctl_f.shifted(days))
    control = None
    if ctl.n:
        ch = metrics.compare(*ctl.rate("mention_rate"), *ctl_prev.rate("mention_rate"), th)
        control = {**_platform_row("control", "对照组", ctl), "previous_mention_rate": _rate(ctl_prev, "mention_rate"),
                   "change_pp": ch.change_pp}  # fmt: skip

    board, total = competition.ranking_board(s, f)
    competitors = [
        {"name": brand.name if b.kind == "own" else b.name, "kind": b.kind,
         "appearance": {"x": b.answers, "n": total.n, "value": metrics.ratio(b.answers, total.n)},
         "avg_rank": b.avg_rank, "top1": b.top1, "top3": b.top3}
        for b in board[:TOP_COMPETITORS]
    ]  # fmt: skip

    warmup = Filters(brand.id, start_day - timedelta(days=6), end_day, platforms=plats)  # 7 日滚动要往前多取 6 天
    daily = {k[0]: c for k, c in metrics.aggregate(s, warmup, ["run_date"]).items()}
    span = [start_day + timedelta(days=i) for i in range(days)]
    roll = metrics.rolling(daily, span)
    trend = [{"run_date": d.isoformat(), "answers": daily.get(d, Counts()).n,
              "mention_rate": _rate(daily.get(d, Counts()), "mention_rate"),
              "rolling_mention_rate": _rate(roll[d], "mention_rate")} for d in span]  # fmt: skip
    breaks = sorted({b.run_date.isoformat() for b in metrics.data_breaks(s, brand.id, start_day, end_day)})

    urls = s.scalars(
        select(ArticleUrl).where(ArticleUrl.brand_id == brand.id, ArticleUrl.published_at.is_not(None))
        .order_by(ArticleUrl.published_at.desc(), ArticleUrl.id.desc())
    ).all()  # fmt: skip
    actions = [{"title": au.title, "url": au.url, "platform_type": au.platform_type,
                "published": effect.published_day(au).isoformat()}
               for au in urls if start_day <= effect.published_day(au) <= end_day]  # fmt: skip
    effects = []
    lookback = end_day - timedelta(days=EFFECT_LOOKBACK_DAYS - 1)
    for au in [au for au in urls if lookback <= effect.published_day(au) <= end_day][:MAX_EFFECTS]:
        ba = effect.before_after(s, brand.id, au, biz_date())
        if ba is None:
            continue
        effects.append({
            "title": au.title, "url": au.url, "published": ba.published.isoformat(), "scope": ba.scope,
            "before": _rate(ba.before.counts, "mention_rate"), "after": _rate(ba.after.counts, "mention_rate"),
            "observed_days": ba.observed_days, "change_pp": ba.change.change_pp,
            "control_change_pp": ba.control_change_pp, "net_change_pp": ba.net_change_pp,
            "confidence": ba.confidence, "reasons": ba.reasons,
        })  # fmt: skip

    by_url: dict[int, list] = defaultdict(list)
    for r in analysis.article_reference_rows(s, brand.id, start_day, end_day, metrics.CUSTOMER_TIERS):
        if plats is None or r.platform_code in plats:
            by_url[r.article_url_id].append(r)
    titled = {au.id: au for au in s.scalars(select(ArticleUrl).where(ArticleUrl.id.in_(list(by_url))))}
    cited = []
    for url_id, rows in by_url.items():
        st = analysis.citation_stats(rows, cur.n)
        au = titled[url_id]
        cited.append({"title": au.title, "url": au.url, "referenced": st.referenced, "cited": st.cited,
                      "cited_with_mention": st.cited_with_mention})  # fmt: skip
    cited.sort(key=lambda c: (-c["cited"], -c["referenced"], c["url"]))

    snapshot: dict[str, Any] = {
        "schema": 1,
        "brand": {"id": brand.id, "name": brand.name},
        "period": {"start": start_day.isoformat(), "end": end_day.isoformat(), "days": days},
        "previous_period": {"start": prev_f.start.isoformat(), "end": prev_f.end.isoformat()},
        "platforms": [{"code": c, "name": names.get(c, c)} for c in platform_codes],
        "metrics": {
            "answers": cur.n,
            "previous_answers": prev.n,
            "incomplete": cur.incomplete,
            "rates": rates,
            "avg_rank": {"value": cur.avg_rank, "previous": prev.avg_rank, "n": cur.mentioned},
            "sentiment": {
                k: {"x": cur.sentiment[k], "n": cur.mentioned, "value": metrics.ratio(cur.sentiment[k], cur.mentioned)}
                for k in metrics.SENTIMENTS
            },
        },  # fmt: skip
        "by_platform": by_platform,
        "control": control,
        "competitors": competitors,
        "trend": trend,
        "breaks": breaks,
        "actions": actions,
        "effects": effects,
        "cited": cited[:MAX_CITED],
        "next_plan": _next_plan(s, f),
    }
    snapshot["llm_inputs"] = llm_inputs(snapshot)
    return snapshot


def _next_plan(s: Session, f: Filters) -> dict[str, Any]:
    """下期计划素材（只给模型与审阅人）。问题只取客户自己的监测问题（客户视图里本来就能看到），不含对照组；
    检索词只给数量，不给词本身；内容任务只给类型计数，不给未发布的标题。"""
    texts = dict(s.execute(select(Question.id, Question.text).where(Question.brand_id == f.brand_id)).all())
    overall = analysis.quadrant_counts(s, f).get(None, dict.fromkeys(analysis.QUADRANTS, 0))
    worst: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for qid, cells in analysis.quadrant_counts(s, f, "question_id").items():
        for quad in ("not_found", "found_not_cited", "cited_no_brand"):
            if cells[quad]:
                worst[quad].append((cells[quad], qid))
    questions = {quad: [texts.get(qid, "") for _, qid in sorted(rows, key=lambda r: (-r[0], r[1]))[:TOP_QUESTIONS]]
                 for quad, rows in worst.items()}  # fmt: skip
    tasks = Counter(
        s.scalars(select(Article.source_type).where(
            Article.brand_id == f.brand_id, Article.deleted_at.is_(None), Article.status.in_(("draft", "rejected")),
            Article.source_type.in_(operation.TASK_SOURCES)))
    )  # fmt: skip
    gaps, _ = analysis.keyword_gaps(s, f)
    gap_questions = Counter(q for g in gaps for q in g.question_ids)
    negatives = competition.keyword_tags(s, f, limit=5)["negative"]
    return {
        "quadrants": overall,
        "questions": questions,
        "open_tasks": {k: tasks.get(k, 0) for k in operation.TASK_SOURCES},
        "gap_count": len(gaps),
        "gap_questions": [texts.get(q, "") for q, _ in gap_questions.most_common(TOP_QUESTIONS)],
        "negative_words": [{"word": t.keyword, "count": t.count, "previous": t.previous} for t in negatives],
    }


# ---- 模型输入（全部由快照拼成文字） --------------------------------------------------------------


def pct(r: dict[str, Any] | None) -> str:
    if not r or not r["n"]:
        return "无数据"
    return f"{r['value'] * 100:.1f}%（{r['x']}/{r['n']}）"


def pp(v: float | None) -> str:
    return "—" if v is None else f"{v:+.1f} 个百分点"


def llm_inputs(snap: dict[str, Any]) -> dict[str, str | None]:
    m = snap["metrics"]
    period, prev = snap["period"], snap["previous_period"]
    lines = [f"有效回答 {m['answers']} 条（上期 {m['previous_answers']} 条）"
             + ("；本期有平台没跑完，数据不完整" if m["incomplete"] else "")]  # fmt: skip
    for r in m["rates"].values():
        lines.append(f"{r['label']}：本期 {pct(r)}，上期 {pct(r['previous'])}，变化 {pp(r['change_pp'])}，"
                     f"{REASON_LABELS[r['reason']]}")  # fmt: skip
    ar = m["avg_rank"]
    if ar["value"] is not None:
        prev_rank = f"，上期 {ar['previous']}" if ar["previous"] is not None else ""
        lines.append(f"平均排名（被提及时的名次，越小越好）：本期 {ar['value']}（{ar['n']} 条提及）{prev_rank}")
    lines.append("情感（分母是提及本品的回答）：" + "、".join(
        f"{SENTIMENT_LABELS[k]} {pct(v)}" for k, v in m["sentiment"].items()))  # fmt: skip

    breakdown = "\n".join(
        f"{p['name']}：回答 {p['answers']} 条，提及率 {pct(p['mention_rate'])}，Top3 率 {pct(p['top3_rate'])}，"
        f"负面率 {pct(p['negative_rate'])}，平均排名 {p['avg_rank'] if p['avg_rank'] is not None else '—'}"
        + ("（数据不完整）" if p["incomplete"] else "")
        for p in snap["by_platform"]
    )  # fmt: skip
    ctl = snap["control"]
    control = (
        f"对照组（不做优化的同类问题，用来扣除大盘波动）本期提及率 {pct(ctl['mention_rate'])}，"
        f"上期 {pct(ctl['previous_mention_rate'])}，变化 {pp(ctl['change_pp'])}"
        if ctl else "本期对照组没有数据，无法扣除大盘波动"
    )  # fmt: skip
    comps = "\n".join(
        f"{c['name']}{'（本品）' if c['kind'] == 'own' else ''}：出现在 {pct(c['appearance'])} 的回答里，"
        f"平均排名 {c['avg_rank'] if c['avg_rank'] is not None else '—'}，排第一 {c['top1']} 次、前三 {c['top3']} 次"
        for c in snap["competitors"]
    )  # fmt: skip
    actions = (
        f"本期发布 {len(snap['actions'])} 篇：\n" + "\n".join(
            f"- 《{a['title'] or a['url']}》（{a['published']} 发布）" for a in snap["actions"])
        if snap["actions"] else "本期没有发布内容"
    )  # fmt: skip
    effects = "\n".join(
        f"- 《{e['title'] or e['url']}》（{e['published']} 发布）：发文前提及率 {pct(e['before'])}，"
        f"发文后 {pct(e['after'])}，变化 {pp(e['change_pp'])}；对照组同期变化 {pp(e['control_change_pp'])}；"
        f"扣除对照组后净变化 {pp(e['net_change_pp'])}；"
        f"置信度{CONFIDENCE_LABELS[e['confidence']]}（{'；'.join(e['reasons'])}）"
        for e in snap["effects"]
    ) or "没有可评估效果的已发布内容"  # fmt: skip
    cited = "\n".join(
        f"- 《{c['title'] or c['url']}》：被 AI 搜到 {c['referenced']} 次，被引用 {c['cited']} 次，"
        f"其中带出品牌 {c['cited_with_mention']} 次"
        for c in snap["cited"]
    ) or "本期没有已发布内容被 AI 搜到或引用"  # fmt: skip
    plan = snap["next_plan"]
    q = plan["quadrants"]
    plan_lines = [
        "本期回答按我方内容的表现分：" + "、".join(f"{QUADRANT_LABELS[k]} {q[k]} 条" for k in analysis.QUADRANTS)
    ]
    for quad, items in plan["questions"].items():
        if items:
            plan_lines.append(f"{QUADRANT_LABELS[quad]}最多的问题：" + "；".join(items))
    open_tasks = "、".join(f"{TASK_LABELS[k]} {n} 个" for k, n in plan["open_tasks"].items() if n)
    plan_lines.append(f"待完成的内容任务：{open_tasks}" if open_tasks else "没有待完成的内容任务")
    if plan["gap_count"]:
        plan_lines.append(f"AI 常用但还没有我方内容覆盖的搜索方向 {plan['gap_count']} 个，涉及的问题："
                          + "；".join(plan["gap_questions"]))  # fmt: skip
    if plan["negative_words"]:
        plan_lines.append("AI 回答里对本品的负面评价词：" + "、".join(
            f"「{w['word']}」{w['count']} 次（上期 {w['previous']} 次）" for w in plan["negative_words"]))  # fmt: skip
    names = [p["name"] for p in snap["platforms"]]
    return {
        "brand_name": snap["brand"]["name"],
        "period": f"{period['start']} 至 {period['end']}（{period['days']} 天），"
        f"对比上期 {prev['start']} 至 {prev['end']}",
        "platforms": f"{'、'.join(names)}（共 {len(names)} 个平台）" if names else None,
        "metrics": "\n".join(lines),
        "platform_breakdown": breakdown or None,
        "competitors": comps or None,
        "control_baseline": control,
        "actions": actions,
        "effects": effects,
        "cited_articles": cited,
        "next_plan": "\n".join(plan_lines),
    }


# ---- 模型输出与两项校验 ------------------------------------------------------------------------

_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.M)


def parse_output(text: str) -> str:
    """只认四个固定的二级标题、顺序不变；标题前的前言丢掉。不合格按失败处理，不把半残结果交给审阅人。"""
    text = text.strip().removeprefix("```markdown").removeprefix("```").removesuffix("```").strip()
    found = [m.group(1) for m in _HEADING.finditer(text)]
    if found != list(SECTIONS):
        raise ReportError(f"模型输出不合格：二级标题应为 {' / '.join(SECTIONS)}，实际是 {' / '.join(found) or '没有'}")
    first = _HEADING.search(text)
    return text[first.start() :].strip() + "\n"


_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_LIST_MARKER = re.compile(r"^\s*\d+[.、)）]\s", re.M)


def _normalized(token: str) -> str:
    try:
        return format(Decimal(token).normalize(), "f")
    except InvalidOperation:
        return token


def numbers_in(text: str) -> set[str]:
    return {_normalized(t) for t in _NUMBER.findall(re.sub(r"(?<=\d),(?=\d{3})", "", text))}


def check_numbers(content: str, inputs: dict[str, Any]) -> list[dict[str, str]]:
    """正文里找不到出处的数字：整数、小数、百分数都按数值比（去掉千分位、不计正负号）；列表序号不算。"""
    allowed = numbers_in("\n".join(str(v) for v in inputs.values() if v))
    body = _LIST_MARKER.sub(" ", re.sub(r"(?<=\d),(?=\d{3})", "", content))
    out, seen = [], set()
    for m in _NUMBER.finditer(body):
        value = _normalized(m.group())
        if value in allowed or value in seen:
            continue
        seen.add(value)
        out.append({"value": m.group(), "context": _context(body, m.start(), m.end())})
    return out


def trace_words(platform_names: list[str], model: str | None) -> list[str]:
    words = list(TRACE_WORDS)
    if model:
        words += [w for w in re.split(r"[/:]", model) if len(w) >= 3]
    monitored = [n.lower() for n in platform_names]
    return [w for w in words if not any(w.lower() in n for n in monitored)]


def check_traces(content: str, words: list[str]) -> list[dict[str, str]]:
    out = []
    for w in words:
        m = re.search(re.escape(w), content, re.I)
        if m:
            out.append({"word": w, "context": _context(content, m.start(), m.end())})
    return out


def _context(text: str, start_at: int, end_at: int, width: int = 16) -> str:
    left, right = max(start_at - width, 0), min(end_at + width, len(text))
    return ("…" if left else "") + text[left:right].replace("\n", " ") + ("…" if right < len(text) else "")


@dataclass(frozen=True)
class Checks:
    numbers: list[dict[str, str]]
    traces: list[dict[str, str]]


def checks_of(report: Report) -> Checks | None:
    if not report.content_md or not report.data_snapshot:
        return None
    snap = report.data_snapshot
    names = [p["name"] for p in snap.get("platforms", [])]
    return Checks(numbers=check_numbers(report.content_md, snap.get("llm_inputs") or {}),
                  traces=check_traces(report.content_md, trace_words(names, report.model)))  # fmt: skip


# ---- 起草（异步任务体） ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    report_id: int
    chars: int


def generate(workspace_id: int, report_id: int) -> Outcome:
    try:
        return _generate(workspace_id, report_id)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ReportError | LLMError) else f"处理出错：{type(exc).__name__}"
        with workspace_session(workspace_id) as s, s.begin():
            report = s.get(Report, report_id)
            if report is not None and report.status == "generating":
                report.status, report.error, report.updated_at = "failed", reason[:500], utcnow()
        raise


def _generate(workspace_id: int, report_id: int) -> Outcome:
    with workspace_session(workspace_id) as s, s.begin():
        report = s.get(Report, report_id)
        if report is None or report.status != "generating":
            raise ReportError("报告不存在或已不在起草中")
        snapshot = build_snapshot(s, report)
        report.data_snapshot, report.data_as_of = snapshot, utcnow()
        inputs = snapshot["llm_inputs"]
    result = gateway.run("report", inputs, workspace_id=workspace_id, ref=("report", report_id))
    body = parse_output(result.text)
    with workspace_session(workspace_id) as s, s.begin():
        report = s.get(Report, report_id)
        if report is None or report.status != "generating":
            raise ReportError("起草期间报告状态变了，结果没有写入")
        report.draft_md = report.content_md = body
        report.model, report.prompt_version = f"{result.provider}/{result.model}", result.prompt_version
        report.status, report.error, report.updated_at = "draft", None, utcnow()
    return Outcome(report_id, len(body))


# ---- 改稿、审阅、发布 ------------------------------------------------------------------------------


def edit(s: Session, report: Report, *, title: str | None, content_md: str | None) -> None:
    if report.status not in EDITABLE:
        raise Conflict("已发布的报告不能改，要改先撤回" if report.status == "published" else "报告还没有可改的稿子",
                       code="NOT_EDITABLE")  # fmt: skip
    if title is not None:
        if not title.strip():
            raise Unprocessable("标题不能为空", code="EMPTY_TITLE")
        report.title = title.strip()
    if content_md is not None:
        report.content_md = content_md
    if report.status == "reviewed":  # 已审的改稿退回草稿，要重新审
        report.status, report.reviewed_by, report.reviewed_at = "draft", None, None
    report.updated_at = utcnow()


def review(s: Session, report: Report, actor: Actor) -> None:
    if report.status != "draft":
        raise Conflict("只有草稿能标记已审", code="NOT_DRAFT")
    if not (report.content_md or "").strip():
        raise Unprocessable("正文是空的", code="EMPTY_CONTENT")
    report.status, report.reviewed_by, report.reviewed_at = "reviewed", actor.user_id, utcnow()
    report.updated_at = utcnow()
    _audit(Action.REPORT_REVIEW, actor, report)


def publish(s: Session, report: Report, actor: Actor) -> list[int]:
    """须已审。PPTX 在发布时生成一次存起来：之后客户拿到的就是这一份。返回被自动撤回的旧版本 id。"""
    if report.status != "reviewed":
        raise Conflict("报告要先标记已审才能发布", code="NOT_REVIEWED")
    pptx = render_pptx(report)
    key = f"reports/{report.workspace_id}/{report.id}-v{report.version}-{hashlib.sha256(pptx).hexdigest()[:12]}.pptx"
    get_storage().put(key, pptx, PPTX_TYPE)
    same_period = (Report.brand_id == report.brand_id, Report.period_start == report.period_start,
                   Report.period_end == report.period_end)  # fmt: skip
    replaced = s.scalars(select(Report).where(*same_period, Report.status == "published", Report.id != report.id)).all()
    for old in replaced:
        old.status, old.updated_at = "reviewed", utcnow()
    report.status, report.pptx_oss_key, report.published_at, report.updated_at = "published", key, utcnow(), utcnow()
    _audit(Action.REPORT_PUBLISH, actor, report, replaced=[r.id for r in replaced])
    return [r.id for r in replaced]


def publish_by_id(workspace_id: int, report_id: int, actor: Actor) -> list[int]:
    """自己开会话并提交：发布后要派发推送任务，任务读到的必须是已提交的「已发布」。"""
    with workspace_session(workspace_id) as s, s.begin():
        report = s.get(Report, report_id)
        if report is None:
            raise NotFound()
        return publish(s, report, actor)


def withdraw(s: Session, report: Report, actor: Actor) -> None:
    if report.status != "published":
        raise Conflict("只有已发布的报告能撤回", code="NOT_PUBLISHED")
    report.status, report.updated_at = "reviewed", utcnow()
    _audit(Action.REPORT_WITHDRAW, actor, report)


def _audit(action: Action, actor: Actor, report: Report, **extra: Any) -> None:
    record(action, actor, workspace_id=report.workspace_id, object_type="report", object_id=report.id,
           detail={"brand_id": report.brand_id, "period": _period_key(report.period_start, report.period_end),
                   "version": report.version, **extra})  # fmt: skip


PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


# ---- 按周期定时起草（G-06） ----------------------------------------------------------------------

SCHEDULED_STATUSES = ("trial", "active")  # 暂停、终止、归档的客户不起草（不花模型费）


def due_period(cycle: str, today: date) -> tuple[date, date]:
    """最近一个已经结束的完整周期：每周 = 上周一至周日，每月 = 上个月。"""
    if cycle == "weekly":
        monday = today - timedelta(days=today.weekday())
        return monday - timedelta(days=7), monday - timedelta(days=1)
    first = today.replace(day=1)
    last = first - timedelta(days=1)
    return last.replace(day=1), last


@dataclass(frozen=True)
class Scheduled:
    workspace_id: int
    workspace_name: str
    cycle: str
    started: list[tuple[str, Started]]  # (品牌名, 起草)


def schedule_due(today: date | None = None) -> list[Scheduled]:
    """`schedule-reports`（每天一次）：开了报告周期的试用 / 正式客户，最近一个完整周期还没有报告（失败的不算）、
    期内有回答的品牌，以 origin = scheduled 起草。已经有了就跳过：漏跑一天第二天补上，重复跑不会多起草。
    只起草，不发布、不推送（口径 2）。派发 Celery 由调用方做。"""
    today = today or biz_date()
    out = []
    for ws_id, cycle in sorted(delivery.report_cycles().items()):
        start_day, end_day = due_period(cycle, today)
        with workspace_session(ws_id) as s:
            ws = s.get(Workspace, ws_id)
            if ws is None or ws.deleted_at is not None or ws.status not in SCHEDULED_STATUSES:
                continue
            brands = s.execute(select(Brand.id, Brand.name).where(Brand.deleted_at.is_(None), Brand.is_active)
                               .order_by(Brand.id)).all()  # fmt: skip
            todo = []
            for brand_id, brand_name in brands:
                exists = s.scalar(select(func.count()).select_from(Report).where(
                    Report.brand_id == brand_id, Report.period_start == start_day, Report.period_end == end_day,
                    Report.status != "failed"))  # fmt: skip
                in_period = RawAnswer.run_date.between(start_day, end_day)
                has_data = s.scalar(select(RawAnswer.id).where(RawAnswer.brand_id == brand_id, in_period).limit(1))
                if not exists and has_data:
                    todo.append((brand_id, brand_name))
            name = ws.name
        started = []
        for brand_id, brand_name in todo:
            try:
                started.append((brand_name, start(ws_id, brand_id, start_day, end_day, platforms=None, title=None,
                                                  user_id=None, origin="scheduled")))  # fmt: skip
            except Conflict:
                continue  # 同一周期正在起草（手动起草撞上了）
        if started:
            out.append(Scheduled(ws_id, name, cycle, started))
    return out


def filename(report: Report) -> str:
    """只用 ASCII：Content-Disposition 里的中文文件名各浏览器处理不一。"""
    return f"report-{report.period_end:%Y%m%d}-v{report.version}.pptx"


def download_headers(report: Report) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename(report)}"', "Cache-Control": "private, no-store"}


def as_of_text(report: Report) -> str | None:
    return report.data_as_of.astimezone(BIZ_TZ).strftime("%Y-%m-%d %H:%M") if report.data_as_of else None


# ---- PPTX ------------------------------------------------------------------------------------------


def render_pptx(report: Report) -> bytes:
    """按快照与当前终稿现生成（草稿下载、发布时存档都走这里）。交付品牌与 logo 取当前设置。"""
    from app.services import report_pptx  # 只在生成时才加载 python-pptx 与 Pillow

    if not report.data_snapshot:
        raise Conflict("报告还没有起草完成", code="NOT_READY")
    d = delivery.resolve(report.workspace_id)
    logo = delivery.read_logo(d.logo_key)[0] if d.logo_key else None
    return report_pptx.render(title=report.title, brand_name=report.data_snapshot["brand"]["name"],
                              delivery_name=d.name, logo=logo, snapshot=report.data_snapshot,
                              content_md=report.content_md or "", as_of=as_of_text(report))  # fmt: skip


def stored_pptx(report: Report) -> bytes:
    """已发布报告存下的那一份：客户拿到的与发布时审过的一致（之后换了交付品牌也不变）。"""
    return get_storage().read(report.pptx_oss_key) if report.pptx_oss_key else render_pptx(report)


def effective_status(report: Report) -> tuple[str, str | None]:
    """起草任务被清理（Worker 中途退出、超时）后报告还停在 generating：按任务状态显示为失败。"""
    if report.status == "generating" and report.job_id and jobs.status_of(report.job_id) in ("failed", "succeeded"):
        return "failed", report.error or "起草任务中断，可以重新起草"
    return report.status, report.error
