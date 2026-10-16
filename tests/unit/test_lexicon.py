"""F-04 相似度去重：规则算法，零成本。"""

from app.services import lexicon


def test_similarity_ignores_punctuation_spaces_and_trailing_particles():
    g = lexicon.grams
    assert lexicon.similarity(g("蛋白粉 怎么选？"), g("蛋白粉怎么选呢")) == 1.0
    assert lexicon.similarity(g("乳清蛋白粉哪个牌子好"), g("乳清蛋白粉哪个牌子好用")) >= lexicon.SIMILAR
    assert lexicon.similarity(g("蛋白粉怎么选"), g("蛋白粉有副作用吗")) < lexicon.SUGGEST


def test_index_match_threshold():
    idx = lexicon.Index()
    idx.add("乳清蛋白粉哪个牌子好")
    assert idx.match("乳清蛋白粉哪个牌子好用")[0] == "乳清蛋白粉哪个牌子好"
    assert idx.match("健身后吃什么") is None


def test_duplicate_groups_keep_highest_tier_then_oldest():
    rows = [(1, "蛋白粉怎么选？", "longtail"), (2, "蛋白粉该怎么选呢", "core"), (3, "健身新手吃什么", "longtail"),
            (4, "蛋白粉 怎么选", "important")]  # fmt: skip
    [group] = lexicon.duplicate_groups(rows, lexicon.SUGGEST)
    assert group.keep_id == 2 and [m.id for m in group.members][0] == 2
    assert {m.id for m in group.members} == {1, 2, 4}
    [strict] = lexicon.duplicate_groups(rows, 0.95)  # 只剩去掉标点空白后完全一样的两条
    assert strict.keep_id == 4 and {m.id for m in strict.members} == {1, 4}  # important 比 longtail 优先保留
