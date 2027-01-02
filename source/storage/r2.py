from dataclasses import dataclass
import os
from typing import Any

from dotenv import load_dotenv


@dataclass(frozen=True)
class R2Config:
    bucket_name: str
    endpoint_url: str
    access_key_id: str
    secret_access_key: str

    @classmethod
    def from_env(cls, *, dotenv_path: str | None = None) -> "R2Config":
        load_dotenv(dotenv_path=dotenv_path)
        bucket = os.environ.get("R2_BUCKET_NAME", "").strip()
        access_key = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
        secret_key = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
        endpoint = os.environ.get("R2_ENDPOINT_URL", "").strip()
        if not endpoint:
            account_id = os.environ.get("R2_ACCOUNT_ID", "").strip()
            if account_id:
                endpoint = f"https://{account_id}.r2.cloudflarestorage.com"

        missing = [
            name
            for name, val in (
                ("R2_BUCKET_NAME", bucket),
                ("R2_ENDPOINT_URL hoặc R2_ACCOUNT_ID", endpoint),
                ("R2_ACCESS_KEY_ID", access_key),
                ("R2_SECRET_ACCESS_KEY", secret_key),
            )
            if not val
        ]
        if missing:
            raise ValueError(f"Thiếu cấu hình Cloudflare R2: {', '.join(missing)}.")
        return cls(
            bucket_name=bucket,
            endpoint_url=endpoint,
            access_key_id=access_key,
            secret_access_key=secret_key,
        )


class R2Storage:
    """Client tối giản lưu trữ đối tượng trên Cloudflare R2 (API tương thích S3)."""

    def __init__(self, bucket_name: str, s3_client: Any):
        if not bucket_name or not bucket_name.strip():
            raise ValueError("Cần tên bucket Cloudflare R2.")
        self.bucket_name = bucket_name.strip()
        self._client = s3_client

    @classmethod
    def from_config(cls, config: R2Config) -> "R2Storage":
        try:
            import boto3
            from botocore.config import Config as BotoConfig
        except ImportError as exc:
            raise RuntimeError("Chưa cài đặt `boto3` để kết nối Cloudflare R2.") from exc

        client = boto3.client(
            "s3",
            endpoint_url=config.endpoint_url,
            aws_access_key_id=config.access_key_id,
            aws_secret_access_key=config.secret_access_key,
            region_name="auto",
            config=BotoConfig(signature_version="s3v4"),
        )
        return cls(config.bucket_name, client)

    @classmethod
    def from_env(cls) -> "R2Storage":
        return cls.from_config(R2Config.from_env())

    def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> None:
        self._client.put_object(
            Bucket=self.bucket_name,
            Key=key,
            Body=data,
            ContentType=content_type,
        )

    def get_bytes(self, key: str, *, max_bytes: int | None = None) -> bytes:
        try:
            response = self._client.get_object(Bucket=self.bucket_name, Key=key)
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404", "NotFound"):
                raise FileNotFoundError(f"Không tìm thấy đối tượng trên R2: {key}") from exc
            raise

        body = response["Body"]
        try:
            if max_bytes is not None:
                data = body.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError(f"Tệp trên R2 vượt quá giới hạn đọc ({max_bytes} bytes).")
                return data
            return body.read()
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket_name, Key=key)

    def presigned_get_url(self, key: str, *, expires_in: int = 300) -> str:
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket_name, "Key": key},
            ExpiresIn=expires_in,
        )
