"""Audio transcription endpoints using ElevenLabs real-time STT."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import tempfile
from pathlib import Path

from elevenlabs import CommitStrategy, RealtimeEvents
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from websockets.exceptions import ConnectionClosed

from app.config import settings
from app.security import extract_websocket_api_key, is_valid_api_key, verify_api_key
from app.services.audio import (
    DEFAULT_SAMPLE_RATE,
    DEFAULT_STT_MODEL,
    build_realtime_options,
    format_stt_error,
    get_elevenlabs_client,
    is_fatal_stt_error,
    load_and_convert_audio,
)

router = APIRouter(tags=["Audio Transcription"])
logger = logging.getLogger(__name__)

ALLOWED_AUDIO_SUFFIXES = frozenset({".webm", ".wav", ".mp3", ".m4a", ".ogg", ".flac", ".pcm", ".mp4"})


def _sanitize_audio_suffix(filename: str | None) -> str:
    """Restrict temp-file suffix to a small allowlist of known audio extensions."""
    raw_suffix = Path(filename or "").suffix.lower()
    return raw_suffix if raw_suffix in ALLOWED_AUDIO_SUFFIXES else ".webm"


def _safe_unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


@router.post("/transcribe")
async def transcribe_audio_file(
    file: UploadFile = File(...),
    api_key: str = Depends(verify_api_key),
    model: str = DEFAULT_STT_MODEL,
):
    """Upload a complete audio file and receive a streaming transcription via SSE."""
    client = get_elevenlabs_client()
    if client is None:
        raise HTTPException(status_code=500, detail="ELEVENLABS_API_KEY is not configured on the server.")

    max_bytes = settings.max_audio_upload_bytes
    file_bytes = await file.read(max_bytes + 1)
    if len(file_bytes) > max_bytes:
        raise HTTPException(status_code=413, detail="Uploaded audio file exceeds the configured size limit.")

    suffix = _sanitize_audio_suffix(file.filename)
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(file_bytes)
        tmp_path = tmp.name

    async def event_generator():
        queue: asyncio.Queue[dict] = asyncio.Queue()
        connection = None
        sender_task: asyncio.Task | None = None

        try:
            try:
                loop = asyncio.get_running_loop()
                audio_data = await loop.run_in_executor(None, load_and_convert_audio, tmp_path)
            except Exception as exc:
                yield f"data: {json.dumps({'error': f'Failed to process audio: {exc}'})}\n\n"
                return

            try:
                connection = await client.speech_to_text.realtime.connect(
                    build_realtime_options(model, commit_strategy=CommitStrategy.MANUAL)
                )
            except Exception as exc:
                yield f"data: {json.dumps({'error': f'Failed to connect to STT API: {exc}'})}\n\n"
                return

            session_ready = asyncio.Event()
            final_commit_done = asyncio.Event()

            def on_session_started(_data):
                session_ready.set()

            def on_partial(data):
                queue.put_nowait({"type": "partial", "text": data.get("text", "")})

            def on_committed(data):
                queue.put_nowait(
                    {
                        "type": "committed",
                        "text": data.get("text", ""),
                        "words": data.get("words", []),
                    }
                )
                final_commit_done.set()

            def on_error(error):
                message, code = format_stt_error(error)
                event = {"type": "error", "error": message}
                if code:
                    event["code"] = code
                queue.put_nowait(event)
                final_commit_done.set()

            def on_close():
                queue.put_nowait({"type": "done"})
                final_commit_done.set()

            connection.on(RealtimeEvents.SESSION_STARTED, on_session_started)
            connection.on(RealtimeEvents.PARTIAL_TRANSCRIPT, on_partial)
            connection.on(RealtimeEvents.COMMITTED_TRANSCRIPT_WITH_TIMESTAMPS, on_committed)
            connection.on(RealtimeEvents.ERROR, on_error)
            connection.on(RealtimeEvents.CLOSE, on_close)

            async def send_audio():
                try:
                    await asyncio.wait_for(session_ready.wait(), timeout=10.0)
                    chunk_size = 8000  # ~250 ms chunks
                    chunks = [audio_data[i : i + chunk_size] for i in range(0, len(audio_data), chunk_size)]

                    for idx, chunk in enumerate(chunks):
                        chunk_b64 = base64.b64encode(chunk).decode("utf-8")
                        await connection.send({"audio_base_64": chunk_b64, "sample_rate": DEFAULT_SAMPLE_RATE})
                        if idx > 0 and idx % 80 == 0:
                            await connection.commit()
                        await asyncio.sleep(0.05)

                    await connection.commit()
                    try:
                        await asyncio.wait_for(final_commit_done.wait(), timeout=10.0)
                    except asyncio.TimeoutError:
                        logger.warning("Timeout waiting for final commit in file transcription")

                    await queue.put({"type": "done"})
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await queue.put({"type": "error", "error": str(exc)})

            sender_task = asyncio.create_task(send_audio())

            while True:
                event = await queue.get()
                if event["type"] == "done":
                    break
                yield f"data: {json.dumps(event)}\n\n"
                if event["type"] == "error":
                    break
        finally:
            _safe_unlink(tmp_path)
            if sender_task is not None:
                sender_task.cancel()
            if connection is not None:
                try:
                    await connection.close()
                except Exception:
                    pass

    try:
        return StreamingResponse(event_generator(), media_type="text/event-stream")
    except BaseException:
        _safe_unlink(tmp_path)
        raise


@router.websocket("/ws/transcribe")
async def websocket_transcribe(websocket: WebSocket):
    """WebSocket endpoint for bidirectional real-time audio streaming via ElevenLabs."""
    await websocket.accept()

    api_key = extract_websocket_api_key(websocket)
    if not is_valid_api_key(api_key):
        await websocket.send_json({"type": "error", "error": "Unauthorized"})
        await websocket.close(code=1008)
        return

    el_key_override = websocket.query_params.get("elevenlabs_api_key")
    client_to_use = get_elevenlabs_client(el_key_override)
    if client_to_use is None:
        await websocket.send_json({"type": "error", "error": "ELEVENLABS_API_KEY is not configured"})
        await websocket.close(code=1011)
        return

    model_id = websocket.query_params.get("model", DEFAULT_STT_MODEL)

    try:
        connection = await client_to_use.speech_to_text.realtime.connect(
            build_realtime_options(model_id, commit_strategy=CommitStrategy.VAD)
        )
    except Exception as exc:
        await websocket.send_json({"type": "error", "error": f"Failed to connect to ElevenLabs STT: {exc}"})
        await websocket.close(code=1011)
        return

    is_ws_connected = True
    fatal_error_sent = False
    session_ready = asyncio.Event()
    pending_tasks: set[asyncio.Task] = set()

    def _schedule(coro) -> None:
        task = asyncio.create_task(coro)
        pending_tasks.add(task)
        task.add_done_callback(pending_tasks.discard)

    async def safe_send_json(data: dict) -> None:
        nonlocal is_ws_connected
        if not is_ws_connected:
            return
        try:
            await websocket.send_json(data)
        except Exception:
            is_ws_connected = False

    def on_session_started(_data):
        session_ready.set()
        _schedule(safe_send_json({"type": "session_started"}))

    def on_partial(data):
        _schedule(safe_send_json({"type": "partial", "text": data.get("text", "")}))

    def on_committed(data):
        _schedule(
            safe_send_json(
                {
                    "type": "committed",
                    "text": data.get("text", ""),
                    "words": data.get("words", []),
                }
            )
        )

    def on_error(error):
        nonlocal fatal_error_sent
        message, code = format_stt_error(error)
        logger.error("ElevenLabs STT error (code=%s): %s", code or "unknown", message)
        payload = {"type": "error", "error": message}
        if code:
            payload["code"] = code
        if is_fatal_stt_error(message, code):
            fatal_error_sent = True
        _schedule(safe_send_json(payload))

    def on_close():
        nonlocal is_ws_connected
        if is_ws_connected:
            _schedule(safe_send_json({"type": "closed"}))
            is_ws_connected = False

    connection.on(RealtimeEvents.SESSION_STARTED, on_session_started)
    connection.on(RealtimeEvents.PARTIAL_TRANSCRIPT, on_partial)
    connection.on(RealtimeEvents.COMMITTED_TRANSCRIPT_WITH_TIMESTAMPS, on_committed)
    connection.on(RealtimeEvents.ERROR, on_error)
    connection.on(RealtimeEvents.CLOSE, on_close)

    try:
        try:
            await asyncio.wait_for(session_ready.wait(), timeout=10.0)
        except asyncio.TimeoutError:
            await websocket.send_json({"type": "error", "error": "STT session did not start within 10 seconds"})
            await websocket.close(code=1011)
            return

        while True:
            data = await websocket.receive()
            if data.get("type") == "websocket.disconnect":
                is_ws_connected = False
                break

            if "bytes" in data:
                pcm_data = data["bytes"]
                if not pcm_data:
                    continue
                chunk_b64 = base64.b64encode(pcm_data).decode("utf-8")
                await connection.send({"audio_base_64": chunk_b64, "sample_rate": DEFAULT_SAMPLE_RATE})
            elif "text" in data:
                try:
                    msg = json.loads(data["text"])
                except json.JSONDecodeError:
                    await safe_send_json({"type": "error", "error": "Invalid JSON control message"})
                    continue
                action = msg.get("action")
                if action == "commit":
                    await connection.commit()
                elif action == "stop":
                    await connection.commit()
                    break
    except (WebSocketDisconnect, RuntimeError):
        is_ws_connected = False
    except ConnectionClosed as exc:
        close_reason = getattr(exc, "reason", "") or (exc.rcvd.reason if exc.rcvd else "")
        if not fatal_error_sent:
            logger.warning(
                "ElevenLabs WS closed (%s): %s",
                exc.rcvd.code if exc.rcvd else "none",
                close_reason or "no reason",
            )
        if is_ws_connected:
            await safe_send_json({"type": "closed"})
        is_ws_connected = False
    except Exception as exc:
        logger.error("WS unexpected error: %s", exc)
        is_ws_connected = False
    finally:
        is_ws_connected = False
        for task in list(pending_tasks):
            task.cancel()
        try:
            await connection.close()
        except Exception:
            pass
