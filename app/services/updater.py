"""Background and on-demand yt-dlp updater service."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time

logger = logging.getLogger(__name__)

UPDATE_INTERVAL_SECONDS = 86400


def restart_server() -> None:
    """Terminate the current process so the container supervisor restarts it."""
    time.sleep(2)
    os.kill(os.getpid(), signal.SIGTERM)


async def run_yt_dlp_update() -> tuple[bool, list[str]]:
    """Run pip install -U yt-dlp without blocking the event loop."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "pip",
        "install",
        "-U",
        "yt-dlp",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_bytes, stderr_bytes = await proc.communicate()
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")

    if proc.returncode != 0:
        raise RuntimeError(stderr.strip() or f"pip exited with status {proc.returncode}")

    logs = stdout.splitlines()
    updated = "Successfully installed" in stdout
    return updated, logs


async def auto_updater() -> None:
    """Periodically update yt-dlp every 24 hours and restart if a new version is installed."""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(UPDATE_INTERVAL_SECONDS)
        try:
            logger.info("Running scheduled yt-dlp auto-update...")
            updated, _ = await run_yt_dlp_update()
            if updated:
                logger.info("New yt-dlp version installed. Restarting server...")
                await loop.run_in_executor(None, restart_server)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Auto-update error: %s", exc)
