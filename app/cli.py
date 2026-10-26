"""运维 CLI：python -m app.cli <命令>。宝塔计划任务调用时用绝对路径 + venv python。

每个命令都包在外部心跳里（A-15）：开始 / 成功 / 失败分别报到。
异常一律打印并以非零码退出，宝塔计划任务日志里能看到原因。
"""

import argparse
import os
import sys
from collections.abc import Callable

os.environ.setdefault("DB_POOL_PROFILE", "cli")  # 计划任务用 NullPool，用完即关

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
    from app.services import maintenance

    maintenance.create_partitions(args.months)
    print(f"已确保本月及未来 {args.months} 个月的分区存在")


def cmd_record_backup(args: argparse.Namespace) -> None:
    """backup.sh 跑完调用（H-17）：写一条备份记录；失败带出错的步骤并触发 backup_failed 告警。"""
    from datetime import datetime

    from app.services import maintenance

    started = datetime.fromisoformat(args.started_at) if args.started_at else None
    record_id = maintenance.record_backup(args.status, file_name=args.file, size_bytes=args.size,
                                          started_at=started, step=args.step)  # fmt: skip
    print(f"已记录备份结果 #{record_id}：{args.status}")


def cmd_enqueue(args: argparse.Namespace) -> None:
    """计划任务：flock 防重入 → 入队 → 投递提交，立即退出（《部署与运维方案》§8）。"""
    from datetime import date

    from app.core.timeutil import biz_date
    from app.services.monitoring import scheduling
    from app.tasks import monitor

    run_date = date.fromisoformat(args.run_date) if args.run_date else biz_date()
    result = scheduling.enqueue(args.tier, run_date, manual=args.manual, brand_id=args.brand)
    if result.locked_out:
        print(f"{args.tier} / {run_date} 已有入队进程在运行，本次跳过")
        return
    for task_id in result.created_task_ids:
        monitor.submit_task.delay(task_id)
    print(
        f"{args.tier} / {run_date}：新建 {len(result.created_task_ids)} 个任务，"
        f"已存在跳过 {result.skipped_existing} 个，配额拦截 {len(result.skipped_by_quota)} 个"
    )


def cmd_poll(_: argparse.Namespace) -> None:
    """每 3 分钟：投递一次轮询周期（主路径，非兜底）。"""
    from app.tasks import monitor

    monitor.poll_cycle.delay()
    print("已投递轮询周期")


def cmd_retry_task(args: argparse.Namespace) -> None:
    from app.services.monitoring import polling
    from app.tasks import monitor

    action = polling.retry_task(args.id)
    monitor.dispatch_retry(args.id, action)
    print({"repoll": "已重新轮询拉取（不会重复提交）", "resubmit": "已沿用原 consumerTaskId 重新提交",
           "already_completed": "任务已完成，无需重试"}[action])  # fmt: skip


def cmd_resume_submission(_: argparse.Namespace) -> None:
    from app.services import settings_store

    paused = settings_store.get(settings_store.SUBMISSION_PAUSED)
    settings_store.delete(settings_store.SUBMISSION_PAUSED)
    print(f"已恢复提交（之前的暂停原因：{paused['reason']}）" if paused else "当前没有暂停")


def cmd_sweep_screenshots(_: argparse.Namespace) -> None:
    from app.services.monitoring import screenshots

    r = screenshots.sweep()
    print(f"截图转存：成功 {r.transferred}，失败 {r.failed}，超过 7 天未转存 {r.stale_backlog}")


def cmd_check_balance(_: argparse.Namespace) -> None:
    from app.services import finance

    r = finance.check_balance()
    note = "，已暂停全部提交" if r.paused else ("，已自动解除提交暂停" if r.resumed else "")
    print(f"余额 {r.balance}，近 7 日日均 {r.daily_spend}，约可用 {r.runway_days} 天{note}")


def cmd_reconcile(args: argparse.Namespace) -> None:
    from datetime import date

    from app.services import finance

    r = finance.reconcile(date.fromisoformat(args.date) if args.date else None)
    print(
        f"{r.stat_date} 对账 {r.status}：本地 {r.local_count} 次 / {r.local_amount}，"
        f"供应商 {r.remote_count} 次 / {r.remote_amount}，差异 {r.diff_rate}"
    )


