"""客户数据导出（H-20，M6 第 1 批）：发起、打包、下载、过期、并发与作用域。导出不越界的金丝雀测试在
tests/security/test_data_export_leak.py。"""

import csv
import hashlib
import io
import json
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.storage import get_storage
from app.core.timeutil import utcnow
from app.db.models import AsyncJob, AuditLog, Correction, Question, RawAnswer, Report, Workspace, WorkspaceExport
from app.db.session import system_session
from app.services import data_export, reports
from app.services.audit import Actor
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture


@pytest.fixture
def owner(make_user, login):
    user = make_user([("owner", None)], mfa=True)
    return user, login(user)


def _url(ws: int, tail: str = "") -> str:
    return f"/api/system/workspaces/{ws}/data-exports{tail}"


def _rows(zf: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    raw = zf.read(name)
    assert raw.startswith(b"\xef\xbb\xbf"), f"{name} 没有 BOM，Excel 打开会乱码"
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))


def _with_screenshots(ws: int, n: int = 2) -> list[int]:
    """Mock 数据源的截图要经转存任务，测试里直接放两张：返回带截图的回答 id。"""
    with system_session() as s, s.begin():
        rows = s.execute(
            select(RawAnswer.id, RawAnswer.run_date).join(Question, Question.id == RawAnswer.question_id)
            .where(RawAnswer.workspace_id == ws, Question.tier != "control").order_by(RawAnswer.id).limit(n)
        ).all()  # fmt: skip
        for answer_id, run_date in rows:
            key = f"screenshots/{ws}/{run_date:%Y%m}/{answer_id}.png"
            get_storage().put(key, b"\x89PNG-" + str(answer_id).encode(), "image/png")
            s.execute(update(RawAnswer).where(RawAnswer.id == answer_id, RawAnswer.run_date == run_date)
                      .values(screenshot_oss_key=key))  # fmt: skip
    return [r.id for r in rows]


def _export(client, headers, ws: int, **body) -> tuple[dict, zipfile.ZipFile]:
    resp = client.post(_url(ws), headers=headers, json=body)
    assert resp.status_code == 202, resp.text
    out = resp.json()
    assert out["status"] == "succeeded", out  # 测试环境 Celery 同步执行
    dl = client.get(_url(ws, f"/{out['id']}/download"), headers=headers)
    assert dl.status_code == 200, dl.text
    assert dl.headers["content-type"] == "application/zip"
    assert dl.headers["content-disposition"].startswith('attachment; filename="data-export-')
    assert len(dl.content) == out["size_bytes"] and hashlib.sha256(dl.content).hexdigest() == out["sha256"]
    return out, zipfile.ZipFile(io.BytesIO(dl.content))


def test_export_package_matches_client_view(client, owner, monitored_brand, prompts_synced):  # noqa: F811
    user, headers = owner
    ws, brand = monitored_brand()
    _with_screenshots(ws)
    with system_session() as s, s.begin():
        answers = s.execute(
            select(RawAnswer.id, RawAnswer.run_date, RawAnswer.sentiment, RawAnswer.screenshot_oss_key, Question.tier)
            .join(Question, Question.id == RawAnswer.question_id).where(RawAnswer.workspace_id == ws)
        ).all()  # fmt: skip
        customer = [a for a in answers if a.tier != "control"]
        control = [a for a in answers if a.tier == "control"]
        target = customer[0]
        s.add(Correction(workspace_id=ws, run_date=target.run_date, answer_id=target.id, field="sentiment",
                         original_value=target.sentiment, corrected_value="negative", note="复核"))  # fmt: skip
        control_text = s.scalar(select(Question.text).where(Question.brand_id == brand, Question.tier == "control"))
    started = reports.start(ws, brand, customer[0].run_date, customer[0].run_date, platforms=None, title=None,
                            user_id=None)  # fmt: skip
    reports.generate(ws, started.report_id)
    actor = Actor(user_id=user.id, email=user.email)
    with system_session() as s, s.begin():
        r = s.get(Report, started.report_id)
        reports.review(s, r, actor)
        reports.publish(s, r, actor)
        pptx_key = r.pptx_oss_key
    shots = [a for a in customer if a.screenshot_oss_key]
    assert control and shots, "夹具里应有对照组回答与截图，否则测试空转"

    out, zf = _export(client, headers, ws, include_screenshots=True)
    names = set(zf.namelist())
    d = f"brand-{brand}/"
    expected = {"README.txt", "manifest.json", "brands.csv", f"{d}answers.csv", f"{d}answer_sources.csv",
                f"{d}answer_rankings.csv", f"{d}questions.csv", f"{d}reports.csv", f"{d}guideline.json"}  # fmt: skip
    assert expected <= names
    assert all(n.isascii() for n in names), "文件名要只用 ASCII（老版本 Windows 解压中文名会乱码）"

    manifest = json.loads(zf.read("manifest.json"))
    for f in manifest["files"]:
        assert hashlib.sha256(zf.read(f["name"])).hexdigest() == f["sha256"], f["name"]
    assert {f["name"] for f in manifest["files"]} == names - {"manifest.json"}

    rows = _rows(zf, f"{d}answers.csv")
    assert sorted(int(r["回答编号"]) for r in rows) == sorted(a.id for a in customer)  # 对照组的回答不进包
    assert next(r for r in rows if int(r["回答编号"]) == target.id)["情感"] == "负面"  # 校正后的有效值
    assert out["summary"]["answers"] == len(customer) and out["summary"]["screenshots"] == len(shots)
    assert all(f"{d}screenshots/{a.id}.png" in names for a in shots)
    questions = _rows(zf, f"{d}questions.csv")
    assert control_text not in {q["问题"] for q in questions} and len(questions) == 2
    for name in names:
        assert control_text.encode() not in zf.read(name), f"对照组问题出现在 {name}"
    assert zf.read(f"{d}reports/{started.report_id}.pptx") == get_storage().read(pptx_key)  # 发布时存档的那一份
    assert _rows(zf, f"{d}reports.csv")[0]["PPT 文件"] == f"reports/{started.report_id}.pptx"
    readme = zf.read("README.txt").decode()
    assert "包含截图" in readme and f"回答 {len(customer)} 条" in readme

    listed = client.get(_url(ws), headers=headers).json()
    assert listed[0]["id"] == out["id"] and listed[0]["download_count"] == 1
    assert listed[0]["created_by"] == user.email
    with system_session() as s:
        q = select(AuditLog).where(AuditLog.action == "export", AuditLog.workspace_id == ws).order_by(AuditLog.id)
        kinds = [a.detail["kind"] for a in s.scalars(q)]
    assert kinds == ["workspace_data", "workspace_data_download"]


