"""对象存储（B-17，《技术方案》§5 截图访问控制）。

- 生产：阿里云 OSS，走 S3 兼容接口（boto3，SigV4）。bucket 私有，数据库只存 key，
  对外一律签发 10 分钟有效的签名 URL
- 开发：本地目录（配置校验禁止生产使用）

⚠️ 开发环境连不到 OSS，S3 兼容接口的上传与签名 URL 只做了单元层面的验证；
   首次部署时按《部署与运维方案》§9 实测一次上传与签名链接。
"""

from functools import lru_cache
from pathlib import Path
from typing import Protocol

from app.config import get_settings

SIGNED_URL_TTL = 600


class ObjectStorage(Protocol):
    def put(self, key: str, data: bytes, content_type: str) -> None: ...

    def signed_url(self, key: str, expires: int = SIGNED_URL_TTL) -> str: ...

    def read(self, key: str) -> bytes: ...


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

    def signed_url(self, key: str, expires: int = SIGNED_URL_TTL) -> str:
        return self._path(key).as_uri()

    def read(self, key: str) -> bytes:
        return self._path(key).read_bytes()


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
            config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}, retries={"max_attempts": 3}),
        )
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


@lru_cache
def get_storage() -> ObjectStorage:
    settings = get_settings()
    if settings.storage_backend == "oss":
        return OssStorage.from_settings()
    return LocalStorage(settings.local_storage_dir)