def cmd_measure_price(args: argparse.Namespace) -> None:
    from app.services import audit, finance

    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    results = finance.measure_prices(platforms, modes)
    measured = [{"platform": m.platform_code, "mode": m.mode, "price": str(m.unit_price)} for m in results]
    audit.record(audit.Action.CONFIG_CHANGE, audit.CLI_ACTOR, object_type="price_table", detail={"measured": measured})
    for m in results:
        print(f"{m.platform_code:<16}{m.mode:<18}{m.unit_price if m.unit_price is not None else '未拿到结果'}")
    print("注意：实测会产生真实费用且不计入任何客户成本，当天对账会多出这部分差异")


def cmd_backfill_candidates(args: argparse.Namespace) -> None:
    """按 raw_answer 全部历史重算推荐追问候选池（B-20）。幂等，可随时重跑。"""
    from sqlalchemy import select

    from app.db.models import Brand
    from app.db.session import system_session
    from app.services import candidates

    with system_session() as s, s.begin():
        q = select(Brand.id, Brand.name).where(Brand.deleted_at.is_(None)).order_by(Brand.id)
        if args.brand:
            q = q.where(Brand.id == args.brand)
        for brand_id, name in s.execute(q).all():
            print(f"{name}（品牌 {brand_id}）：候选 {candidates.backfill(s, brand_id)} 条")


def cmd_generate_attributions(args: argparse.Namespace) -> None:
    """每日兜底（E-06、B-04）：先补齐当天还没补算的判定，再给核心层问题生成归因。已成功 / 已跳过的不再调用。"""
    from datetime import date, timedelta

    from app.core.timeutil import biz_date
    from app.services import attribution
    from app.services.monitoring import judgments

    run_date = date.fromisoformat(args.date) if args.date else biz_date() - timedelta(days=1)
    fill = judgments.fill_missing(run_date, brand_id=args.brand)
    if fill.filled or fill.failed:
        print(f"{run_date} 补算判定：成功 {fill.filled} 条，失败 {fill.failed} 条")
    brands = [args.brand] if args.brand else attribution.brands_with_answers(run_date)
    for brand_id in brands:
        counts = attribution.generate_for_brand(brand_id, run_date).counts
        summary = "、".join(f"{k} {v}" for k, v in sorted(counts.items())) or "没有核心层问题"
        print(f"{run_date} 品牌 {brand_id}：{summary}")


def cmd_evaluate_alerts(_: argparse.Namespace) -> None:
    """每天一次（H-10）：提及率骤降（显著性判定）、负面新增与负面率、竞品反超、服务期到期、数据保留期到期（M6）。"""
    from app.services import alert_admin

    r = alert_admin.evaluate()
    print(f"检查了 {r.checked_brands} 个品牌，新发出告警 {r.raised} 条（静默期内的重复告警不再推送）")


def cmd_publish_reminders(args: argparse.Namespace) -> None:
    """每 10 分钟（F-15）：到点的排期推一次提醒，过点 24 小时还没回填链接的再推一次。只提醒，不代发。"""
    from app.services import publishing

    print(f"推送发布提醒 {publishing.send_reminders(workspace_id=args.workspace)} 条")


def cmd_alert_test(args: argparse.Namespace) -> None:
    """告警链路实测（M5）：按真实链路给每个渠道发一条测试消息，打印各渠道结果；有渠道失败即退出码 1。"""
    from app.services import alerts

    results = alerts.send_test(args.channel)
    for name, r in results.items():
        if "ok" not in r:
            print(f"{name}: {r.get('note', '')}")
            continue
        keys = ("status", "errcode", "errmsg", "error")
        detail = "、".join(f"{k}={r[k]}" for k in keys if r.get(k) not in (None, ""))
        print(f"{name}: {'ok' if r['ok'] else '失败'}{'（' + detail + '）' if detail else ''}")
    if not all(r.get("ok", True) for r in results.values()):
        raise AppError("有渠道没推成功：看上面的错误码，企业微信与飞书的错误码含义见各自的机器人文档")


def cmd_retry_alerts(_: argparse.Namespace) -> None:
    """每 10 分钟（M5）：high / critical 级、全部渠道都没推成功的告警重推，最多 3 次。"""
    from app.services import alerts

    print(f"重推送达 {alerts.retry_failed()} 条")


