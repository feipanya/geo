"""gevent + psycopg 3 协作性压测（需求 I-03，《开发执行方案》§6 M0 清单）。

用法：
    python scripts/bench_gevent_db.py --dsn postgresql+psycopg://geo_app:***@127.0.0.1:5432/geo

模拟 Worker 的真实形态：100 个协程共用 pool_size=20 的连接池，每个协程执行一次
pg_sleep。驱动若是协作式的，20 个查询同时在数据库里睡，总耗时 ≈ 100/20 × 睡眠时长；
若驱动阻塞事件循环，查询只能一个接一个跑，总耗时 ≈ 100 × 睡眠时长。
"""

from gevent import monkey

monkey.patch_all()

import argparse  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402

import gevent  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--greenlets", type=int, default=100)
    parser.add_argument("--pool-size", type=int, default=20)
    parser.add_argument("--sleep", type=float, default=0.5)
    args = parser.parse_args()

    engine = create_engine(args.dsn, pool_size=args.pool_size, max_overflow=0, pool_timeout=30, pool_pre_ping=True)
    peak = 0

    def work() -> None:
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_sleep(:s)"), {"s": args.sleep})

    def watch() -> None:
        nonlocal peak
        with engine.connect() as conn:
            while True:
                n = conn.execute(
                    text("SELECT count(*) FROM pg_stat_activity WHERE query LIKE 'SELECT pg_sleep%'")
                ).scalar_one()
                peak = max(peak, n)
                gevent.sleep(0.05)

    watcher = gevent.spawn(watch)
    start = time.monotonic()
    gevent.joinall([gevent.spawn(work) for _ in range(args.greenlets)], raise_error=True)
    elapsed = time.monotonic() - start
    watcher.kill()

    batches = -(-args.greenlets // (args.pool_size - 1))  # 留 1 个连接给监视协程
    ideal = batches * args.sleep
    serial = args.greenlets * args.sleep
    cooperative = elapsed < serial / 4
    print(f"协程 {args.greenlets} 个，连接池 {args.pool_size}，每次 pg_sleep({args.sleep})")
    print(f"实际耗时 {elapsed:.2f}s ｜ 协作式预期 ≈{ideal:.1f}s ｜ 阻塞式预期 ≈{serial:.0f}s")
    print(f"数据库内同时执行的查询峰值：{peak}")
    print("结论：驱动在 gevent 下是协作式的 ✓" if cooperative else "结论：驱动阻塞了事件循环 ✗")
    return 0 if cooperative else 1


if __name__ == "__main__":
    sys.exit(main())
