"""计划任务清单（M7 第 2 批）：app/core/schedule.py 与《部署与运维方案》§8 的表、.env.example、CLI、backup.sh 一致。"""

import re
import shlex
from pathlib import Path

import pytest

from app import cli
from app.core.schedule import SCHEDULE, baota, baota_periods, crontab

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "开发文档" / "GEO系统-08-部署与运维方案.md"


def doc_rows() -> dict[str, list[str]]:
    """§8「计划任务清单」表里带命令（反引号）的行：任务名 → [任务名, 频率, 命令与心跳变量]。"""
    text = DOC.read_text(encoding="utf-8").replace("\r\n", "\n")
    section = text.split("### 计划任务清单", 1)[1].split("\n### ", 1)[0]
    rows = {}
    for line in section.splitlines():
        if not line.startswith("| ") or line.startswith(("| 任务", "|---")):
            continue
        cells = [c.strip().replace("**", "") for c in line.strip().strip("|").split("|")]
        if "`" in cells[2]:  # 磁盘水位（宝塔监控）、日志清理（logrotate）不是本系统的命令
            rows[cells[0]] = cells
    return rows


def test_doc_table_matches_schedule():
    rows = doc_rows()
    assert set(rows) == {job.title for job in SCHEDULE}
    for job in SCHEDULE:
        title, when, command = rows[job.title]
        assert when.startswith(job.when), (job.title, when)
        expected = f"bash {job.command}" if job.script else job.command
        assert re.findall(r"`([^`]+)`", command)[0] == expected, job.title
        heartbeats = [
            v.replace("...", "HEARTBEAT_URL") for v in re.findall(r"`((?:HEARTBEAT_URL|\.\.\.)_\w+)`", command)
        ]
        assert heartbeats == [job.heartbeat_env], job.title


def test_env_example_lists_every_heartbeat_once():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    keys = re.findall(r"^(HEARTBEAT_URL_\w+)=", text, re.M)
    assert sorted(keys) == sorted(job.heartbeat_env for job in SCHEDULE)


def test_every_command_parses_and_reports_the_same_heartbeat():
    parser = cli.build_parser()
    for job in SCHEDULE:
        if job.script:
            continue
        args = parser.parse_args(shlex.split(job.command))
        assert cli.job_name(args) == job.name


def test_backup_script_uses_the_same_heartbeat():
    (backup,) = [job for job in SCHEDULE if job.script]
    assert (ROOT / backup.command).is_file()
    assert f"{backup.heartbeat_env}=" in (ROOT / backup.command).read_text(encoding="utf-8")


def test_crontab_lines_are_absolute_and_locked():
    root, python = Path("/www/wwwroot/geo"), "/www/wwwroot/geo/venv/bin/python"
    lines = [line for line in crontab(root, python).splitlines() if line and not line.startswith("#")]
    assert len(lines) == len(SCHEDULE)
    locks = set()
    field = r"(\*|\*/\d+|\d+(,\d+)*)"
    for job, line in zip(SCHEDULE, lines, strict=True):
        fields, rest = line.split(" ", 5)[:5], line.split(" ", 5)[5]
        assert " ".join(fields) == job.cron and all(re.fullmatch(field, f) for f in fields), line
        argv = shlex.split(rest)
        assert argv[:2] == ["/usr/bin/flock", "-n"] and argv[3] == "-c", line
        locks.add(argv[2])
        inner = shlex.split(argv[4])
        assert inner[:3] == ["cd", str(root), "&&"]
        if job.script:
            assert inner[3:] == ["bash", str(root / job.command)]
        else:
            assert inner[3:6] == [python, "-m", "app.cli"] and inner[6:] == shlex.split(job.command)
    assert len(locks) == len(SCHEDULE)  # 每个任务一把锁，互不挡


