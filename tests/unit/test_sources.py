"""B-19 信源三色判定规则（纯函数）。"""

from app.core.urlnorm import normalize_url
from app.services.monitoring.sources import OwnedRule, SourceClassifier, domain_matches


def _clf(**kw) -> SourceClassifier:
    return SourceClassifier(
        articles=kw.get("articles", {}), owned=kw.get("owned", ()), competitor_domains=frozenset(kw.get("comp", ()))
    )


def test_domain_matches_subdomains_but_not_lookalikes():
    assert domain_matches("example.com", "example.com")
    assert domain_matches("m.example.com", "example.com")
    assert not domain_matches("badexample.com", "example.com")
    assert not domain_matches("example.com.cn", "example.com")


def test_url_prefix_limits_to_account_path():
    rule = OwnedRule("zhihu.com", normalize_url("https://www.zhihu.com/people/lebonta"))
    clf = _clf(owned=(rule,))
    assert clf.classify(normalize_url("https://zhihu.com/people/lebonta/posts"))[0] == "own"
    assert clf.classify(normalize_url("https://zhihu.com/people/lebonta?x=1"))[0] == "own"
    assert clf.classify(normalize_url("https://zhihu.com/people/lebonta2"))[0] == "third"  # 路径边界
    assert clf.classify(normalize_url("https://zhihu.com/question/1"))[0] == "third"


def test_precedence_article_then_owned_then_competitor():
    url = normalize_url("https://zhuanlan.zhihu.com/p/42")
    clf = _clf(articles={url: 7}, owned=(OwnedRule("example.com", None),), comp={"zhihu.com", "example.com"})
    assert clf.classify(url) == ("own", 7)  # 登记过的文章优先，即便域名也在竞品清单里
    assert clf.classify(normalize_url("https://www.example.com/a")) == ("own", None)  # 自有优先于竞品
    assert clf.classify(normalize_url("https://zhuanlan.zhihu.com/p/43")) == ("competitor", None)
    assert clf.classify(normalize_url("https://news.qq.com/a")) == ("third", None)
