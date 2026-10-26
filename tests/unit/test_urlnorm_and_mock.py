from datetime import date

import pytest

from app.core.urlnorm import host_of, normalize_url
from app.providers.base import BatchQuestion, MonitorBatch, ProviderTimeout, TaskStatus
from app.providers.mock import MockProvider, MockScenario, register_scenario, reset


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # 去 UTM、统一协议、主机名小写、去 www、去默认端口与末尾斜杠
        ("http://WWW.Example.com:443/news/1/?utm_source=ai&b=2&a=1", "https://example.com/news/1?a=1&b=2"),
        ("https://zhuanlan.zhihu.com/p/123?utm_source=wechat&utm_medium=social", "https://zhuanlan.zhihu.com/p/123"),
        # 公众号：只保留能唯一定位文章的四个参数，去锚点
        (
            "http://mp.weixin.qq.com/s?__biz=MzA1&mid=2&idx=1&sn=ab&chksm=ff&scene=21#wechat_redirect",
            "https://mp.weixin.qq.com/s?__biz=MzA1&idx=1&mid=2&sn=ab",
        ),
        ("https://www.bilibili.com/video/BV1xx?spm_id_from=333.337&vd_source=abc", "https://bilibili.com/video/BV1xx"),
        ("https://baijiahao.baidu.com/s?id=99&wfr=spider&for=pc", "https://baijiahao.baidu.com/s?id=99"),
        ("example.com/a", "https://example.com/a"),
        ("https://example.com:8443/a", "https://example.com:8443/a"),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


def test_same_article_from_different_shares_matches():
    a = "https://mp.weixin.qq.com/s?__biz=X&mid=1&idx=1&sn=s&scene=1&chksm=a"
    b = "http://mp.weixin.qq.com/s?sn=s&idx=1&mid=1&__biz=X&scene=21#rd"
    assert normalize_url(a) == normalize_url(b)


def test_short_link_resolved_only_for_known_hosts():
    seen = []

    def resolver(url):
        seen.append(url)
        return "https://www.zhihu.com/question/1?utm_source=x"

    assert normalize_url("https://t.cn/abc", resolver) == "https://zhihu.com/question/1"
    normalize_url("https://example.com/x", resolver)
    assert seen == ["https://t.cn/abc"]


def test_host_of():
    assert host_of("https://WWW.Zhihu.com:443/p/1") == "zhihu.com"


def _batch(prefix="ws1-b1-20261012-core-1"):
    return MonitorBatch(
        consumer_task_id=prefix, workspace_id=1, brand_id=1, brand_name="乐朋塔", brand_aliases=(),
        run_date=date(2026, 10, 12), mode="search", region_code=None, screenshot=1,
        questions=(BatchQuestion(1, "蛋白粉怎么选"), BatchQuestion(2, "运动后吃什么")),
        platform_codes=("doubao", "deepseek"),
    )  # fmt: skip


def test_batch_limits_enforced():
    with pytest.raises(ValueError, match="问题数"):
        MonitorBatch(**{**_batch().__dict__, "questions": tuple(BatchQuestion(i, "q") for i in range(51))})
    with pytest.raises(ValueError, match="模式"):
        MonitorBatch(**{**_batch().__dict__, "mode": "standard"})


def test_mock_is_deterministic_across_instances():
    batch = _batch()
    p1, p2 = MockProvider(), MockProvider()
    ref = p1.submit(batch)
    a1 = p1.fetch(ref, batch).answers
    a2 = p2.fetch(ref, batch).answers
    assert [a.mention_position for a in a1] == [a.mention_position for a in a2]
    assert len(a1) == 4 and all(a.cost is not None for a in a1)


def test_mock_fault_injection():
    reset()
    register_scenario("ws9-", MockScenario(timeout_but_accepted=True, fail_platforms=frozenset({"deepseek"})))
    p = MockProvider()
    batch = _batch("ws9-b1-20261012-core-1")
    with pytest.raises(ProviderTimeout):
        p.submit(batch)
    ref = p.find_by_consumer_task_id(batch.consumer_task_id)
    assert ref is not None  # 超时但已受理：按 consumerTaskId 能查到
    assert p.poll(ref).status is TaskStatus.PARTIAL_COMPLETED
    result = p.fetch(ref, batch)
    assert {a.platform_code for a in result.answers} == {"doubao"}
    assert {f.platform_code for f in result.failed} == {"deepseek"}
    reset()
