"""信源三色判定（B-19，《管理端功能设计》§4.2 ①）：🟦 我的内容 / 🟥 竞品内容 / ⬜ 第三方。

判定顺序（先命中先算）：
1. url_normalized 命中该品牌登记的文章链接（article_url）→ own，并记 matched_article_id
2. 命中自有域名清单（owned_domain）→ own。配了 url_prefix 的只认该账号路径下的链接，
   否则同域及其子域都算（如 example.com 覆盖 m.example.com）
3. 命中竞品域名（competitor.domains）→ competitor
4. 其余 → third

自有域名、竞品域名、登记文章任何一项变化，都要重算该品牌的历史信源（reclassify），
否则看板上的三色与四象限还停在旧清单上。品牌别名、竞品名单变化时，同一个入口顺带重算
历史排名里的「本品 / 已知竞品」标记（answer_brand_ranking），问答详情与竞品页才对得上。
"""

from dataclasses import dataclass

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.urlnorm import host_of, normalize_url
from app.db.models import AnswerBrandRanking, AnswerReference, ArticleUrl, Competitor, OwnedDomain, RawAnswer

OWN, COMPETITOR, THIRD = "own", "competitor", "third"


def domain_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _under_prefix(url: str, prefix: str) -> bool:
    """按路径边界匹配：/people/abc 不该覆盖 /people/abcd。"""
    return url == prefix or (url.startswith(prefix) and url[len(prefix)] in "/?")


@dataclass(frozen=True)
class OwnedRule:
    domain: str
    prefix: str | None  # 规范化后的 url_prefix

    def matches(self, url_normalized: str, host: str) -> bool:
        if self.prefix:
            return _under_prefix(url_normalized, self.prefix)
        return domain_matches(host, self.domain)


@dataclass(frozen=True)
class SourceClassifier:
    articles: dict[str, int | None]  # url_normalized → article_id
    owned: tuple[OwnedRule, ...]
    competitor_domains: frozenset[str]

    def classify(self, url_normalized: str, host: str | None = None) -> tuple[str, int | None]:
        host = host if host is not None else host_of(url_normalized)
        if url_normalized in self.articles:
            return OWN, self.articles[url_normalized]
        if any(rule.matches(url_normalized, host) for rule in self.owned):
            return OWN, None
        if any(domain_matches(host, d) for d in self.competitor_domains):
            return COMPETITOR, None
        return THIRD, None


def load_classifier(s: Session, brand_id: int) -> SourceClassifier:
    articles = dict(
        s.execute(select(ArticleUrl.url_normalized, ArticleUrl.article_id).where(ArticleUrl.brand_id == brand_id)).all()
    )
    owned = tuple(
        OwnedRule(domain, normalize_url(prefix) if prefix else None)
        for domain, prefix in s.execute(
            select(OwnedDomain.domain, OwnedDomain.url_prefix).where(OwnedDomain.brand_id == brand_id)
        )
    )
    comp: set[str] = set()
    for domains in s.scalars(
        select(Competitor.domains).where(Competitor.brand_id == brand_id, Competitor.deleted_at.is_(None))
    ):
        comp.update(d.lower() for d in domains or ())
    return SourceClassifier(articles, owned, frozenset(comp))


def reclassify(s: Session, brand_id: int) -> int:
    """按当前清单重算该品牌全部历史信源，只更新变化的行。返回更新行数。"""
    classifier = load_classifier(s, brand_id)
    rows = s.execute(
        select(
            AnswerReference.id, AnswerReference.run_date, AnswerReference.url_normalized, AnswerReference.domain,
            AnswerReference.owner_type, AnswerReference.matched_article_id,
        )
        .join(RawAnswer, (RawAnswer.id == AnswerReference.answer_id) & (RawAnswer.run_date == AnswerReference.run_date))
        .where(RawAnswer.brand_id == brand_id)
    ).all()  # fmt: skip
    changed = []
    for rid, run_date, url, host, owner_type, matched in rows:
        new_type, new_article = classifier.classify(url, host)
        if (new_type, new_article) != (owner_type, matched):
            changed.append({"id": rid, "run_date": run_date, "owner_type": new_type, "matched_article_id": new_article})
    if changed:
        s.execute(update(AnswerReference), changed)
    reclassify_rankings(s, brand_id)
    return len(changed)


def reclassify_rankings(s: Session, brand_id: int) -> int:
    """按当前的品牌名 + 别名、竞品名 + 别名重算历史排名里的 is_own / is_known_competitor（与入库同一规则）。"""
    from app.services.monitoring.ingest import load_matcher  # ingest 依赖本模块，延迟引用避免循环

    matcher = load_matcher(s, brand_id)
    key = func.lower(func.btrim(AnswerBrandRanking.brand_name))
    is_own, is_comp = key.in_(sorted(matcher.own)), key.in_(sorted(matcher.competitors))
    in_brand = select(RawAnswer.id).where(
        RawAnswer.brand_id == brand_id,
        RawAnswer.id == AnswerBrandRanking.answer_id,
        RawAnswer.run_date == AnswerBrandRanking.run_date,
    )
    stmt = (
        update(AnswerBrandRanking)
        .where(
            in_brand.exists(),
            or_(AnswerBrandRanking.is_own != is_own, AnswerBrandRanking.is_known_competitor != is_comp),
        )
        .values(is_own=is_own, is_known_competitor=is_comp)
        .execution_options(synchronize_session=False)
    )
    return s.execute(stmt).rowcount
