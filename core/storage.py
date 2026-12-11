"""File storage: local persistent disk or S3-compatible object storage.

Every key starts with "u<user_id>/" so one user's files never share a path with another's;
the app also checks ownership in the database before serving any file.
"""
from __future__ import annotations

from pathlib import Path

from . import config


def user_key(user_id: int, *parts: str) -> str:
    safe = [str(p).replace("..", "_").lstrip("/") for p in parts]
    return "/".join([f"u{user_id}", *safe])


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("invalid storage key")
        return p

    def put(self, key: str, data: bytes) -> str:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return key

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def delete_prefix(self, prefix: str) -> None:
        import shutil

        p = self._path(prefix)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()


class S3Storage:
    def __init__(self):
        import boto3

        self.bucket = config.S3_BUCKET
        from botocore.config import Config

        self.client = boto3.client(
            "s3", endpoint_url=config.S3_ENDPOINT_URL, region_name=config.S3_REGION,
            aws_access_key_id=config.AWS_ACCESS_KEY_ID, aws_secret_access_key=config.AWS_SECRET_ACCESS_KEY,
            config=Config(s3={"addressing_style": config.S3_ADDRESSING_STYLE}),
        )

    def put(self, key: str, data: bytes) -> str:
        extra = {"ServerSideEncryption": "AES256"} if config.S3_SSE else {}
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, **extra)
        return key

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:
            return False

    def delete_prefix(self, prefix: str) -> None:
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})


def _make():
    if config.STORAGE_BACKEND == "s3":
        return S3Storage()
    return LocalStorage(config.DATA_DIR / "files")


storage = _make()
