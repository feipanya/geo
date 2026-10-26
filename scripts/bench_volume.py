"""数据量压测（M7 第 5 批，I-01 / I-04）：在独立的 geo_bench 库里造「15 个客户 × 12 个月」的数据，量各页聚合接口的耗时。

    python scripts/bench_volume.py generate --admin-url postgresql+psycopg://postgres:***@127.0.0.1:5432/postgres
    eval "$(python scripts/bench_volume.py env --admin-url ...)"      # 让 uvicorn / celery 连 geo_bench
    python scripts/bench_volume.py measure --base-url http://127.0.0.1:8000

- 回答的形状由真实管道产生：每个客户跑两天 Mock 检测（入队 → 提交 → 轮询 → 入库），得到每个「问题 × 平台」的模板回答
  及其信源、排名、关键词、视频；再用 SQL 按各层的频率复制到 12 个月（预分配新 id，子表按映射复制），提及与情感按日期
  重新随机。正文按真实长度造（回答约 3 KB、原始响应约 5 KB）：长度决定值留在主表还是移到 TOAST，压短会让结果偏乐观
- 之后走真实代码做生产上也会发生的三件事并计时：登记自有文章并重分类全部信源、重算推荐追问候选池、补算昨天的归因
- 只在非生产环境运行，只动 geo_bench 这一个库；账号密码与密钥都是这个本地压测库专用的固定值
"""

import argparse
import base64
import hashlib
import os
import statistics
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DB = "geo_bench"
OWNER = ("bench-owner@example.com", "bench-owner-pass-1")
CLIENT = ("bench-client@example.com", "bench-client-pass-1")
MFA_SECRET = "GEOBENCHGEOBENCHGEOBENCHGEOBENCH"  # 压测库专用，固定值方便 measure 登录
PLATFORMS = ["doubao", "deepseek", "yuanbao", "qianwen", "kimi", "baiduai"]
TIERS = {"core": 21, "important": 6, "longtail": 4, "control": 3}  # 约 4,700 条回答 / 客户 / 月
BRANDS = ["乐朋塔", "安家", "青禾", "知味", "云杉", "北辰", "启明", "暖阳",
          "清泉", "远航", "星河", "松果", "白鹭", "山海", "长风"]  # fmt: skip
TOPICS = ["怎么选", "哪个牌子好", "多少钱合适", "有什么坑", "适合新手吗", "和进口的比怎么样", "口碑如何", "值得买吗"]


def bench_env(admin_url: str, app_password: str) -> dict[str, str]:
    admin = make_url(admin_url)
    fernet = base64.urlsafe_b64encode(hashlib.sha256(b"geo-bench-only").digest()).decode()
    return {
        "ENV": "dev",
        "GEO_DOTENV": "none",
        "DATABASE_URL": admin.set(database=DB, username="geo_app", password=app_password).render_as_string(False),
        "MIGRATION_DATABASE_URL": admin.set(database=DB).render_as_string(False),
        "GEO_APP_PASSWORD": app_password,
        "JWT_SECRET": "geo-bench-only-jwt-secret-" + "x" * 32,
        "MFA_ENCRYPTION_KEY": fernet,
        "COOKIE_SECURE": "false",
        "STORAGE_BACKEND": "local",
        "LOCAL_STORAGE_DIR": str(Path(tempfile.gettempdir()) / "geo-bench-storage"),  # 导出包等，不进仓库目录
        "REDIS_URL": "redis://127.0.0.1:6379/5",
        "GEO_PROVIDER": "mock",
        "LLM_BACKEND": "mock",
    }


class Timer:
    def __init__(self) -> None:
        self.rows: list[tuple[str, float]] = []

    def __call__(self, label: str):
        timer = self

        class _Step:
            def __enter__(self):
                self.t = time.monotonic()
                print(f"… {label}", flush=True)

            def __exit__(self, *exc):
                seconds = time.monotonic() - self.t
                timer.rows.append((label, seconds))
                print(f"  {label}：{seconds:.1f} 秒", flush=True)

        return _Step()


