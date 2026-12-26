"""Pydantic schemas for Text-to-Speech endpoints."""

from typing import Optional

from pydantic import BaseModel, Field


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=50000, description="Text to synthesize")
    voice: Optional[str] = Field(
        None,
        description="Voice name or 'auto' for automatic language detection (default: 'auto')",
    )
    rate: Optional[str] = Field("+0%", description="Speech rate adjustment (e.g. '+20%', '-10%')")
    volume: Optional[str] = Field("+0%", description="Volume adjustment (e.g. '+10%', '-20%')")
    pitch: Optional[str] = Field("+0Hz", description="Pitch adjustment (e.g. '+5Hz', '-5Hz')")
    download: Optional[bool] = Field(False, description="Whether to trigger file download in browser")