def cmd_schedule_reports(_: argparse.Namespace) -> None:
    """每天一次（M5，G-06）：开了报告周期的客户，最近一个完整周期还没有报告的品牌自动起草；只起草不发布。
    起草了几份就给我们自己的告警渠道发一条提醒（按客户一条）。"""
    from app.services import alerts, reports
    from app.tasks.content import generate_report

    cycle_label = {"weekly": "每周", "monthly": "每月"}
    done = reports.schedule_due()
    for item in done:
        for _, started in item.started:
            generate_report.delay(started.job_id, item.workspace_id, started.report_id)
        brands = "、".join(name for name, _ in item.started)
        alerts.raise_alert(
            "report_drafted", alerts.Level.LOW, f"复盘报告待审阅：{item.workspace_name}",
            f"已按{cycle_label[item.cycle]}周期自动起草 {len(item.started)} 份（{brands}），"
            "几分钟后在「复盘报告」页审阅、发布。定时任务只起草，不会发给客户", workspace_id=item.workspace_id,
        )  # fmt: skip
    print(f"起草 {sum(len(x.started) for x in done)} 份（{len(done)} 个客户）")


def cmd_purge_exports(_: argparse.Namespace) -> None:
    """每天一次（M6，H-20）：过期 7 天的客户数据导出包删文件，记录留着。"""
    from app.services import data_export

    print(f"删除过期的导出包 {data_export.purge_expired()} 个")


def cmd_archive_partitions(args: argparse.Namespace) -> None:
    """每月一次（M6，H-04）：12 个月以前的分区按客户导出到对象存储、读回校验、登记；删除仍由人执行（打印 SQL）。"""
    from app.services import partition_archive as pa

    results = pa.archive(args.keep_months, dry_run=args.dry_run)
    if not results:
        print(f"没有早于 {args.keep_months} 个月的分区")
        return
    print(("将归档：\n" if args.dry_run else "已归档并校验：\n") + pa.describe(results))
    if not args.dry_run:
        print("\n确认无误后用迁移角色执行（geo_app 没有这个权限；《运维手册》§5.3）：")
        for m in results:
            print(f"-- {m.month:%Y-%m}\n{pa.drop_sql(m.month)}")


def cmd_crontab(args: argparse.Namespace) -> None:
    """按计划任务清单（app/core/schedule.py）打印 crontab 行：外层 flock、绝对路径（M7）。

    --baota：宝塔不收 cron 表达式，按「添加任务」表单的字段逐条打印，执行周期已换算好。
    """
    from app.config import PROJECT_ROOT
    from app.core.schedule import baota, crontab
    from app.providers import is_ready

    render = baota if args.baota else crontab
    print(render(PROJECT_ROOT, sys.executable, provider_ready=is_ready()), end="")


def cmd_preflight(_: argparse.Namespace) -> None:
    """上线前自检（M7）：逐项通过 / 提醒 / 失败 / 跳过，不打印任何密钥；有失败返回非零。"""
    from app.services import preflight

    ctx = preflight.Context(settings=get_settings())
    text, failed = preflight.report(ctx, preflight.run(ctx))
    print(text)
    if failed:
        raise SystemExit(f"{failed} 项失败：按每项后面的说明修好后重跑")


def cmd_sync_prompts(_: argparse.Namespace) -> None:
    from app.services import audit, llm_admin

    r = llm_admin.sync_prompts()
    if r.added:
        audit.record(
            audit.Action.CONFIG_CHANGE, audit.CLI_ACTOR, object_type="prompt_template", detail={"added": r.added}
        )
    added, activated = "、".join(r.added) or "—", "、".join(r.activated) or "—"
    print(f"新增 {len(r.added)} 个：{added}；已存在跳过 {len(r.skipped)} 个；新启用：{activated}")


def cmd_export_prompts(args: argparse.Namespace) -> None:
    """在线编辑出的 prompt 版本导回版本库（H-13）：只写还没有文件的版本，不覆盖。导出后同步文档再提交。"""
    from pathlib import Path

    from app.llm import prompts
    from app.services import llm_admin

    out = Path(args.out) if args.out else prompts.PROMPT_DIR
    written = llm_admin.export_prompts(out, task_type=args.task, version=args.version)
    for path in written:
        print(f"已写入 {path}")
    print(f"共 {len(written)} 个文件（已有的跳过）；记得把正文同步进《Prompt 设计规范》再提交")


