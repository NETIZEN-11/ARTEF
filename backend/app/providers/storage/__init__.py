from abc import ABC, abstractmethod
from typing import BinaryIO, Optional

import asyncio
import os
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import get_settings

settings = get_settings()


def _validate_key(key: str) -> str:
    normalized = key.replace("\\", "/")
    if not normalized or normalized.startswith("/") or any(part in {"", ".", ".."} for part in normalized.split("/")):
        raise ValueError("Storage key must be a non-empty relative path without traversal segments")
    return normalized


class StorageProvider(ABC):
    @abstractmethod
    async def upload(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        pass

    @abstractmethod
    async def download(self, key: str) -> bytes:
        pass

    @abstractmethod
    async def delete(self, key: str) -> bool:
        pass

    @abstractmethod
    async def exists(self, key: str) -> bool:
        pass

    @abstractmethod
    async def generate_presigned_url(self, key: str, expiration: int = 3600) -> str:
        pass


class S3StorageProvider(StorageProvider):
    def __init__(self):
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.S3_ENDPOINT_URL,
            aws_access_key_id=settings.S3_ACCESS_KEY,
            aws_secret_access_key=settings.S3_SECRET_KEY,
            region_name=settings.S3_REGION,
            config=Config(signature_version="s3v4"),
        )
        self.bucket = settings.S3_BUCKET
        self._bucket_ready = False

    def _ensure_bucket(self):
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code not in {"404", "NoSuchBucket", "NotFound"}:
                raise
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except ClientError as create_error:
                create_code = create_error.response.get("Error", {}).get("Code")
                if create_code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise

    async def upload(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        key = _validate_key(key)
        if not self._bucket_ready:
            await asyncio.to_thread(self._ensure_bucket)
            self._bucket_ready = True
        await asyncio.to_thread(
            self.client.put_object,
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )
        return f"{settings.S3_ENDPOINT_URL}/{self.bucket}/{quote(key)}"

    async def download(self, key: str) -> bytes:
        key = _validate_key(key)
        response = await asyncio.to_thread(self.client.get_object, Bucket=self.bucket, Key=key)
        return await asyncio.to_thread(response["Body"].read)

    async def delete(self, key: str) -> bool:
        key = _validate_key(key)
        await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=key)
        return True

    async def exists(self, key: str) -> bool:
        key = _validate_key(key)
        try:
            await asyncio.to_thread(self.client.head_object, Bucket=self.bucket, Key=key)
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise

    async def generate_presigned_url(self, key: str, expiration: int = 3600) -> str:
        key = _validate_key(key)
        return await asyncio.to_thread(
            self.client.generate_presigned_url,
            "get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=expiration,
        )


class LocalStorageProvider(StorageProvider):
    def __init__(self, base_path: str | None = None):
        from app.core.config import get_settings

        settings = get_settings()
        storage_path = base_path or settings.LOCAL_STORAGE_PATH
        if not storage_path:
            raise ValueError("Local storage path must be configured")
        self.base_path = Path(storage_path).expanduser().resolve()
        self.base_path.mkdir(parents=True, exist_ok=True)

    def _path_for_key(self, key: str) -> Path:
        key = _validate_key(key)
        path = (self.base_path / Path(*key.split("/"))).resolve()
        if os.path.commonpath((str(self.base_path), str(path))) != str(self.base_path):
            raise ValueError("Storage key escapes the configured storage directory")
        return path

    async def upload(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        path = self._path_for_key(key)
        await asyncio.to_thread(self._write_file, path, data)
        return path.as_uri()

    async def download(self, key: str) -> bytes:
        path = self._path_for_key(key)
        return await asyncio.to_thread(path.read_bytes)

    async def delete(self, key: str) -> bool:
        path = self._path_for_key(key)
        try:
            await asyncio.to_thread(path.unlink)
            return True
        except FileNotFoundError:
            return False

    async def exists(self, key: str) -> bool:
        path = self._path_for_key(key)
        return await asyncio.to_thread(path.is_file)

    async def generate_presigned_url(self, key: str, expiration: int = 3600) -> str:
        return self._path_for_key(key).as_uri()

    @staticmethod
    def _write_file(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class StorageProviderFactory:
    @staticmethod
    def create_provider(provider_type: str = "s3") -> StorageProvider:
        if provider_type == "s3":
            return S3StorageProvider()
        if provider_type == "local":
            return LocalStorageProvider()
        raise ValueError(f"Unsupported storage provider: {provider_type}")
