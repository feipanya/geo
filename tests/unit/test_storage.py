"""对象存储（M6 补的列举、删除、按文件上传与流式读取）。OSS 用 botocore 的 Stubber 验证请求形状——
开发环境连不到 OSS，S3 兼容接口只做到这一层，首次部署按《部署与运维方案》§9 实测。"""

import io

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from app.core.storage import LocalStorage, OssStorage, workspace_prefixes


def test_local_list_delete_stream(tmp_path):
    st = LocalStorage(str(tmp_path))
    st.put("screenshots/1/202610/1.png", b"a", "image/png")
    st.put("screenshots/1/202610/2.png", b"b", "image/png")
    st.put("screenshots/10/202610/3.png", b"c", "image/png")  # 前缀 screenshots/1/ 不能把客户 10 也算进来
    src = tmp_path / "big.bin"
    src.write_bytes(b"x" * (3 * 1024 * 1024 + 5))
    st.put_file("exports/1/9.zip", src, "application/zip")

    assert list(st.list_keys("screenshots/1/")) == ["screenshots/1/202610/1.png", "screenshots/1/202610/2.png"]
    assert list(st.list_keys("screenshots/1")) == [  # 不带斜杠时按字符串前缀，与 OSS 一致
        "screenshots/1/202610/1.png", "screenshots/1/202610/2.png", "screenshots/10/202610/3.png"]  # fmt: skip
    assert list(st.list_keys("nothing/here/")) == []
    chunks = list(st.stream("exports/1/9.zip"))
    assert len(chunks) == 4 and b"".join(chunks) == src.read_bytes()

    assert st.delete(["screenshots/1/202610/1.png", "screenshots/1/202610/missing.png"]) == 1
    assert list(st.list_keys("screenshots/1/")) == ["screenshots/1/202610/2.png"]
    assert st.delete(["screenshots/1/202610/2.png"]) == 1
    assert not (tmp_path / "screenshots" / "1").exists()  # 空目录一起清掉
    assert (tmp_path / "screenshots" / "10" / "202610" / "3.png").exists()
    with pytest.raises(ValueError):
        list(st.list_keys("../"))


def test_workspace_prefixes_are_disjoint_between_customers():
    a, b = workspace_prefixes(1), workspace_prefixes(10)
    assert all(p.endswith("/") for p in a)
    assert not any(pa.startswith(pb) or pb.startswith(pa) for pa in a for pb in b)


def _oss():
    client = boto3.client("s3", region_name="cn-hangzhou", aws_access_key_id="k", aws_secret_access_key="s",
                          endpoint_url="https://oss-cn-hangzhou.aliyuncs.com")  # fmt: skip
    return OssStorage(client, "bucket"), Stubber(client)


def test_oss_list_pages_and_stream():
    st, stub = _oss()
    stub.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": "reports/1/a.pptx"}], "IsTruncated": True, "NextContinuationToken": "t"},
        {"Bucket": "bucket", "Prefix": "reports/1/"},
    )
    stub.add_response("list_objects_v2", {"Contents": [{"Key": "reports/1/b.pptx"}], "IsTruncated": False},
                      {"Bucket": "bucket", "Prefix": "reports/1/", "ContinuationToken": "t"})  # fmt: skip
    body = StreamingBody(io.BytesIO(b"hello"), 5)
    stub.add_response("get_object", {"Body": body}, {"Bucket": "bucket", "Key": "reports/1/a.pptx"})
    with stub:
        assert list(st.list_keys("reports/1/")) == ["reports/1/a.pptx", "reports/1/b.pptx"]
        assert b"".join(st.stream("reports/1/a.pptx")) == b"hello"
        stub.assert_no_pending_responses()


def test_oss_delete_batches_and_falls_back_to_single_deletes():
    st, stub = _oss()
    keys = [f"screenshots/1/{i}.png" for i in range(1001)]
    stub.add_response("delete_objects", {}, {"Bucket": "bucket", "Delete": ANY})  # 第一批 1000 个
    stub.add_client_error("delete_objects", "NotImplemented", http_status_code=501)  # 第二批：服务端不支持批量
    stub.add_response("delete_object", {}, {"Bucket": "bucket", "Key": "screenshots/1/1000.png"})
    with stub:
        assert st.delete(keys) == 1001
        stub.assert_no_pending_responses()


def test_oss_delete_reports_partial_errors():
    st, stub = _oss()
    stub.add_response("delete_objects", {"Errors": [{"Key": "a", "Code": "AccessDenied"}]},
                      {"Bucket": "bucket", "Delete": ANY})  # fmt: skip
    with stub, pytest.raises(RuntimeError, match="删除失败"):
        st.delete(["a"])


def test_oss_client_only_adds_checksums_when_required(monkeypatch):
    """boto3 1.36 起默认给每个请求加 CRC32 校验，不少 S3 兼容服务不认。"""
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("OSS_ENDPOINT", "oss-cn-hangzhou.aliyuncs.com")
    monkeypatch.setenv("OSS_REGION", "cn-hangzhou")
    st = OssStorage.from_settings()
    get_settings.cache_clear()
    config = st.client.meta.config
    assert config.request_checksum_calculation == "when_required"
    assert config.response_checksum_validation == "when_required"