def cmd_llm_smoke(_: argparse.Namespace) -> None:
    """部署后冒烟：每个路由的主模型各调一次最小请求，验证密钥、网络与单价配置（会产生极少量费用）。"""
    from app.config import get_settings
    from app.llm import gateway

    print(f"大模型后端：{get_settings().effective_llm_backend}")
    failed = 0
    for r in gateway.smoke():
        cost = "单价未配置" if r.cost is None else f"¥{r.cost}"
        status = "成功" if r.ok else f"失败：{r.error}"
        print(f"{r.task_type:<14}{r.provider}/{r.model:<22}{status}  {r.latency_ms} ms  "
              f"输入 {r.input_tokens} / 输出 {r.output_tokens} token  {cost}")  # fmt: skip
        failed += not r.ok
    if failed:
        raise SystemExit(f"{failed} 个路由冒烟失败")


def cmd_reembed(args: argparse.Namespace) -> None:
    """配好 / 换了（同维度的）embedding 模型后，给知识库里还没有当前模型向量的切块补上（会产生少量费用）。"""
    from app.services.knowledge import documents

    r = documents.reembed(limit_documents=args.limit)
    if r.model_id is None:
        raise SystemExit("没有配置 EMBEDDING_PROVIDER：知识库按关键词检索，无需补嵌")
    print(f"embedding 模型 {r.model_id}：补嵌 {r.documents} 份文档、{r.chunks} 个切块；失败 {r.failed} 份")
    if r.failed:
        raise SystemExit(f"{r.failed} 份文档补嵌失败，稍后重跑")


