"""客户数据导出不越界（H-20，M6 退出标准之一）：用 M5 零泄露的金丝雀世界给 A 客户导出一份，
解包后扫每个文件的文件名与内容。

- B 客户的全部金丝雀、A 客户不该给客户的内部金丝雀（检索词、推荐追问、推理过程、原始响应、校正记录、
  对照组问题、成本与配额、套餐与备注、联系人、供应商与任务号、草稿与排期中的文章、草稿报告与模型初稿、
  模型与 prompt 版本、告警）一条都不能出现
- 我们自己写的文字（文件名、说明、清单、CSV 表头、PPTX 里的文字）不出现系统名、数据供应商与模型名。
  回答原文与信源链接是 AI 平台给的第三方内容（Mock 数据的链接里就带 utm_campaign=geo），不在此列
- A 的知识库资料（客户自己提供的）、已发布的文章与报告必须在——正向核对，防止什么都没导出也算通过
"""

import io
import re
import zipfile

from app.db.models import AppUser
from app.db.session import system_session
from tests.integration.test_llm_gateway import prompts_synced  # noqa: F401  fixture
from tests.security.test_client_zero_leak import CANARIES, _parts, world  # noqa: F401  fixture

ALLOWED = {"KB"}  # 知识库是客户自己提供的资料，导出包里应该有
TRACES = re.compile(r"GEO|模力|molizhishu|mlgeo|Claude|Anthropic|运营后台|python-pptx", re.I)


def _texts(blob: bytes) -> dict[str, str]:
    """导出包里每个文件的文字；PPTX 再解包一层（图表内嵌的数据表也展开）。"""
    out = {}
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for name in zf.namelist():
            data = zf.read(name)
            if name.endswith(".pptx"):
                out |= {f"{name}:{k}": v for k, v in _parts(data).items()}
            else:
                out[name] = data.decode("utf-8", "ignore")
    return out


def _own_text(name: str, text: str) -> str:
    """文件里由我们写的部分：CSV 只看表头，PPTX 只看文字（XML 标签名里有 prstGeom 之类），其余整份。"""
    if name.endswith(".csv"):
        return text.split("\n", 1)[0]
    if ".pptx:" in name:
        return "\n".join(re.findall(r"<a:t>([^<]*)</a:t>", text))
    if name.endswith((".png", ".md")):  # 截图是字节；报告正文已由金丝雀与报告自身的工具痕迹校验覆盖
        return ""
    return text


def test_export_has_no_canaries_or_tool_traces(client, make_user, login, world):  # noqa: F811
    owner = make_user([("owner", None)], mfa=True)
    headers = login(owner)
    ws, brand = world["ws_a"], world["brand_a"]
    url = f"/api/system/workspaces/{ws}/data-exports"
    out = client.post(url, headers=headers, json={"include_screenshots": True}).json()
    assert out["status"] == "succeeded", out
    blob = client.get(f"{url}/{out['id']}/download", headers=headers).content
    texts = _texts(blob)

    d = f"brand-{brand}/"
    assert out["summary"]["answers"] > 0 and f"{d}answers.csv" in texts, "A 客户没有回答数据，测试空转"
    assert CANARIES["KB"] in texts[f"{d}knowledge.csv"]  # 客户自己提供的资料：要在
    assert "已发布的文章" in texts[f"{d}articles.csv"]
    assert f"{d}reports/{world['report_a']}.pptx:ppt/presentation.xml" in texts, "已发布报告的 PPTX 不在包里"
    assert "## 下期计划" in texts[f"{d}reports/{world['report_a']}.md"]

    found = {(k, name) for name, text in texts.items() for k, v in CANARIES.items()
             if k not in ALLOWED and (v in text or v in name)}  # fmt: skip
    assert not found, f"导出包里出现了不该给客户的内容：{sorted(found)}"
    ours = {name: _own_text(name, text) for name, text in texts.items()}
    traces = {name: m.group(0) for name, text in ours.items() if (m := TRACES.search(f"{name}\n{text}"))}
    assert not traces, f"导出包里出现了系统名、数据供应商或模型名：{traces}"
    with system_session() as s:  # 内部人员（发起导出的 owner）的邮箱也不进包
        email = s.get(AppUser, owner.id).email
    assert not any(email in text for text in texts.values())