def test_without_screenshots_marks_them_and_skips_files(client, owner, monitored_brand):
    _, headers = owner
    ws, brand = monitored_brand()
    _with_screenshots(ws)
    _, zf = _export(client, headers, ws)
    assert not [n for n in zf.namelist() if "/screenshots/" in n]
    marks = {r["截图"] for r in _rows(zf, f"brand-{brand}/answers.csv")}
    assert "有（未随包导出）" in marks and "不含截图" in zf.read("README.txt").decode()


def test_running_export_blocks_a_second_one_until_its_job_dies(client, owner, make_workspace):
    user, headers = owner
    ws = make_workspace()
    queued = data_export.start(ws, False, Actor(user_id=user.id, email=user.email))  # 不派发：模拟还在排队
    resp = client.post(_url(ws), headers=headers, json={})
    assert resp.status_code == 409 and resp.json()["code"] == "EXPORT_RUNNING"
    with system_session() as s, s.begin():  # 清扫任务把它标成失败（Worker 崩溃）
        s.execute(update(AsyncJob).where(AsyncJob.id == queued.job_id).values(status="failed", error="Worker 无响应"))
    listed = client.get(_url(ws), headers=headers).json()
    assert listed[0]["status"] == "failed" and listed[0]["error"] == "Worker 无响应"
    assert client.post(_url(ws), headers=headers, json={}).json()["status"] == "succeeded"  # 空客户也能导出


def test_scope_expiry_and_deleted_data(client, owner, make_workspace):
    _, headers = owner
    ws, other = make_workspace(), make_workspace()
    out, _ = _export(client, headers, ws)
    assert client.get(_url(other, f"/{out['id']}/download"), headers=headers).status_code == 404  # 客户对不上
    assert client.get(_url(ws, "/999999999/download"), headers=headers).status_code == 404
    assert client.get(_url(999999999), headers=headers).status_code == 404

    with system_session() as s, s.begin():
        s.execute(update(WorkspaceExport).where(WorkspaceExport.id == out["id"])
                  .values(expires_at=utcnow() - timedelta(minutes=1)))  # fmt: skip
        key = s.get(WorkspaceExport, out["id"]).oss_key
    assert list(get_storage().list_keys(f"exports/{ws}/")) == [key]
    assert data_export.purge_expired() >= 1
    assert list(get_storage().list_keys(f"exports/{ws}/")) == []
    row = client.get(_url(ws), headers=headers).json()[0]
    assert row["status"] == "expired" and row["download_count"] == 1  # 记录留着
    resp = client.get(_url(ws, f"/{out['id']}/download"), headers=headers)
    assert resp.status_code == 409 and resp.json()["code"] == "EXPORT_EXPIRED"

    with system_session() as s, s.begin():
        s.get(Workspace, ws).data_deleted_at = utcnow()
    resp = client.post(_url(ws), headers=headers, json={})
    assert resp.status_code == 409 and resp.json()["code"] == "DATA_DELETED"


def test_failed_build_is_recorded(client, owner, make_workspace, monkeypatch):
    _, headers = owner
    ws = make_workspace()

    def boom(*_args, **_kwargs):
        raise OSError("磁盘满了")

    monkeypatch.setattr(data_export, "_write_all", boom)
    with pytest.raises(OSError):  # 意外异常照样抛出（进 Worker 日志与 Sentry）
        client.post(_url(ws), headers=headers, json={})
    row = client.get(_url(ws), headers=headers).json()[0]
    assert row["status"] == "failed" and row["error"] == "打包出错：OSError"
    assert list(get_storage().list_keys(f"exports/{ws}/")) == []
