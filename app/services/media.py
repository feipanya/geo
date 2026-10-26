"""视频统计 + 结论式提示（D-09，《管理端功能设计》§4.2 ③）。

视频引用在各 AI 平台间分布极不均匀，只摆分布图用户看不出来，所以除了数字还按规则直接给结论：
「豆包 96% 的视频引用来自抖音，客户如有抖音账号应优先投放」。结论只在样本够的时候给（≥ MIN_REFS），
不对噪声下结论。
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.urlnorm import host_of
from app.db.models import AnswerVideo, Question
from app.services import metrics
from app.services.metrics import AE, Filters, answer_effective

MIN_REFS = 5  # 某平台视频引用少于这个数，不下「集中于某来源」的结论
CONCENTRATED = 0.6  # 最大来源占比达到它算「集中」
HEAVY_USE = 0.3  # 带视频的回答占比达到它算「视频是重要信源」

SOURCE_NAMES = {
    "douyin.com": "抖音", "iesdouyin.com": "抖音", "bilibili.com": "B站", "b23.tv": "B站", "kuaishou.com": "快手",
    "ixigua.com": "西瓜视频", "channels.weixin.qq.com": "视频号", "xiaohongshu.com": "小红书",
    "youtube.com": "YouTube", "youku.com": "优酷", "v.qq.com": "腾讯视频", "iqiyi.com": "爱奇艺",
}  # fmt: skip


def video_source(video_platform: str | None, url: str | None) -> str:
    """视频来源：供应商给了就用，没给按链接域名推断。"""
    if video_platform and video_platform.strip():
        return SOURCE_NAMES.get(video_platform.strip().lower(), video_platform.strip())
    host = host_of(url) if url else ""
    for domain, name in SOURCE_NAMES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return host or "未知来源"


@dataclass
class PlatformVideos:
    platform_code: str
    answers: int  # 有效回答数
    with_video: int  # 带视频的回答数
    refs: int  # 视频引用条数
    sources: Counter = field(default_factory=Counter)


@dataclass
class TopVideo:
    url: str | None
    title: str | None
    author: str | None
    source: str
    count: int
    platforms: list[str]


@dataclass
class VideoReport:
    platforms: list[PlatformVideos]
    sources: Counter
    top_videos: list[TopVideo]
    conclusions: list[str]


def report(s: Session, f: Filters, names: dict[str, str], top: int = 20) -> VideoReport:
    q = (
        select(AE.id, AE.platform_code, AnswerVideo.video_platform, AnswerVideo.url, AnswerVideo.title,
               AnswerVideo.author)
        .select_from(AnswerVideo)
        .join(answer_effective, (AE.id == AnswerVideo.answer_id) & (AE.run_date == AnswerVideo.run_date))
        .join(Question, Question.id == AE.question_id)
        .where(AnswerVideo.run_date.between(f.start, f.end), AE.brand_id == f.brand_id,
               AE.run_date.between(f.start, f.end), Question.tier.in_(f.tiers))
    )  # fmt: skip
    if f.platforms:
        q = q.where(AE.platform_code.in_(f.platforms))
    valid = {k[0]: c.n for k, c in metrics.aggregate(s, f, ["platform_code"]).items()}
    per: dict[str, PlatformVideos] = {p: PlatformVideos(p, n, 0, 0) for p, n in valid.items()}
    answers_with_video: dict[str, set[int]] = defaultdict(set)
    videos: dict[str, dict] = {}
    for answer_id, platform, vp, url, title, author in s.execute(q):
        src = video_source(vp, url)
        pv = per.setdefault(platform, PlatformVideos(platform, valid.get(platform, 0), 0, 0))
        pv.refs += 1
        pv.sources[src] += 1
        answers_with_video[platform].add(answer_id)
        key = url or f"{src}:{title}"
        v = videos.setdefault(key, {"url": url, "title": title, "author": author, "source": src, "count": 0,
                                    "platforms": set()})  # fmt: skip
        v["count"] += 1
        v["platforms"].add(platform)
    for p, ids in answers_with_video.items():
        per[p].with_video = len(ids)
    sources: Counter = Counter()
    for pv in per.values():
        sources.update(pv.sources)
    rows = sorted(per.values(), key=lambda pv: (-pv.refs, pv.platform_code))
    top_videos = [
        TopVideo(v["url"], v["title"], v["author"], v["source"], v["count"], sorted(v["platforms"]))
        for v in sorted(videos.values(), key=lambda v: -v["count"])[:top]
    ]
    return VideoReport(rows, sources, top_videos, conclusions(rows, names, f.days))


def conclusions(rows: list[PlatformVideos], names: dict[str, str], days: int) -> list[str]:
    """规则结论：只说有样本支撑的话，每条都指向一个投放动作。"""
    out: list[str] = []
    if not any(r.refs for r in rows):
        return [f"近 {days} 天各平台的回答都没有引用视频：短视频暂时不是这批问题的有效信源"] if rows else []
    for r in rows:
        name = names.get(r.platform_code, r.platform_code)
        if r.refs >= MIN_REFS:
            src, n = r.sources.most_common(1)[0]
            share = n / r.refs
            if share >= CONCENTRATED:
                advice = f"客户如有{src}账号，应优先在{src}投放短视频"
                out.append(f"{name} {share:.0%} 的视频引用来自{src}（{n}/{r.refs}）：{advice}")
        if r.answers and r.with_video / r.answers >= HEAVY_USE:
            out.append(f"{name} {r.with_video}/{r.answers} 的回答带视频，视频是该平台的重要信源")
        elif r.answers >= MIN_REFS * 2 and r.refs == 0:
            out.append(f"{name} 近 {days} 天 {r.answers} 条回答从不引用视频，短视频对它基本无效")
    return out
