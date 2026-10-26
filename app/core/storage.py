"""对象存储（B-17，《技术方案》§5 截图访问控制）。

- 生产：阿里云 OSS，走 S3 兼容接口（boto3，SigV4）。bucket 私有，数据库只存 key，
  对外一律签发 10 分钟有效的签名 URL
- 开发：本地目录（配置校验禁止生产使用）

⚠️ 开发环境连不到 OSS，S3 兼容接口的上传与签名 URL 只做了单元层面的验证；
   首次部署时按《部署与运维方案》§9 实测一次上传与签名链接（M6 起还有列举与删除）。

M6 补了按前缀列举、删除（删除客户数据、零残留扫描）、按文件上传与流式读取（导出包可能上百 MB，
不整个读进内存）。key 的前缀约定见 `workspace_prefixes()`：凡是按客户存的文件，key 都以这些前缀开头。
"""

import shutil
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.config import get_settings

SIGNED_URL_TTL = 600
CHUNK = 1024 * 1024


def workspace_prefixes(workspace_id: int) -> tuple[str, ...]:
    """按客户存的文件的 key 前缀（截图、报告、文章配图、交付 logo、导出包、分区归档）。
    删除客户数据与零残留扫描都按它走；新增按客户存文件的地方，key 必须落在这些前缀下（M6）。"""
    ws = workspace_id
    return (f"screenshots/{ws}/", f"reports/{ws}/", f"articles/{ws}/", f"delivery/ws-{ws}/", f"exports/{ws}/",
            f"archive/ws-{ws}/")  # fmt: skip


class ObjectStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def put_file(self, key: str, path: Path, content_type: str) -> None: ...

    def signed_url(self, key: str, expires: int = SIGNED_URL_TTL) -> str: ...

    def read(self, key: str) -> bytes: ...

    def stream(self, key: str) -> Iterator[bytes]: ...

    def list_keys(self, prefix: str) -> Iterator[str]: ...

    def delete(self, keys: list[str]) -> int: ...


class LocalStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root.resolve() not in path.parents:
            raise ValueError(f"非法的对象 key：{key}")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)

    def signed_url(self, key: str, expires: int = SIGNED_URL_TTL) -> str:
        return self._path(key).as_uri()

    def read(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def stream(self, key: str) -> Iterator[bytes]:
        with self._path(key).open("rb") as f:
            while chunk := f.read(CHUNK):
                yield chunk

    def list_keys(self, prefix: str) -> Iterator[str]:
        root = self.root.resolve()
        base = (root / prefix).resolve()
        if root != base and root not in base.parents:
            raise ValueError(f"非法的前缀：{prefix}")
        # 前缀不一定以 / 结尾（与 OSS 的语义一致：按字符串前缀匹配），这时从它所在的目录往下找
        start = base if prefix.endswith("/") or base == root else base.parent
        if not start.is_dir():
            return
        for path in sorted(start.rglob("*")):
            if path.is_file():
                key = path.relative_to(root).as_posix()
                if key.startswith(prefix):
                    yield key

    def delete(self, keys: list[str]) -> int:
        n = 0
        root = self.root.resolve()
        for key in keys:
            path = self._path(key)
            if path.is_file():
                path.unlink()
                n += 1
                parent = path.parent  # 空了的上级目录一起清掉（目录名里有客户与文章的 id）
                while parent != root and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
        return n


class OssStorage:
    def __init__(self, client: object, bucket: str) -> None:
        self.client, self.bucket = client, bucket

    @classmethod
    def from_settings(cls) -> "OssStorage":
        import boto3
        from botocore.config import Config

        s = get_settings()
        client = boto3.client(
            "s3",
            endpoint_url=f"https://{s.oss_endpoint}",
            region_name=s.oss_region,
            aws_access_key_id=s.oss_access_key_id.get_secret_value() if s.oss_access_key_id else None,
            aws_secret_access_key=s.oss_access_key_secret.get_secret_value() if s.oss_access_key_secret else None,
            # boto3 1.36 起默认给每个请求加 CRC32 校验，不少 S3 兼容服务不认：只在接口要求时才加
            config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, retries={"max_attempts": 3},
                          request_checksum_calculation="when_required",
                          response_checksum_validation="when_required"),
        )  # fmt: skip
        return cls(client, s.oss_bucket or "")

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def signed_url(self, key: str, expires: int = SIGNED_URL_TTL) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires
        )

    def read(self, key: str) -> bytes:
        """导出 Word 时把文章配图嵌进文档用（M4）。"""
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        """大文件自动分片上传（s3transfer）。"""
        self.client.upload_file(str(path), self.bucket, key, ExtraArgs={"ContentType": content_type})

    def stream(self, key: str) -> Iterator[bytes]:
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        try:
            yield from body.iter_chunks(CHUNK)
        finally:
            body.close()

    def list_keys(self, prefix: str) -> Iterator[str]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            for item in page.get("Contents", ()):
                yield item["Key"]

    def delete(self, keys: list[str]) -> int:
        """批量删除，每批 1000 个；服务端不支持批量接口（或校验方式不认）时逐个删。"""
        from botocore.exceptions import ClientError

        n = 0
        for i in range(0, len(keys), 1000):
            batch = keys[i : i + 1000]
            try:
                resp = self.client.delete_objects(
                    Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True}
                )
            except ClientError:
                for key in batch:
                    self.client.delete_object(Bucket=self.bucket, Key=key)
                n += len(batch)
                continue
            if resp.get("Errors"):
                raise RuntimeError(f"对象存储删除失败：{resp['Errors'][:3]}")
            n += len(batch)
        return n


@lru_cache
def get_storage() -> ObjectStorage:
    settings = get_settings()
    if settings.storage_backend == "oss":
        return OssStorage.from_settings()
    return LocalStorage(settings.local_storage_dir)
