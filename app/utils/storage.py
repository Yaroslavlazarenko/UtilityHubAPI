"""Thread-safe atomic JSON file persistence."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class JsonFileStore:
    """Atomic JSON dictionary store with per-instance locking and optional 0600 file permissions."""

    def __init__(self, path: Path, *, private: bool = False):
        self.path = Path(path)
        self.private = private
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        """Read and return the JSON object from disk, or an empty dict if missing/corrupt."""
        with self._lock:
            if not self.path.exists() or self.path.is_dir():
                return {}
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Failed to read JSON store %s: %s", self.path, exc)
                return {}

    def save(self, data: dict[str, Any]) -> None:
        """Atomically write the JSON object using a unique sibling temp file and fsync."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                if self.private:
                    os.chmod(tmp_name, 0o600)
                os.replace(tmp_name, self.path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
