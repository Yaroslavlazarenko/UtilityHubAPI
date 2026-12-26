"""Google Cloud Storage client, signed URL generation, and sliding-window cleanup."""

from __future__ import annotations

import datetime
import logging
import posixpath
import threading
from urllib.parse import unquote, urlparse

from fastapi import HTTPException
from google.cloud import storage

from app.config import settings

logger = logging.getLogger(__name__)


def sanitize_blob_name(raw_name: str) -> str:
    """Validate and normalize a GCS object key/URL to prevent traversal or empty names."""
    candidate = (raw_name or "").strip()
    if "://" in candidate:
        candidate = urlparse(candidate).path
    candidate = unquote(candidate).strip().lstrip("/")
    if not candidate:
        raise HTTPException(status_code=400, detail="Invalid filename.")
    # Reject path traversal segments and backslashes
    if "\\" in candidate or any(part == ".." for part in candidate.split("/")):
        raise HTTPException(status_code=400, detail="Invalid filename.")
    name = posixpath.basename(candidate)
    if not name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid filename.")
    return name


class GCSService:
    """Manages a configured Google Cloud Storage bucket with size-bounded eviction."""

    def __init__(self, bucket_name: str | None = None):
        self.bucket_name = settings.gcs_bucket_name if bucket_name is None else bucket_name
        self._client: storage.Client | None = None
        self._known_files: set[str] = set()
        self._lock = threading.Lock()
        self._initialized = False

    def _get_client(self) -> storage.Client | None:
        if not self.bucket_name:
            return None
        with self._lock:
            if not self._initialized:
                self._initialized = True
                try:
                    self._client = storage.Client()
                except Exception as exc:
                    logger.error("Error initializing GCS client: %s", exc)
                    self._client = None
        return self._client

    def require_bucket(self):
        """Return the configured bucket handle or raise HTTP 500."""
        client = self._get_client()
        if not client or not self.bucket_name:
            raise HTTPException(status_code=500, detail="GCS is not configured on the server")
        return client.bucket(self.bucket_name)

    def clear_bucket(self) -> None:
        """Delete all objects in the bucket on startup when GCS_CLEAR_ON_STARTUP is enabled."""
        if not settings.gcs_clear_on_startup:
            return
        client = self._get_client()
        if not client or not self.bucket_name:
            return

        try:
            bucket = client.bucket(self.bucket_name)
            blobs = list(bucket.list_blobs())
            if not blobs:
                logger.info("GCS startup cleanup: bucket '%s' is already empty", self.bucket_name)
                return

            count = len(blobs)
            bucket.delete_blobs(blobs)
            with self._lock:
                self._known_files.clear()
            logger.info("GCS startup cleanup: deleted %d orphaned file(s) from '%s'", count, self.bucket_name)
        except Exception as exc:
            logger.error("GCS startup cleanup failed: %s", exc)

    def manage_sliding_window(self, bucket, new_file_size: int) -> None:
        """Evict the oldest blobs when adding new_file_size would exceed the bucket quota."""
        max_bytes = settings.gcs_max_bucket_bytes
        blobs = list(bucket.list_blobs())
        total_size = sum(blob.size for blob in blobs if blob.size is not None)

        if total_size + new_file_size <= max_bytes:
            return

        blobs.sort(key=lambda b: b.time_created or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc))
        for blob in blobs:
            try:
                blob.delete()
                with self._lock:
                    self._known_files.discard(blob.name)
                total_size -= blob.size or 0
                if total_size + new_file_size <= max_bytes:
                    break
            except Exception as exc:
                logger.error("Error deleting file %s: %s", blob.name, exc)

    def generate_upload_url(self, filename: str, file_size: int, content_type: str) -> dict[str, str]:
        """Generate a v4 signed PUT URL after enforcing size limits."""
        safe_name = sanitize_blob_name(filename)
        is_pdf = content_type == "application/pdf" or safe_name.lower().endswith(".pdf")

        if is_pdf and file_size > settings.gcs_max_pdf_bytes:
            raise HTTPException(status_code=400, detail="PDF file size exceeds the configured limit")
        if not is_pdf and file_size > settings.gcs_max_general_bytes:
            raise HTTPException(status_code=400, detail="File size exceeds the configured limit")

        bucket = self.require_bucket()
        self.manage_sliding_window(bucket, file_size)

        blob = bucket.blob(safe_name)
        upload_url = blob.generate_signed_url(
            version="v4",
            expiration=datetime.timedelta(hours=1),
            method="PUT",
            content_type=content_type,
        )
        with self._lock:
            self._known_files.add(safe_name)

        return {
            "upload_url": upload_url,
            "external_url": f"https://storage.googleapis.com/{self.bucket_name}/{safe_name}",
            "filename": safe_name,
        }

    def find_missing_files(self, file_urls: list[str]) -> list[str]:
        """Return references from file_urls that do not exist in the bucket."""
        bucket = self.require_bucket()
        missing: list[str] = []
        for file_ref in file_urls:
            filename = sanitize_blob_name(file_ref)
            if not bucket.blob(filename).exists():
                missing.append(file_ref)
        return missing

    def register_file(self, file_url: str) -> dict[str, str]:
        """Return the public URL and MIME type for an existing object in the bucket."""
        filename = sanitize_blob_name(file_url)
        bucket = self.require_bucket()
        blob = bucket.blob(filename)
        if not blob.exists():
            raise HTTPException(status_code=404, detail="File not found in the bucket")

        blob.reload()
        return {
            "gemini_uri": f"https://storage.googleapis.com/{self.bucket_name}/{filename}",
            "mime_type": blob.content_type or "application/octet-stream",
            "name": filename,
        }


gcs_service = GCSService()