# ---- generate ---------------------------------------------------------------------------------


def recreate_and_migrate(admin_url: str) -> None:
    from alembic import command
    from alembic.config import Config

    admin = create_engine(make_url(admin_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{DB}"'))
        conn.execute(text(f"ALTER DATABASE \"{DB}\" SET timezone TO 'Asia/Shanghai'"))
    admin.dispose()
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    url = make_url(admin_url).set(database=DB).render_as_string(False)
    cfg.cmd_opts = type("Opts", (), {"x": [f"url={url}"]})()
    command.upgrade(cfg, "head")


def create_partitions(months_back: int) -> None:
    from app.config import get_settings
    from app.core.timeutil import biz_date, month_start

    engine = create_engine(get_settings().migration_database_url.get_secret_value(), isolation_level="AUTOCOMMIT")
    month = month_start(biz_date() - timedelta(days=31 * months_back + 31))
    end = month_start(biz_date() + timedelta(days=95))
    with engine.connect() as conn:
        while month <= end:
            conn.execute(text("SELECT create_monthly_partitions(:m)"), {"m": month})
            month = month_start(month + timedelta(days=32))
    engine.dispose()


def create_world(n_workspaces: int, days_back: int) -> list[tuple[int, int]]:
    """owner、客户账号、n 个客户（各一个品牌、别名、竞品、自有域名、四层问题与监测配置）。"""
    from decimal import Decimal

    from app.core.timeutil import biz_date
    from app.db.models import (
        AppUser,
        Brand,
        BrandAlias,
        Competitor,
        MonitorConfig,
        OwnedDomain,
        Question,
        UserWorkspaceRole,
        Workspace,
    )
    from app.db.session import system_session
    from app.services import security

    since = biz_date() - timedelta(days=days_back + 30)
    out = []
    with system_session() as s, s.begin():
        for i in range(n_workspaces):
            name = BRANDS[i % len(BRANDS)] + ("" if i < len(BRANDS) else str(i))
            ws = Workspace(
                name=f"{name}（压测）", slug=f"bench-{i + 1:02d}", industry="消费品", status="active",
                monthly_quota=8000, service_fee=Decimal("8000"), plan_name="标准版",
                service_start=since, service_end=biz_date() + timedelta(days=200),
            )  # fmt: skip
            s.add(ws)
            s.flush()
            brand = Brand(workspace_id=ws.id, name=name)
            s.add(brand)
            s.flush()
            aliases = (f"{name}官方", f"{name}旗舰")
            s.add_all(BrandAlias(workspace_id=ws.id, brand_id=brand.id, alias=a) for a in aliases)
            s.add_all(
                Competitor(workspace_id=ws.id, brand_id=brand.id, name=f"{name}竞品{k}", domains=[])
                for k in "甲乙丙丁"
            )  # fmt: skip
            s.add(OwnedDomain(workspace_id=ws.id, brand_id=brand.id, domain=f"bench-{i + 1}.example.com",
                              platform_type="official_site"))  # fmt: skip
            n = 0
            for tier, count in TIERS.items():
                for _ in range(count):
                    n += 1
                    s.add(Question(workspace_id=ws.id, brand_id=brand.id, tier=tier,
                                   text=f"{name}{TOPICS[n % len(TOPICS)]}（问题 {n}）"))  # fmt: skip
                freq = {
                    "core": {"frequency_type": "daily"},
                    "control": {"frequency_type": "daily"},
                    "important": {"frequency_type": "weekly", "frequency_detail": {"weekdays": [1, 4]}},
                    "longtail": {"frequency_type": "monthly", "frequency_detail": {"days": [1, 15]}},
                }[tier]
                s.add(MonitorConfig(workspace_id=ws.id, brand_id=brand.id, tier=tier, platform_codes=PLATFORMS,
                                    mode="search", **freq))  # fmt: skip
            out.append((ws.id, brand.id))
        for (email, password), user_type, role, ws_id in (
            (OWNER, "internal", "owner", None),
            (CLIENT, "client", "client", out[0][0]),
        ):
            user = AppUser(email=email, display_name=email.split("@")[0], user_type=user_type,
                           password_hash=security.hash_password(password), mfa_enabled=True,
                           mfa_secret_enc=security.encrypt_mfa_secret(MFA_SECRET))  # fmt: skip
            s.add(user)
            s.flush()
            s.add(UserWorkspaceRole(user_id=user.id, workspace_id=ws_id, role=role))
        # 实体按「一年多以前就建好了」处理：有的统计按问题、品牌的创建时间截断
        for table in ("workspace", "brand", "question", "competitor"):
            s.execute(text(f"UPDATE {table} SET created_at = :t"), {"t": since})
    return out


def run_templates(world: list[tuple[int, int]]) -> int:
    """每个客户跑两天真实的 Mock 检测（手动补跑，不看频率），得到每个「问题 × 平台」的模板回答。"""
    from app.core.timeutil import biz_date
    from app.services.monitoring import polling, scheduling, submit

    n = 0
    for ws, _ in world:
        for day in (biz_date() - timedelta(days=1), biz_date()):
            for tier in TIERS:
                for tid in scheduling.enqueue(tier, day, manual=True, workspace_id=ws).created_task_ids:
                    submit.submit_task(tid)
                    polling.poll_task(tid)
                    n += 1
    return n


FILLER_SQL = """
CREATE TEMP TABLE filler AS
SELECT i, (SELECT string_agg(chr(19968 + (random() * 20901)::int), '') FROM generate_series(1, :chars)
           WHERE i >= 0) AS txt
FROM generate_series(0, 499) i
"""

TEMPLATES_SQL = """
CREATE TEMP TABLE tmpl AS
SELECT ra.id AS tid, ra.question_id, q.tier, ra.platform_code,
       row_number() OVER (PARTITION BY ra.question_id, ra.platform_code ORDER BY ra.id) - 1 AS k,
       count(*) OVER (PARTITION BY ra.question_id, ra.platform_code) AS n
FROM raw_answer ra JOIN question q ON q.id = ra.question_id
"""

TARGETS_SQL = """
CREATE TEMP TABLE tgt AS
SELECT nextval(pg_get_serial_sequence('raw_answer', 'id')) AS new_id, t.tid, d::date AS run_date
FROM generate_series(CAST(:start AS date), CAST(:end AS date), interval '1 day') d
JOIN tmpl t ON t.k = (extract(doy FROM d)::int % t.n)
WHERE t.tier IN ('core', 'control')
   OR (t.tier = 'important' AND extract(isodow FROM d) IN (1, 4))
   OR (t.tier = 'longtail' AND extract(day FROM d) IN (1, 15))
"""

# 提及率按日期与客户起伏（趋势有变化）；情感只在提及时有
ANSWERS_SQL = """
INSERT INTO raw_answer (id, workspace_id, run_date, brand_id, question_id, provider_subtask_id, provider,
    provider_version, platform_code, mode, region_code, answer_text, reasoning_text, search_keywords,
    recommended_questions, mention_position, mention_context, sentiment, category_ranking, screenshot_oss_key,
    share_url, probe_ip, cost, raw_response, completed_at, created_at, llm_filled)
OVERRIDING SYSTEM VALUE
SELECT g.new_id, r.workspace_id, g.run_date, r.brand_id, r.question_id, NULL, r.provider, r.provider_version,
       r.platform_code, r.mode, r.region_code, coalesce(r.answer_text, '') || f1.txt, r.reasoning_text,
       r.search_keywords, r.recommended_questions, m.pos, CASE WHEN m.pos IS NOT NULL THEN r.mention_context END,
       CASE WHEN m.pos IS NULL THEN NULL WHEN m.s < 0.55 THEN 'positive' WHEN m.s < 0.9 THEN 'neutral'
            ELSE 'negative' END,
       r.category_ranking, r.screenshot_oss_key, r.share_url, r.probe_ip, r.cost,
       r.raw_response || jsonb_build_object('bench_padding', f2.txt),
       g.run_date + time '04:00' + (random() * interval '3 hours'), g.run_date + time '02:10', r.llm_filled
FROM tgt g
JOIN raw_answer r ON r.id = g.tid
JOIN filler f1 ON f1.i = g.new_id % 500
JOIN filler f2 ON f2.i = (g.new_id * 7 + 3) % 500
CROSS JOIN LATERAL (
    SELECT CASE WHEN random() < 0.35 + 0.15 * sin(extract(doy FROM g.run_date) / 29.0 + r.workspace_id)
                THEN 1 + (random() * 4)::int END AS pos,
           random() AS s
) m
"""

CHILDREN_SQL = [
    """
INSERT INTO answer_reference (workspace_id, run_date, answer_id, ref_index, title, url, url_normalized, domain, site,
    summary, publish_time, icon, is_cited, owner_type, matched_article_id)
SELECT r.workspace_id, g.run_date, g.new_id, r.ref_index, r.title,
       CASE WHEN g.new_id % 10 < 7 THEN r.url || '#v' || (g.new_id % 400) ELSE r.url END,
       CASE WHEN g.new_id % 10 < 7 THEN r.url_normalized || '/v' || (g.new_id % 400) ELSE r.url_normalized END,
       r.domain, r.site, r.summary, r.publish_time, r.icon, random() < 0.4, r.owner_type, NULL
FROM tgt g JOIN answer_reference r ON r.answer_id = g.tid
""",
    """
INSERT INTO answer_brand_ranking (workspace_id, run_date, answer_id, brand_name, rank, is_own, is_known_competitor)
SELECT r.workspace_id, g.run_date, g.new_id, r.brand_name, r.rank, r.is_own, r.is_known_competitor
FROM tgt g JOIN answer_brand_ranking r ON r.answer_id = g.tid
""",
    """
INSERT INTO answer_keyword_eval (workspace_id, run_date, answer_id, keyword, nature, context)
SELECT r.workspace_id, g.run_date, g.new_id, r.keyword, r.nature, r.context
FROM tgt g JOIN answer_keyword_eval r ON r.answer_id = g.tid
""",
    """
INSERT INTO answer_video (workspace_id, run_date, answer_id, video_platform, video_id, title, url, cover, author,
    duration, position)
SELECT r.workspace_id, g.run_date, g.new_id, r.video_platform, r.video_id, r.title, r.url, r.cover, r.author,
       r.duration, r.position
FROM tgt g JOIN answer_video r ON r.answer_id = g.tid
""",
    """
INSERT INTO cost_record (workspace_id, run_date, source, provider, platform_code, mode, model, ref_type, ref_id, amount,
    input_tokens, output_tokens, created_at)
SELECT r.workspace_id, g.run_date, 'geo_api', r.provider, r.platform_code, r.mode, NULL, 'raw_answer', g.new_id,
       coalesce(r.cost, 0), NULL, NULL, g.run_date + time '04:00'
FROM tgt g JOIN raw_answer r ON r.id = g.tid
""",
]

TASKS_SQL = """
INSERT INTO provider_task (workspace_id, brand_id, provider, consumer_task_id, provider_task_id, run_date, tier,
    batch_seq, status, question_count, platform_count, subtask_count, submitted_at, completed_at, created_at,
    updated_at)
SELECT q.workspace_id, q.brand_id, 'mock',
       q.workspace_id || '-' || q.brand_id || '-' || to_char(d, 'YYYYMMDD') || '-' || q.tier || '-1',
       'bench-' || q.workspace_id || '-' || to_char(d, 'YYYYMMDD') || '-' || q.tier, d::date, q.tier, 1, 'completed',
       count(*), 6, count(*) * 6, d + time '02:05', d + time '04:30', d + time '02:00', d + time '04:30'
FROM generate_series(CAST(:start AS date), CAST(:end AS date), interval '1 day') d
JOIN question q ON q.tier IN ('core', 'control')
   OR (q.tier = 'important' AND extract(isodow FROM d) IN (1, 4))
   OR (q.tier = 'longtail' AND extract(day FROM d) IN (1, 15))
GROUP BY q.workspace_id, q.brand_id, q.tier, d
"""

COST_SUMMARY_SQL = """
DELETE FROM daily_cost_summary;
INSERT INTO daily_cost_summary (workspace_id, stat_date, source, call_count, total_amount, updated_at)
SELECT workspace_id, run_date, source, count(*), sum(amount), now() FROM cost_record GROUP BY 1, 2, 3
"""


def clone_months(months: int, timer: Timer) -> None:
    from app.config import get_settings
    from app.core.timeutil import biz_date, month_start

    engine = create_engine(get_settings().migration_database_url.get_secret_value())
    first_template_day = biz_date() - timedelta(days=1)
    end = first_template_day - timedelta(days=1)
    start = month_start(end - timedelta(days=30 * months))
    with engine.begin() as conn:
        conn.execute(text(FILLER_SQL), {"chars": 1200})
        conn.execute(text(TEMPLATES_SQL))
        # 按月复制，每个月一个事务里的几步，与分区对齐
        month = start
        while month <= end:
            last = min(month_start(month + timedelta(days=32)) - timedelta(days=1), end)
            with timer(f"复制 {month:%Y-%m}"):
                conn.execute(text("DROP TABLE IF EXISTS tgt"))
                conn.execute(text(TARGETS_SQL), {"start": month, "end": last})
                conn.execute(text(ANSWERS_SQL))
                for sql in CHILDREN_SQL:
                    conn.execute(text(sql))
                conn.execute(text(TASKS_SQL), {"start": month, "end": last})
            month = month_start(month + timedelta(days=32))
        conn.execute(text(COST_SUMMARY_SQL))
    engine.dispose()


def register_articles(world: list[tuple[int, int]], per_brand: int = 10) -> int:
    """每个品牌把最常出现的几个知乎 / 百家号信源登记成自有文章，再按真实代码重分类该品牌的全部信源。"""
    from app.db.models import Article, ArticleUrl
    from app.db.session import system_session
    from app.services.monitoring import sources

    updated = 0
    for ws, brand_id in world:
        with system_session() as s, s.begin():
            rows = s.execute(
                text(
                    "SELECT url, url_normalized, min(run_date) AS first_seen FROM answer_reference "
                    "WHERE workspace_id = :ws AND domain IN ('zhuanlan.zhihu.com', 'baijiahao.baidu.com') "
                    "GROUP BY url, url_normalized ORDER BY count(*) DESC LIMIT :n"
                ),
                {"ws": ws, "n": per_brand},
            ).all()
            for k, row in enumerate(rows):
                article = Article(workspace_id=ws, brand_id=brand_id, title=f"压测文章 {k + 1}", status="published",
                                  source_type="manual")  # fmt: skip
                s.add(article)
                s.flush()
                s.add(ArticleUrl(workspace_id=ws, article_id=article.id, brand_id=brand_id, url=row.url,
                                 url_normalized=row.url_normalized, title=article.title, platform_type="zhihu",
                                 published_at=row.first_seen - timedelta(days=3)))  # fmt: skip
            s.flush()
            updated += sources.reclassify(s, brand_id)
    return updated


def summary() -> None:
    from app.config import get_settings

    engine = create_engine(get_settings().migration_database_url.get_secret_value())
    with engine.connect() as conn:
        for table in ("raw_answer", "answer_reference", "answer_brand_ranking", "answer_keyword_eval",
                      "answer_video", "cost_record", "provider_task", "question_candidate"):  # fmt: skip
            n = conn.scalar(text(f"SELECT count(*) FROM {table}"))
            size = conn.scalar(text(
                "SELECT pg_size_pretty(coalesce(sum(pg_total_relation_size(i.inhrelid)), 0) "
                "+ pg_total_relation_size(CAST(:t AS regclass))) FROM pg_inherits i "
                "WHERE i.inhparent = CAST(:t AS regclass)"
            ), {"t": table})  # fmt: skip
            print(f"  {table:<22}{n:>12,} 行  {size}")
        print(f"  整库 {conn.scalar(text('SELECT pg_size_pretty(pg_database_size(current_database()))'))}")
    engine.dispose()


def generate(args: argparse.Namespace) -> int:
    os.environ.update(bench_env(args.admin_url, args.app_password))
    timer = Timer()
    with timer("建库并迁移到最新"):
        recreate_and_migrate(args.admin_url)
    days_back = 31 * args.months
    with timer("建分区"):
        create_partitions(args.months)
    from app import cli

    with timer("建客户、品牌、问题、监测配置与账号，导入 prompt 基线"):
        world = create_world(args.workspaces, days_back)
        cli.main(["sync-prompts"])
    with timer("真实管道跑两天 Mock 检测（模板回答）"):
        tasks = run_templates(world)
    print(f"  模板任务 {tasks} 个")
    clone_months(args.months, timer)
    with timer("登记自有文章并重分类全部信源（sources.reclassify）"):
        print(f"  重分类更新 {register_articles(world):,} 行")
    with timer("重算推荐追问候选池（backfill-candidates）"):
        cli.main(["backfill-candidates"])
    with timer("补算昨天的归因（generate-attributions，Mock 大模型）"):
        cli.main(["generate-attributions"])
    engine = create_engine(make_url(args.admin_url).set(database=DB), isolation_level="AUTOCOMMIT")
    with timer("VACUUM ANALYZE"), engine.connect() as conn:
        conn.execute(text("VACUUM ANALYZE"))
    engine.dispose()
    summary()
    print("\n耗时：\n" + "\n".join(f"  {label}：{sec:.1f} 秒" for label, sec in timer.rows))
    return 0


# ---- measure ----------------------------------------------------------------------------------


PAGES = [
    ("跨客户总览", "/api/admin/overview/cross-workspace", {}),
    ("状态栏", "/api/admin/status-bar", {}),
    ("客户总览", "/api/admin/workspaces/{workspace_id}/overview", {}),
    ("看板", "{b}/monitor/dashboard", {}),
    ("趋势", "{b}/monitor/trends", {}),
    ("问答明细", "{b}/monitor/answers", {}),
    ("问答明细·只看提及", "{b}/monitor/answers", {"mentioned": "true"}),
    ("竞品与口碑", "{b}/monitor/competitors", {}),
    ("视频", "{b}/monitor/videos", {}),
    ("四象限", "{b}/tracking/quadrants", {}),
    ("信源平台权重", "{b}/tracking/platform-weights", {}),
    ("滞后期", "{b}/tracking/lag-stats", {}),
    ("作品追踪", "{b}/tracking/articles", {}),
    ("检索词图谱", "{b}/search-keywords/graph", {}),
    ("检索词缺口", "{b}/search-keywords/gaps", {}),
    ("运营中心", "{b}/operation/daily", {}),
    ("候选问题池", "{b}/question-candidates", {}),
    ("竞品自动发现", "{b}/competitors/discovered", {}),
    ("校正准确率", "{b}/monitor/corrections/accuracy", {}),
    ("成本中心", "/api/system/cost/summary", {}),
    ("系统健康", "/api/system/health", {}),
    ("任务与队列", "/api/system/tasks", {}),
    ("客户视图·总览", "/api/client/overview", {}),
    ("客户视图·看板", "/api/client/monitor/dashboard", {}),
    ("客户视图·趋势", "/api/client/monitor/trends", {}),
    ("客户视图·问答", "/api/client/monitor/answers", {}),
    ("客户视图·竞品", "/api/client/monitor/competitors", {}),
]
BRAND_PREFIX = "/api/admin/workspaces/{workspace_id}/brands/{brand_id}"


def max_days() -> dict[str, int]:
    """各接口 days 参数的上限，从 OpenAPI 快照读（与接口定义同步，不手写）。"""
    import json

    spec = json.loads((ROOT / "web" / "openapi.json").read_text(encoding="utf-8"))
    out = {}
    for path, ops in spec["paths"].items():
        for param in ops.get("get", {}).get("parameters", []):
            if param["name"] == "days" and "maximum" in param["schema"]:
                out[path] = param["schema"]["maximum"]
    return out


def endpoints(ws: int, brand: int) -> list[tuple[str, str, dict]]:
    """（页面、接口、参数）：默认时间窗量一次；接口允许更长的时间窗时，再按上限量一次。"""
    limits = max_days()
    out = []
    for page, template, params in PAGES:
        full = template.replace("{b}", BRAND_PREFIX)
        path = full.format(workspace_id=ws, brand_id=brand)
        if path.startswith("/api/client/"):  # 客户视图的接口都按品牌取
            params = {"brand_id": brand, **params}
        out.append((page, path, params))
        if full in limits:
            out.append((page, path, {**params, "days": limits[full]}))
    return out


def login(client, email: str, password: str) -> str:
    import pyotp

    body = {"email": email, "password": password, "mfa_code": pyotp.TOTP(MFA_SECRET).now()}
    resp = client.post("/api/auth/login", json=body)
    resp.raise_for_status()
    return resp.json()["access_token"]


def timed(client, path: str, params: dict, runs: int) -> tuple[float, list[float], int]:
    def once() -> tuple[float, int]:
        started = time.perf_counter()
        resp = client.get(path, params=params)
        elapsed = (time.perf_counter() - started) * 1000
        if resp.status_code != 200:
            raise SystemExit(f"{path} {params} → HTTP {resp.status_code}：{resp.text[:200]}")
        return elapsed, len(resp.content)

    cold, size = once()
    warm = [once()[0] for _ in range(runs)]
    return cold, warm, size


def measure(args: argparse.Namespace) -> int:
    import httpx

    rows = []
    with (
        httpx.Client(base_url=args.base_url, timeout=120) as owner,
        httpx.Client(base_url=args.base_url, timeout=120) as client,
    ):
        owner.headers["Authorization"] = f"Bearer {login(owner, *OWNER)}"
        client.headers["Authorization"] = f"Bearer {login(client, *CLIENT)}"
        ws = min(w["id"] for w in owner.get("/api/admin/workspaces").json())
        brand = owner.get(f"/api/admin/workspaces/{ws}/brands").json()["items"][0]["id"]
        for page, path, params in endpoints(ws, brand):
            who = client if path.startswith("/api/client") else owner
            rows.append((page, params, *timed(who, path, params, args.runs)))
    print(f"{'页面':<16}{'参数':<16}{'冷':>8}{'p50':>8}{'p95':>8}{'响应':>10}")
    slow = 0
    for page, params, cold, warm, size in rows:
        p50 = statistics.median(warm)
        p95 = sorted(warm)[max(0, round(len(warm) * 0.95) - 1)]
        shown = ",".join(f"{k}={v}" for k, v in params.items() if k != "brand_id") or "默认"
        slow += p95 > args.budget
        flag = "  ⚠" if p95 > args.budget else ""
        print(f"{page:<16}{shown:<16}{cold:>6.0f}ms{p50:>6.0f}ms{p95:>6.0f}ms{size / 1024:>8.1f}KB{flag}")
    print(f"\n{len(rows)} 个请求，热请求 p95 超过 {args.budget:.0f} ms 的 {slow} 个")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("generate", "env"):
        p = sub.add_parser(name)
        p.add_argument("--admin-url", required=True, help="超级用户连接串（建 geo_bench 库、迁移、造数）")
        p.add_argument("--app-password", default=os.environ.get("GEO_APP_PASSWORD", "test-geo-app-password"))
    gen = sub.choices["generate"]
    gen.add_argument("--workspaces", type=int, default=15)
    gen.add_argument("--months", type=int, default=12)
    p = sub.add_parser("measure")
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--budget", type=float, default=1000, help="单个接口的服务端预算（毫秒），超过的标出")
    args = parser.parse_args()
    if os.environ.get("ENV") == "production":
        sys.exit("只能在非生产环境运行")
    if args.cmd == "env":
        for key, value in bench_env(args.admin_url, args.app_password).items():
            print(f"export {key}='{value}'")
        return 0
    return generate(args) if args.cmd == "generate" else measure(args)


if __name__ == "__main__":
    sys.exit(main())
