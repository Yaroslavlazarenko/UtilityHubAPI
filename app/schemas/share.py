"""Pydantic schemas for configuration sharing endpoints."""

from typing import Any, Optional

from pydantic import BaseModel, Field


class CreateShareRequest(BaseModel):
    name: Optional[str] = "Preset"
    config: dict[str, Any]
    live: bool = False


class KeyInviteRequest(BaseModel):
    api_key: str = Field(..., min_length=1)
    label: Optional[str] = None
    rotate: bool = False
