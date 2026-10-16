"""集成测试共用的夹具：文章与审核（M4）的一套工作区、角色、品牌口径与知识库。"""

import pytest


@pytest.fixture
def ctx(client, make_workspace, make_user, login):
    """运营 / 审核员 / 客户三个角色 + 一个品牌（带口径与一份知识库文档）。"""
    ws = make_workspace()
    op = login(make_user([("operator", ws)]))
    rv = login(make_user([("reviewer", ws)]))
    cl = login(make_user([("client", ws)]))
    brand = client.post(f"/api/admin/workspaces/{ws}/brands", headers=op, json={"name": "乐朋塔"}).json()["id"]
    base = f"/api/admin/workspaces/{ws}/brands/{brand}"
    client.put(f"{base}/guideline", headers=op, json={"tone": "专业克制", "must_include": ["每份含蛋白质 25 克"],
                                                       "forbidden_words": ["最好"]})  # fmt: skip
    content = "# 乐朋塔\n\n乐朋塔乳清蛋白粉每份含蛋白质 25 克，适合健身入门。"
    doc = {"source_type": "manual", "title": "产品手册", "content": content}
    client.post(f"{base}/kb-documents", headers=op, json=doc)
    return {"ws": ws, "brand": brand, "base": base, "op": op, "rv": rv, "cl": cl}
