"""计划任务清单的唯一来源（《部署与运维方案》§8，M7 第 2 批）。

crontab 按 `python -m app.cli crontab` 的输出配置，宝塔面板按 `crontab --baota`（执行周期已换算）；
上线前自检（preflight）按它检查每个任务的心跳地址；测试核对《部署与运维方案》§8 与 §13.1 的表、`.env.example`
与它逐项一致。加计划任务只改这里。

服务器时区是北京时间（Asia/Shanghai），cron 表达式按它写。
"""

import re
import shlex
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CronJob:
    name: str  # 心跳与锁文件用的名称，与 CLI 上报心跳的 job_name() 一致
    title: str  # 与《部署与运维方案》§8 表格第一列一致
    when: str  # 与表格第二列开头一致
    cron: str
    command: str  # app.cli 的子命令与参数；script=True 时是相对项目目录的 bash 脚本
    grace: str  # 外部心跳服务的宽限（§13.1）：超过「周期 + 宽限」没收到 ping 就告警
    script: bool = False
    provider: bool = False  # 依赖检测数据源：适配器没实现时（B-02 接入前）会失败，先不加（M7 实测）

    @property
    def heartbeat_env(self) -> str:
        return "HEARTBEAT_URL_" + self.name.upper().replace("-", "_")

    @property
    def lock_file(self) -> str:
        """flock 的锁文件；部署脚本拿着全部锁，部署期间计划任务的那一次直接跳过。"""
        return f"/tmp/geo_{self.name.replace('-', '_')}.lock"  # noqa: S108  单用户服务器，沿用 §8 的写法

    def shell(self, root: Path, python: str) -> str:
        """外层 flock 防重入，绝对路径，不依赖 PATH 与 source activate。"""
        if self.script:
            inner = f"cd {shlex.quote(str(root))} && bash {shlex.quote(str(root / self.command))}"
        else:
            inner = f"cd {shlex.quote(str(root))} && {shlex.quote(python)} -m app.cli {self.command}"
        return f"/usr/bin/flock -n {self.lock_file} -c {shlex.quote(inner)}"


SCHEDULE: tuple[CronJob, ...] = (
    # provider=True：依赖检测数据源（M7 在空库、模力指数适配器未实现时逐个实跑，只有这 7 个失败）
    CronJob("enqueue-core", "核心层入队", "每天 02:00", "0 2 * * *", "enqueue --tier core", "2 小时", provider=True),
    CronJob(
        "enqueue-control", "对照组入队", "每天 02:30", "30 2 * * *", "enqueue --tier control", "2 小时", provider=True
    ),
    CronJob(
        "enqueue-important",
        "重要层入队",
        "周一、周四 03:00",
        "0 3 * * 1,4",
        "enqueue --tier important",
        "2 小时",
        provider=True,
    ),
    CronJob(
        "enqueue-longtail",
        "长尾层入队",
        "每月 1、15 日 04:00",
        "0 4 1,15 * *",
        "enqueue --tier longtail",
        "2 小时",
        provider=True,
    ),
    CronJob("poll", "待完成任务轮询", "每 3 分钟", "*/3 * * * *", "poll", "15 分钟"),
    CronJob("sweep-screenshots", "截图补传与堆积检查", "每天 06:00", "0 6 * * *", "sweep-screenshots", "2 小时"),
    CronJob("sweep-jobs", "卡住的异步任务清扫", "每 5 分钟", "*/5 * * * *", "sweep-jobs", "15 分钟"),
    CronJob("check-balance", "API 余额检查", "每 6 小时", "0 */6 * * *", "check-balance", "1 小时", provider=True),
    CronJob("reconcile", "每日费用对账", "每天 09:00", "0 9 * * *", "reconcile", "2 小时", provider=True),
    CronJob("evaluate-alerts", "指标类告警评估", "每天 09:30", "30 9 * * *", "evaluate-alerts", "2 小时"),
    CronJob(
        "generate-attributions",
        "归因预生成兜底",
        "每天 07:30",
        "30 7 * * *",
        "generate-attributions",
        "2 小时",
        provider=True,
    ),
    CronJob("backup", "数据库备份", "每天 05:00", "0 5 * * *", "scripts/backup.sh", "2 小时", script=True),
    CronJob("create-partitions", "月度分区创建", "每月 25 日 04:30", "30 4 25 * *", "create-partitions", "1 天"),
    CronJob("publish-reminders", "计划发布提醒", "每 10 分钟", "*/10 * * * *", "publish-reminders", "30 分钟"),
    CronJob("retry-alerts", "告警推送失败重推", "每 10 分钟", "*/10 * * * *", "retry-alerts", "30 分钟"),
    CronJob("schedule-reports", "定时起草复盘报告", "每天 06:30", "30 6 * * *", "schedule-reports", "2 小时"),
    CronJob("purge-exports", "过期导出包清理", "每天 05:30", "30 5 * * *", "purge-exports", "2 小时"),
    CronJob("archive-partitions", "旧分区归档", "每月 2 日 03:30", "30 3 2 * *", "archive-partitions", "1 天"),
)


