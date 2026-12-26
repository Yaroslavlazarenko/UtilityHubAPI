"""Google Cloud Storage endpoints: signed upload URLs, file checks, and Gemini registration."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.schemas.gcs import CheckFilesRequest, FileUploadInfo, RegisterFileRequest
from app.security import verify_api_key
from app.services.gcs import gcs_service

router = APIRouter(tags=["Google Cloud Storage"])


@router.post("/gcs/generate-upload-url")
def generate_upload_url(info: FileUploadInfo, api_key: str = Depends(verify_api_key)):
    """Generate a signed PUT URL for uploading a file to the bucket."""
    return gcs_service.generate_upload_url(info.filename, info.file_size, info.content_type)


@router.post("/gcs/check-files")
def check_files(req: CheckFilesRequest, api_key: str = Depends(verify_api_key)):
    """Check which files from the given list are missing in the bucket."""
    return {"missing_files": gcs_service.find_missing_files(req.file_urls)}


@router.post("/gcs/register-file")
def get_external_url(req: RegisterFileRequest, api_key: str = Depends(verify_api_key)):
    """Return the public URL and MIME type of a file in the bucket (for passing to Gemini)."""
    try:
        return gcs_service.register_file(req.file_url)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error processing file: {exc}") from exc
