"""改写模式分析（E-02）的纯逻辑：模式识别、跨平台重合度、规则结论的样本门槛。"""

from collections import namedtuple

from app.services import rewrites

Row = namedtuple("Row", "platform_code answer_id question_id keyword")
OWN, COMP = ["乐朋塔", "Lebonta"], ["竞品甲"]


def test_classify_patterns():
    hits = lambda kw, q="入门蛋白粉推荐": rewrites.classify(kw, q, OWN, COMP)  # noqa: E731
    assert hits("2026年蛋白粉推荐排行") == {"ranking", "year"}
    assert hits("lebonta 和竞品甲哪个好") == {"ranking", "own_brand", "competitor"}  # 品牌名不分大小写
    assert hits("蛋白粉 价格 对比") == {"price", "compare"}
    assert hits("入门 蛋白粉推荐？", "入门蛋白粉推荐") >= {"verbatim"}  # 去掉空白后与原问题几乎一样
    assert "verbatim" not in hits("蛋白粉", "入门蛋白粉推荐")  # 只是原问题的一小段，不算照搬
    assert hits("乳清蛋白成分") == set()


def test_overlap_and_insight_threshold():
    rows = [Row("doubao", i, 1, f"2026 蛋白粉推荐 {i}") for i in range(20)]
    rows += [Row("deepseek", 100 + i, 1, f"蛋白粉 成分 {i}") for i in range(20)]
    rows += [Row("doubao", 50, 2, "共同词"), Row("deepseek", 150, 2, "共同词"), Row("deepseek", 150, 2, "独有词")]
    report = rewrites.analyze(rows, {1: "蛋白粉推荐", 2: "问题二"}, OWN, COMP, {"doubao": "豆包"})
    doubao = next(p for p in report.platforms if p.platform_code == "doubao")
    assert (doubao.keywords, doubao.answers, doubao.counts["year"]) == (21, 21, 20)
    assert report.overlaps[2].shared == ["共同词"] and report.overlaps[2].union == 2
    assert report.overlaps[1].shared == [] and report.overlaps[1].union == 40
    assert any(s.startswith("豆包的检索词 20/21 是「带年份」") for s in report.insights)

    few = [r for r in rows if r.answer_id < 10 or 100 <= r.answer_id < 110]  # 每个平台只有 10 个词
    assert rewrites.analyze(few, {1: "蛋白粉推荐"}, OWN, COMP, {}).insights == []  # 样本不足不下结论