COMMANDS: dict[str, tuple[Callable[[argparse.Namespace], None], str]] = {
    "check-balance": (cmd_check_balance, "查余额（每 6 小时）：不足告警，归零暂停提交，恢复后自动解除"),
    "reconcile": (cmd_reconcile, "每日对账：本地成本与供应商对账汇总比对，差异超 1%% 告警"),  # argparse 帮助要写 %%
    "measure-price": (cmd_measure_price, "单价实测：各平台各模式跑一条样本，更新 price_table（会产生费用）"),
    "enqueue": (cmd_enqueue, "按 tier 入队今天到期的检测（计划任务调用，外层加 flock）"),
    "poll": (cmd_poll, "投递一次轮询周期（每 3 分钟）"),
    "retry-task": (cmd_retry_task, "重试一个检测任务：已提交的重新轮询，未提交的沿用原 ID 重提"),
    "resume-submission": (cmd_resume_submission, "解除提交暂停（鉴权失效修复后手动执行）"),
    "sweep-screenshots": (cmd_sweep_screenshots, "补传未转存的截图，并检查堆积"),
    "create-owner": (cmd_create_owner, "产生第一个 owner 账号的邀请（仅在尚无 owner 时可用）"),
    "reset-mfa": (cmd_reset_mfa, "重置某用户的 MFA（需要服务器 SSH，见《运维手册》§3.13）"),
    "sweep-jobs": (cmd_sweep_jobs, "把心跳超时的异步任务标为失败"),
    "create-partitions": (cmd_create_partitions, "创建未来几个月的分区（每月 25 日计划任务）"),
    "backfill-candidates": (cmd_backfill_candidates, "按历史回答重算推荐追问候选池（幂等）"),
    "generate-attributions": (cmd_generate_attributions, "归因预生成的每日兜底：补算缺失判定 + 核心层问题归因（幂等）"),
    "evaluate-alerts": (cmd_evaluate_alerts, "指标类告警每日评估：提及率骤降、负面、竞品反超、服务期与数据保留期到期"),
    "sync-prompts": (cmd_sync_prompts, "把 app/prompts/ 的 prompt 基线导入数据库（已存在的版本跳过）"),
    "llm-smoke": (cmd_llm_smoke, "大模型冒烟：每个路由的主模型各调用一次（部署后跑，会产生极少量费用）"),
    "export-prompts": (cmd_export_prompts, "把在线编辑出的 prompt 版本导回 app/prompts（只写新文件，不覆盖）"),
    "record-backup": (cmd_record_backup, "备份脚本跑完写一条备份记录（成功带文件与大小，失败带出错的步骤）"),
    "publish-reminders": (cmd_publish_reminders, "计划发布提醒：到点推一次，过点 24 小时未回填链接再推一次"),
    "reembed": (cmd_reembed, "知识库补嵌：没有当前 embedding 模型向量的切块补上（配好或换了模型后跑）"),
    "alert-test": (cmd_alert_test, "告警链路实测：每个渠道发一条测试消息，打印结果与错误码（配好渠道后跑）"),
    "retry-alerts": (cmd_retry_alerts, "告警推送失败重推（每 10 分钟）：high / critical 级全部渠道失败的，最多 3 次"),
    "schedule-reports": (
        cmd_schedule_reports,
        "按客户的报告周期自动起草复盘报告（每天一次）：只起草，审阅发布由人来",
    ),
    "purge-exports": (cmd_purge_exports, "删除过期的客户数据导出包（每天一次）：只删文件，导出记录留着"),
    "archive-partitions": (cmd_archive_partitions, "旧分区归档（每月一次）：按客户导出、校验、登记，打印删除 SQL"),
    "crontab": (cmd_crontab, "打印全部计划任务的 crontab 行（外层 flock、绝对路径）；--baota 按宝塔表单逐条打印"),
    "preflight": (cmd_preflight, "上线前自检：配置、心跳、数据库、Redis 与 Worker、对象存储、服务器（部署后也跑）"),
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
        if name == "enqueue":
            p.add_argument("--tier", required=True, choices=["core", "important", "longtail", "control"])
            p.add_argument("--run-date", help="YYYY-MM-DD，默认今天（北京时间）")
            p.add_argument("--manual", action="store_true", help="手动补跑：不看频率，ID 追加 -m{n}")
            p.add_argument("--brand", type=int, help="只跑这个品牌（配合 --manual）")
        if name == "generate-attributions":
            p.add_argument("--date", help="YYYY-MM-DD，默认昨天（北京时间）")
            p.add_argument("--brand", type=int, help="只跑这个品牌，默认全部")
        if name == "backfill-candidates":
            p.add_argument("--brand", type=int, help="只重算这个品牌，默认全部")
        if name == "retry-task":
            p.add_argument("--id", type=int, required=True)
        if name == "reconcile":
            p.add_argument("--date", help="YYYY-MM-DD，默认昨天（北京时间）")
        if name == "record-backup":
            p.add_argument("--status", required=True, choices=["succeeded", "failed"])
            p.add_argument("--file", help="生成的备份文件名")
            p.add_argument("--size", type=int, help="备份文件字节数")
            p.add_argument("--started-at", help="开始时间（ISO 8601，带时区）")
            p.add_argument("--step", help="失败时出错的步骤")
        if name == "export-prompts":
            p.add_argument("--task", help="只导这个任务，默认全部")
            p.add_argument("--version", help="只导这个版本，如 v2")
            p.add_argument("--out", help="输出目录，默认 app/prompts")
        if name == "publish-reminders":
            p.add_argument("--workspace", type=int, help="只处理这个客户，默认全部")
        if name == "reembed":
            p.add_argument("--limit", type=int, help="最多处理多少份文档，默认全部")
        if name == "archive-partitions":
            p.add_argument("--keep-months", type=int, default=12, help="保留最近几个月的分区不归档，默认 12")
            p.add_argument("--dry-run", action="store_true", help="只列出要归档的分区与行数")
        if name == "alert-test":
            p.add_argument("--channel", choices=["wecom", "feishu", "email"], help="只测这个渠道，默认全部已配置的")
        if name == "crontab":
            p.add_argument("--baota", action="store_true", help="按宝塔「添加任务」表单的字段逐条打印")
        if name == "measure-price":
            p.add_argument("--platforms", required=True, help="逗号分隔，如 doubao,yuanbao,deepseek")
            p.add_argument("--modes", default="search,reasoning_search")
    return parser


def job_name(args: argparse.Namespace) -> str:
    """上报心跳用的名称，与计划任务清单（app/core/schedule.py）的名称一致：入队按 tier 分开。"""
    return f"{args.command}-{args.tier}" if args.command == "enqueue" else args.command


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
        with heartbeat(job_name(args)):
            func(args)
    except AppError as exc:
        print(f"失败：{exc.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
