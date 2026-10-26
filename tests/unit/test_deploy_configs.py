"""服务器上照抄的两份配置（deploy/nginx-site.conf、deploy/supervisor/geo.conf）与文档、部署脚本一致。"""

import configparser
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NGINX = ROOT / "deploy" / "nginx-site.conf"
SUPERVISOR = ROOT / "deploy" / "supervisor" / "geo.conf"
DOC = ROOT / "开发文档" / "GEO系统-08-部署与运维方案.md"


def locations(text: str) -> dict[str, list[str]]:
    """location 参数 → 指令列表（去掉注释、合并空白）。我们的 location 里没有嵌套的大括号。"""
    text = re.sub(r"#[^\n]*", "", text)
    out = {}
    for args, body in re.findall(r"location\s+([^{]+?)\s*\{(.*?)\}", text, re.S):
        out[args] = [" ".join(d.split()) for d in body.split(";") if d.strip()]
    return out


def doc_nginx() -> str:
    text = DOC.read_text(encoding="utf-8").replace("\r\n", "\n")
    section = text.split("\n## 10. ", 1)[1].split("\n## 11. ", 1)[0]
    return "\n".join(re.findall(r"```nginx\n(.*?)```", section, re.S))


def test_nginx_site_matches_the_doc():
    """《部署与运维方案》§10、§10.1 讲每段为什么这样写，deploy/nginx-site.conf 是照抄用的：两边逐条一致。"""
    assert locations(NGINX.read_text(encoding="utf-8")) == locations(doc_nginx())


def test_nginx_locations_are_not_overridden_by_regex():
    """宝塔站点配置自带按扩展名匹配的正则 location，正则优先于普通前缀：除了 / 与精确匹配，都要 ^~。"""
    text = NGINX.read_text(encoding="utf-8")
    locs = locations(text)
    assert set(locs) == {"^~ /assets/", "/", "^~ /c/", "= /c", "^~ /api/", "^~ /hook/mlzs/"}
    assert "client_max_body_size 12m" in locs["^~ /api/"]  # 知识库上传 10 MB，默认 1m 会直接 413
    assert "access_log off" in locs["^~ /hook/mlzs/"]  # 回调路径里含密钥
    (zone,) = re.findall(r"^limit_req_zone \S+ zone=(\w+):", text, re.M)
    assert any(d.startswith(f"limit_req zone={zone} ") for d in locs["^~ /hook/mlzs/"])
    pasted = text.split("# ======== 第二段", 1)[1]
    assert not re.search(r"^\s*root\s", pasted, re.M)  # root 由宝塔的「网站目录」管，粘贴段里不写


def test_supervisor_programs_match_deploy_script():
    cfg = configparser.RawConfigParser(inline_comment_prefixes=None)
    cfg.read(SUPERVISOR, encoding="utf-8")
    assert cfg.sections() == ["program:geo-api", "program:geo-worker"]
    deploy = (ROOT / "deploy" / "deploy.sh").read_text(encoding="utf-8")
    (restart,) = re.findall(r'^RESTART_CMD="\$\{RESTART_CMD:-(.+)\}"$', deploy, re.M)
    assert restart == "supervisorctl restart geo-api geo-worker"
    profiles = {"program:geo-api": '"api"', "program:geo-worker": '"worker"'}
    for section in cfg.sections():
        prog = cfg[section]
        argv = shlex.split(prog["command"])
        assert argv[0].startswith("/www/wwwroot/geo/venv/bin/"), argv[0]
        assert prog["directory"] == "/www/wwwroot/geo"
        assert prog["environment"] == f"DB_POOL_PROFILE={profiles[section]}"
        assert prog["stdout_logfile"].startswith("/www/wwwroot/geo/logs/")
        assert prog["stopasgroup"] == prog["killasgroup"] == "true"
    api = shlex.split(cfg["program:geo-api"]["command"])
    assert "--no-access-log" in api and api[api.index("--host") + 1] == "127.0.0.1"
    worker = shlex.split(cfg["program:geo-worker"]["command"])
    assert worker[worker.index("-P") + 1] == "gevent"
    assert int(cfg["program:geo-worker"]["stopwaitsecs"]) >= 60
