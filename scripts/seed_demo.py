"""开发环境演示数据：两个客户、三周的 Mock 检测数据，走真实的入队 → 提交 → 轮询 → 入库管道。

    python scripts/seed_demo.py --password '<owner 密码>' [--days 21]

只用于本地联调与界面验收：生产环境拒绝执行；检测数据源必须是 mock（不花钱）。
打印 owner 的登录邮箱与 MFA 密钥，用验证器 App 添加即可登录。
"""

import argparse
import os
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DB_POOL_PROFILE", "cli")

import pyotp  # noqa: E402
from sqlalchemy import create_engine, select, text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core.timeutil import biz_date, month_start  # noqa: E402
from app.db.models import (  # noqa: E402
    AnswerReference,
    AppUser,
    Article,
    ArticleUrl,
    Brand,
    BrandAlias,
    Competitor,
    MonitorConfig,
    OwnedDomain,
    Question,
    UserWorkspaceRole,
    Workspace,
)
from app.db.session import system_session  # noqa: E402
from app.services import security  # noqa: E402
from app.services.monitoring import polling, scheduling, sources, submit  # noqa: E402

OWNER_EMAIL = "owner@example.com"
CUSTOMERS = [
    {
        "name": "乐朋塔运动营养", "slug": "demo-lebonta", "industry": "运动营养", "status": "active",
        "monthly_quota": 6000, "service_fee": Decimal("8000"), "brand": "乐朋塔",
        "aliases": ["Lebonta", "乐朋塔蛋白粉"],
        "competitors": [("肌肉科技", ["xiaohongshu.com"]), ("康比特", [])],
        "owned": [("example-brand.com", "official_site", None)],
        "core": ["入门级运动蛋白粉推荐", "乳清蛋白和植物蛋白哪个好", "健身新手增肌吃什么", "运动后多久喝蛋白粉",
                 "国产蛋白粉哪个牌子靠谱", "减脂期能喝蛋白粉吗"],
        "important": ["蛋白粉会伤肾吗", "女生适合喝什么蛋白粉"],
        "control": ["跑步前吃什么比较好"],
    },
    {
        "name": "安家家居", "slug": "demo-anjia", "industry": "家装", "status": "trial",
        "monthly_quota": 3000, "service_fee": Decimal("5000"), "brand": "安家", "aliases": ["安家家居"],
        "competitors": [("尚品宅配", ["bilibili.com"])],
        "owned": [],
        "core": ["小户型全屋定制怎么做", "全屋定制哪家口碑好", "装修环保板材怎么选"],
        "important": [],
        "control": ["厨房装修注意事项"],
    },
]  # fmt: skip
PLATFORMS = ["doubao", "deepseek", "yuanbao"]


def ensure_owner(password: str) -> str:
    with system_session() as s, s.begin():
        user = s.scalar(select(AppUser).where(AppUser.email == OWNER_EMAIL))
        secret = pyotp.random_base32()
        if user is None:
            user = AppUser(email=OWNER_EMAIL, display_name="演示 owner", user_type="internal")
            s.add(user)
            s.flush()
            s.add(UserWorkspaceRole(user_id=user.id, workspace_id=None, role="owner"))
        user.password_hash = security.hash_password(password)
        user.mfa_enabled, user.mfa_secret_enc = True, security.encrypt_mfa_secret(secret)
        user.failed_attempts, user.locked_until = 0, None
    return secret


