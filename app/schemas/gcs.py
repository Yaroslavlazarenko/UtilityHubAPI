"""Pydantic schemas for Google Cloud Storage endpoints."""

from pydantic import BaseModel, Field


class FileUploadInfo(BaseModel):
    filename: str = Field(..., min_length=1, max_length=512)
    file_size: int = Field(..., ge=0)
    content_type: str = "application/octet-stream"


class CheckFilesRequest(BaseModel):
    file_urls: list[str]


class RegisterFileRequest(BaseModel):
    file_url: str
