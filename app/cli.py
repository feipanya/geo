"""运维 CLI：python -m app.cli <命令>。宝塔计划任务调用时用绝对路径 + venv python。

每个命令都包在外部心跳里（A-15）：开始 / 成功 / 失败分别报到。
异常一律打印并以非零码退出，宝塔计划任务日志里能看到原因。
"""

import argparse
import os
import sys
from collections.abc import Callable

os.environ.setdefault("DB_POOL_PROFILE", "cli")  # 计划任务用 NullPool，用完即关

from sqlalchemy import create_engine, text  # noqa: E402

from app.config import ConfigError, get_settings  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.core.heartbeat import heartbeat  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.core.sentry import init_sentry  # noqa: E402


def cmd_create_owner(args: argparse.Namespace) -> None:
    from app.services import auth

    token = auth.create_owner_invitation(args.email)
    print("一次性邀请 token（72 小时内有效，只显示这一次）：")
    print(token)
    print("在前端「接受邀请」页填入该 token 并设置密码；首次登录时会要求绑定 MFA。")


def cmd_reset_mfa(args: argparse.Namespace) -> None:
    from app.services import auth

    auth.reset_mfa(args.email)
    print(f"已重置 {args.email} 的 MFA：绑定与恢复码已清除，全部会话已吊销，下次登录需重新绑定。")


def cmd_sweep_jobs(_: argparse.Namespace) -> None:
    from app.services import jobs

    print(f"已将 {jobs.sweep_stale()} 个卡住的异步任务标为失败")


def cmd_create_partitions(args: argparse.Namespace) -> None:
    """建本月起未来 N 个月的分区。必须用迁移角色（父表 owner）执行（《数据库设计》§6）。"""
    engine = create_engine(get_settings().migration_database_url.get_secret_value())
    with engine.begin() as conn:
        for i in range(args.months + 1):
            conn.execute(
                text(
                    "SELECT create_monthly_partitions((date_trunc('month', CURRENT_DATE) "
                    "+ make_interval(months => :i))::DATE)"
                ),
                {"i": i},
            )
    print(f"已确保本月及未来 {args.months} 个月的分区存在")


COMMANDS: dict[str, tuple[Callable[[argparse.Namespace], None], str]] = {
    "create-owner": (cmd_create_owner, "产生第一个 owner 账号的邀请（仅在尚无 owner 时可用）"),
    "reset-mfa": (cmd_reset_mfa, "重置某用户的 MFA（需要服务器 SSH，见《运维手册》§3.13）"),
    "sweep-jobs": (cmd_sweep_jobs, "把心跳超时的异步任务标为失败"),
    "create-partitions": (cmd_create_partitions, "创建未来几个月的分区（每月 25 日计划任务）"),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="GEO 系统运维命令")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, (_, help_text) in COMMANDS.items():
        p = sub.add_parser(name, help=help_text)
        if name in ("create-owner", "reset-mfa"):
            p.add_argument("--email", required=True)
        if name == "create-partitions":
            p.add_argument("--months", type=int, default=3)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = get_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    configure_logging("cli")
    init_sentry(settings.sentry_dsn, environment=settings.env, component="cli")
    func, _ = COMMANDS[args.command]
    try:
        with heartbeat(args.command):
            func(args)
    except AppError as exc:
        print(f"失败：{exc.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