def test_heartbeat_grace_table_matches_schedule():
    """§13.1 的心跳宽限表：每个计划任务一行，周期与宽限与清单一致（首次部署照它在心跳服务里建检查）。"""
    text = DOC.read_text(encoding="utf-8").replace("\r\n", "\n")
    section = text.split("| 任务 | 周期 | 宽限 |", 1)[1].split("\n\n", 1)[0]
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in section.splitlines()[2:]]
    assert rows == [[job.title, job.when, job.grace] for job in SCHEDULE]


def test_crontab_comments_out_provider_jobs_until_adapter_ready():
    """检测数据源适配器没实现（B-02 接入前）：依赖它的 7 个任务整行注释掉，其余照常。"""
    text = crontab(Path("/www/wwwroot/geo"), "/x/python", provider_ready=False)
    active = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert len(active) == len([j for j in SCHEDULE if not j.provider]) == 11
    assert not any("enqueue" in line or "check-balance" in line for line in active)
    assert sum(1 for line in text.splitlines() if line.startswith("# ") and "flock" in line) == 7


def test_every_job_converts_to_a_baota_period():
    """宝塔不收 cron 表达式：清单里每一条都要换得成「执行周期」的选法，以后加了换不了的写法这里失败。"""
    for job in SCHEDULE:
        assert baota_periods(job.cron), job.title
    assert baota_periods("*/3 * * * *") == [("N分钟", "3 分钟")]
    assert baota_periods("0 */6 * * *") == [("N小时", "每 6 小时，第 0 分钟")]
    assert baota_periods("30 9 * * *") == [("每天", "09:30")]
    assert baota_periods("0 3 * * 1,4") == [("每星期", "周一 03:00"), ("每星期", "周四 03:00")]
    assert baota_periods("0 3 * * 0") == baota_periods("0 3 * * 7") == [("每星期", "周日 03:00")]
    assert baota_periods("0 4 1,15 * *") == [("每月", "1 日 04:00"), ("每月", "15 日 04:00")]


@pytest.mark.parametrize(
    "cron", ["0 2 * 1 *", "15,45 * * * *", "0 2-4 * * *", "*/3 2 * * *", "0 3 1 * 1", "0 3 * * 8", "0 3 32 * *"]
)
def test_baota_rejects_what_it_cannot_express(cron):
    with pytest.raises(ValueError, match="宝塔"):
        baota_periods(cron)


def test_baota_forms_cover_the_schedule():
    """每条表单的脚本内容就是 crontab 里那一行的命令；拆开的几条任务名称不同、命令相同；B-02 前 7 个不列。"""
    root, python = Path("/www/wwwroot/geo"), "/www/wwwroot/geo/venv/bin/python"
    for ready, count in ((True, 20), (False, 11)):
        text = baota(root, python, provider_ready=ready)
        names = re.findall(r"^  任务名称：(.+)$", text, re.M)
        scripts = re.findall(r"^  脚本内容：(.+)$", text, re.M)
        periods = re.findall(r"^  执行周期：选「(.+?)」", text, re.M)
        assert len(names) == len(scripts) == len(periods) == count
        assert len(set(names)) == count  # 宝塔里按名称区分，拆开的两条不能重名
        jobs = [j for j in SCHEDULE if ready or not j.provider]
        assert set(scripts) == {j.shell(root, python) for j in jobs}
        assert f"一共 {count} 条" in text
    skipped = baota(root, python, provider_ready=False).split("现在不要加", 1)[1]
    assert all(j.title in skipped for j in SCHEDULE if j.provider)


def test_crontab_cli_prints_baota_forms(capsys, monkeypatch):
    monkeypatch.setattr("app.providers.is_ready", lambda name=None: False)
    cli.cmd_crontab(cli.build_parser().parse_args(["crontab", "--baota"]))
    out = capsys.readouterr().out
    assert "任务名称：geo 待完成任务轮询" in out and "一共 11 条" in out
    cli.cmd_crontab(cli.build_parser().parse_args(["crontab"]))
    assert "*/3 * * * * /usr/bin/flock" in capsys.readouterr().out
