"""计划任务清单（M7 第 2 批）：app/core/schedule.py 与《部署与运维方案》§8 的表、.env.example、CLI、backup.sh 一致。"""

import re
import shlex
from pathlib import Path

from app import cli
from app.core.schedule import SCHEDULE, crontab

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
