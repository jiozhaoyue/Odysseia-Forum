"""Cloudflare R2 (S3-compatible) MediaCacheAdapter and WebP thumbnail compressor."""

from __future__ import annotations

import hashlib
import io
import os
from typing import Any


def compress_to_webp(raw_bytes: bytes, *, max_width: int = 640, quality: int = 78) -> bytes:
    """Resize and transcode an image into compact WebP for R2 free-tier storage."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "WebP compression requires optional dependency: pip install 'odysseia-indexer[media]'"
        ) from exc

    with Image.open(io.BytesIO(raw_bytes)) as img:
        converted = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
        if converted.width > max_width:
            ratio = max_width / float(converted.width)
            new_size = (max_width, max(1, int(converted.height * ratio)))
            converted = converted.resize(new_size, Image.Resampling.LANCZOS)
        out = io.BytesIO()
        converted.save(out, format="WEBP", quality=quality, method=6)
        return out.getvalue()


class CloudflareR2MediaCacheAdapter:
    name = "cloudflare_r2"

    def __init__(
        self,
        *,
        bucket: str | None = None,
        endpoint_url: str | None = None,
        s3_client: Any = None,
        prefix: str = "covers",
    ) -> None:
        self.bucket = (bucket or os.environ.get("ODY_R2_BUCKET", "")).strip()
        self.prefix = prefix.strip("/")
        if s3_client is not None:
            self._client = s3_client
            return
        try:
            import boto3
        except ImportError as exc:
            raise RuntimeError(
                "cloudflare_r2 requires optional dependency: pip install 'odysseia-indexer[s3]'"
            ) from exc
        endpoint = (endpoint_url or os.environ.get("ODY_R2_ENDPOINT_URL", "")).strip()
        if not (self.bucket and endpoint):
            raise RuntimeError("R2 adapter requires ODY_R2_BUCKET and ODY_R2_ENDPOINT_URL")
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=os.environ.get("ODY_R2_ACCESS_KEY_ID"),
            aws_secret_access_key=os.environ.get("ODY_R2_SECRET_ACCESS_KEY"),
            region_name="auto",
        )

    def _object_key(self, key: str) -> str:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return f"{self.prefix}/{digest[:2]}/{digest[2:4]}/{digest}.webp"

    def put_bytes(self, key: str, data: bytes, content_type: str = "image/webp") -> str:
        obj_key = self._object_key(key)
        self._client.put_object(
            Bucket=self.bucket,
            Key=obj_key,
            Body=data,
            ContentType=content_type,
        )
        return obj_key

    def get_bytes(self, key: str) -> bytes | None:
        obj_key = self._object_key(key)
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=obj_key)
            return resp["Body"].read()
        except Exception:  # noqa: BLE001 - missing object maps to None across S3 backends
            return None

    def exists(self, key: str) -> bool:
        obj_key = self._object_key(key)
        try:
            self._client.head_object(Bucket=self.bucket, Key=obj_key)
            return True
        except Exception:  # noqa: BLE001 - missing object maps to False
            return False