def ensure_customer(spec: dict) -> tuple[int, int]:
    with system_session() as s, s.begin():
        ws = s.scalar(select(Workspace).where(Workspace.slug == spec["slug"]))
        if ws is not None:
            return ws.id, s.scalar(select(Brand.id).where(Brand.workspace_id == ws.id))
        ws = Workspace(
            name=spec["name"], slug=spec["slug"], industry=spec["industry"], status=spec["status"],
            monthly_quota=spec["monthly_quota"], service_fee=spec["service_fee"], plan_name="标准版",
            service_start=biz_date() - timedelta(days=40), service_end=biz_date() + timedelta(days=20),
        )  # fmt: skip
        s.add(ws)
        s.flush()
        brand = Brand(workspace_id=ws.id, name=spec["brand"])
        s.add(brand)
        s.flush()
        s.add_all(BrandAlias(workspace_id=ws.id, brand_id=brand.id, alias=a) for a in spec["aliases"])
        s.add_all(Competitor(workspace_id=ws.id, brand_id=brand.id, name=n, domains=d) for n, d in spec["competitors"])
        s.add_all(
            OwnedDomain(workspace_id=ws.id, brand_id=brand.id, domain=d, platform_type=t, url_prefix=p)
            for d, t, p in spec["owned"]
        )
        for tier in ("core", "important", "control"):
            s.add_all(Question(workspace_id=ws.id, brand_id=brand.id, text=t, tier=tier) for t in spec[tier])
            if spec[tier]:
                freq = {"frequency_type": "daily"} if tier != "important" else {
                    "frequency_type": "weekly", "frequency_detail": {"weekdays": [1, 4]}}  # fmt: skip
                s.add(MonitorConfig(workspace_id=ws.id, brand_id=brand.id, tier=tier, platform_codes=PLATFORMS,
                                    mode="search", **freq))  # fmt: skip
        return ws.id, brand.id


def ensure_partitions(first_day, last_day) -> None:
    """回填的月份可能还没有分区：用迁移角色建（与每月 25 日的计划任务同一个函数）。"""
    engine = create_engine(get_settings().migration_database_url.get_secret_value(), isolation_level="AUTOCOMMIT")
    month = month_start(first_day)
    with engine.connect() as conn:
        while month <= last_day:
            conn.execute(text("SELECT create_monthly_partitions(:m)"), {"m": month})
            month = month_start(month + timedelta(days=32))
    engine.dispose()


def run_day(ws: int, day) -> int:
    n = 0
    for tier in ("core", "important", "control"):
        for tid in scheduling.enqueue(tier, day, workspace_id=ws).created_task_ids:
            submit.submit_task(tid)
            polling.poll_task(tid)
            n += 1
    return n


def register_article(ws: int, brand_id: int) -> None:
    """把一条真实出现过的知乎信源登记成自有文章，作品追踪页就有数据可看。"""
    with system_session() as s, s.begin():
        if s.scalar(select(ArticleUrl.id).where(ArticleUrl.brand_id == brand_id)):
            return
        ref = s.scalars(
            select(AnswerReference)
            .where(AnswerReference.workspace_id == ws, AnswerReference.domain == "zhuanlan.zhihu.com")
            .order_by(AnswerReference.run_date)
        ).first()
        if ref is None:
            return
        article = Article(workspace_id=ws, brand_id=brand_id, title="入门蛋白粉怎么选：一篇讲清楚", status="published",
                          source_type="manual")  # fmt: skip
        s.add(article)
        s.flush()
        s.add(ArticleUrl(workspace_id=ws, article_id=article.id, brand_id=brand_id, url=ref.url,
                         url_normalized=ref.url_normalized, title=article.title, platform_type="zhihu",
                         published_at=ref.run_date - timedelta(days=3)))  # fmt: skip
        s.flush()
        sources.reclassify(s, brand_id)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--password", required=True)
    parser.add_argument("--days", type=int, default=21)
    args = parser.parse_args()
    settings = get_settings()
    if settings.env == "production" or settings.effective_provider != "mock":
        sys.exit("只能在非生产环境、检测数据源为 mock 时运行")
    secret = ensure_owner(args.password)
    today = biz_date()
    ensure_partitions(today - timedelta(days=args.days - 1), today)
    for spec in CUSTOMERS:
        ws, brand_id = ensure_customer(spec)
        tasks = sum(run_day(ws, today - timedelta(days=i)) for i in range(args.days - 1, -1, -1))
        register_article(ws, brand_id)
        print(f"{spec['name']}：workspace {ws}，品牌 {brand_id}，新建任务 {tasks} 个")
    print(f"owner：{OWNER_EMAIL}  MFA 密钥：{secret}")


if __name__ == "__main__":
    main()
