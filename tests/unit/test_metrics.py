"""《技术方案》§9 的口径：分母、显著性判定、滚动窗口。"""

from datetime import date, timedelta

from app.services.metrics import DEFAULT_THRESHOLD, Counts, compare, rolling


def test_spec_example_is_within_noise():
    # §9.3 原文例子：近 7 日 39/63，前 7 日 45/63，下降 9.5 个百分点但 z ≈ −1.1
    ch = compare(39, 63, 45, 63, DEFAULT_THRESHOLD)
    assert ch.change_pp == -9.5 and -1.2 < ch.z < -1.0
    assert not ch.significant and ch.direction is None and ch.reason == "within_noise"


def test_significant_needs_samples_z_and_magnitude():
    assert compare(80, 200, 120, 200, DEFAULT_THRESHOLD).direction == "down"
    assert compare(120, 200, 80, 200, DEFAULT_THRESHOLD).reason == "significant"
    assert compare(9, 20, 2, 20, DEFAULT_THRESHOLD).reason == "insufficient_samples"  # 变化大但样本 < 30
    # 大样本下 3 个百分点的变化 z 很大，但不到 5 个百分点，不算显著
    big = compare(6300, 10000, 6000, 10000, DEFAULT_THRESHOLD)
    assert abs(big.z) > 2 and not big.significant
    assert compare(0, 0, 5, 10, DEFAULT_THRESHOLD).reason == "no_data"


def test_denominators():
    c = Counts(n=10, planned=12, mentioned=4, rank_sum=10, top1=1, top3=3, top10=4,
               sentiment={"positive": 2, "neutral": 1, "negative": 1})  # fmt: skip
    assert c.rate("mention_rate") == (4, 10)
    assert c.rate("top3_rate") == (3, 10)  # 未提及计为未进 Top N，分母仍是有效回答
    assert c.rate("negative_rate") == (1, 4)  # 情感分母是已提及回答
    assert c.avg_rank == 2.5 and c.incomplete is True  # 10/12 < 90%
    assert Counts(n=9, planned=10).incomplete is False


def test_rolling_sums_counts_not_rates():
    d0 = date(2026, 10, 1)
    daily = {d0: Counts(n=10, mentioned=9), d0 + timedelta(days=1): Counts(n=90, mentioned=9)}
    r = rolling(daily, [d0 + timedelta(days=1)])[d0 + timedelta(days=1)]
    assert r.rate("mention_rate") == (18, 100)  # 18%，而不是两天比率的平均 (90% + 10%) / 2