WEEKDAYS = "日一二三四五六日"  # cron 的周几：0 与 7 都是周日


def baota_periods(cron: str) -> list[tuple[str, str]]:
    """cron 换成宝塔「执行周期」的选法：[(下拉框选项, 要填的值)]。

    宝塔不收 cron 表达式，一个任务只能选一个周几 / 一个日期：「周一、周四」「每月 1、15 日」拆成多条。
    宝塔表示不了的写法直接报错（测试保证清单里每一条都换得了）。
    """
    minute, hour, dom, month, dow = cron.split()
    every = re.compile(r"\*/(\d+)")
    if month == "*":
        if (m := every.fullmatch(minute)) and hour == dom == dow == "*":
            return [("N分钟", f"{m[1]} 分钟")]
        if minute.isdigit() and (h := every.fullmatch(hour)) and dom == dow == "*":
            return [("N小时", f"每 {h[1]} 小时，第 {int(minute)} 分钟")]
        if minute.isdigit() and hour.isdigit():
            at = f"{int(hour):02d}:{int(minute):02d}"
            days = dom.split(",")
            weekdays = dow.split(",")
            if dom == dow == "*":
                return [("每天", at)]
            if dom == "*" and all(d.isdigit() and int(d) < len(WEEKDAYS) for d in weekdays):
                return [("每星期", f"周{WEEKDAYS[int(d)]} {at}") for d in weekdays]
            if dow == "*" and all(d.isdigit() and 1 <= int(d) <= 31 for d in days):
                return [("每月", f"{int(d)} 日 {at}") for d in days]
    raise ValueError(f"宝塔的执行周期表示不了：{cron}")


def baota(root: Path, python: str, *, provider_ready: bool = True) -> str:
    """按宝塔「计划任务 → 添加任务」表单逐条打印；依赖检测数据源的任务在适配器没实现时不列，只在末尾点名。"""
    jobs = [job for job in SCHEDULE if provider_ready or not job.provider]
    forms = [(job, period) for job in jobs for period in baota_periods(job.cron)]
    lines = [
        "# 宝塔「计划任务 → 添加任务」逐条照填（python -m app.cli crontab --baota 生成；服务器时区须为 Asia/Shanghai）",
        "#   任务类型选「Shell脚本」，执行用户选 root（有这一项时）；任务名称、执行周期、脚本内容按下面每条填",
        "#   外部心跳：每个任务在心跳服务里建一个检查（拆开的几条共用一个），周期填 cron 表达式、时区 Asia/Shanghai、",
        "#   宽限按每条写的；ping 地址写进 .env 里对应的 HEARTBEAT_URL_*（《部署与运维方案》§13.1）",
        f"#   一共 {len(forms)} 条",
    ]
    for n, (job, (option, value)) in enumerate(forms, 1):
        split = len(baota_periods(job.cron)) > 1
        lines += [
            "",
            f"[{n}/{len(forms)}] {job.title}",
            f"  任务名称：geo {job.title}" + (f"（{value.rsplit(' ', 1)[0]}）" if split else ""),
            f"  执行周期：选「{option}」，{value}",
            f"  脚本内容：{job.shell(root, python)}",
            f"  外部心跳：{job.heartbeat_env}，cron {job.cron}，宽限 {job.grace}"
            + ("（几条共用一个检查）" if split else ""),
        ]
    skipped = [job.title for job in SCHEDULE if job not in jobs]
    if skipped:
        lines += [
            "",
            f"# 下面 {len(skipped)} 个依赖检测数据源，模力指数适配器接入（B-02）前一跑就失败，现在不要加：",
            "#   " + "、".join(skipped),
            "# 接入后重新运行本命令，按同样方式加上",
        ]
    return "\n".join(lines) + "\n"


def crontab(root: Path, python: str, *, provider_ready: bool = True) -> str:
    """provider_ready=False（检测数据源适配器还没实现）时，依赖它的任务整行注释掉，接入后重新生成再加。"""
    lines = [
        "# 计划任务（python -m app.cli crontab 生成；服务器时区须为 Asia/Shanghai）",
        "# 宝塔面板不收 cron 表达式：用 python -m app.cli crontab --baota，按「添加任务」表单的字段逐条打印",
        "# 外部心跳服务：每个任务建一个检查，周期填同一个 cron 表达式、时区 Asia/Shanghai、宽限按注释，",
        "#       ping 地址写进 .env 里对应的 HEARTBEAT_URL_*（《部署与运维方案》§13.1）",
        "",
    ]
    for job in SCHEDULE:
        lines.append(f"# {job.title} —— {job.when}（心跳 {job.heartbeat_env}，宽限 {job.grace}）")
        line = f"{job.cron} {job.shell(root, python)}"
        if job.provider and not provider_ready:
            lines.append("# ↓ 依赖检测数据源，适配器接入（B-02）前会失败：先不加，接入后重新生成")
            line = "# " + line
        lines.append(line)
    return "\n".join(lines) + "\n"
