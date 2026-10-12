"""作用域资源、功能点权限、异步任务、CLI。"""

from datetime import timedelta

import pytest

from app import cli
from app.core.timeutil import utcnow
from app.services import jobs


def test_brand_crud_within_workspace(client, make_workspace, make_user, login):
    ws = make_workspace()
    headers = login(make_user([("operator", ws)]))
    r = client.post(f"/api/admin/workspaces/{ws}/brands", headers=headers, json={"name": "乐朋塔"})
    assert r.status_code == 201
    brand_id = r.json()["id"]
    page = client.get(f"/api/admin/workspaces/{ws}/brands", headers=headers).json()
    assert page["total"] == 1 and page["items"][0]["id"] == brand_id
    assert client.get(f"/api/admin/workspaces/{ws}/brands/{brand_id}", headers=headers).status_code == 200


def test_reviewer_can_view_but_not_edit(client, make_workspace, make_user, login):
    ws = make_workspace()
    headers = login(make_user([("reviewer", ws)]))
    assert client.get(f"/api/admin/workspaces/{ws}/brands", headers=headers).status_code == 200
    assert client.post(f"/api/admin/workspaces/{ws}/brands", headers=headers, json={"name": "x"}).status_code == 403


def test_nonexistent_workspace_is_404_even_for_owner(client, make_user, login):
    headers = login(make_user([("owner", None)], mfa=True))
    assert client.get("/api/admin/workspaces/999999/brands", headers=headers).status_code == 404


def test_job_lifecycle_and_sweep(make_workspace):
    ws = make_workspace()
    job = jobs.create("export", workspace_id=ws, created_by=None)
    assert job.status == "queued" and job.public_id
    jobs.mark_running(job.id)
    assert jobs.sweep_stale() == 0  # 刚开始跑，心跳新鲜
    assert jobs.sweep_stale(now=utcnow() + timedelta(minutes=6)) >= 1  # 5 分钟没心跳 → 标失败


def test_task_endpoint_visibility(client, make_workspace, make_user, login):
    ws_a, ws_b = make_workspace(), make_workspace()
    job_b = jobs.create("export", workspace_id=ws_b, created_by=None)
    system_job = jobs.create("price_measure", workspace_id=None, created_by=None)
    op_a = login(make_user([("operator", ws_a)]))
    owner = login(make_user([("owner", None)], mfa=True))
    assert client.get(f"/api/admin/tasks/{job_b.public_id}", headers=op_a).status_code == 404
    assert client.get(f"/api/admin/tasks/{system_job.public_id}", headers=op_a).status_code == 404
    assert client.get(f"/api/admin/tasks/{job_b.public_id}", headers=owner).status_code == 200


def test_cli_create_owner_refused_once_an_owner_exists(make_user, capsys):
    make_user([("owner", None)], mfa=True)
    assert cli.main(["create-owner", "--email", "second-owner@example.com"]) == 1
    assert "已存在 owner" in capsys.readouterr().err


def test_cli_create_partitions():
    assert cli.main(["create-partitions", "--months", "4"]) == 0


@pytest.mark.parametrize("argv", [["sweep-jobs"]])
def test_cli_misc_commands(argv):
    assert cli.main(argv) == 0
