from __future__ import annotations

import asyncio
import base64
import binascii
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from fastapi import Depends, FastAPI, Header, HTTPException, Request as FastAPIRequest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from adapters import AgyAdapter


PROJECT_ROOT = Path(os.getenv("CODEX_PROJECT_ROOT", ".")).resolve()
CODEX_BIN = os.getenv("CODEX_BIN", "codex")
DEFAULT_MODEL = os.getenv("CODEX_MODEL", "gpt-5.6-luna")
AGY_ADAPTER = AgyAdapter()
MODEL_ALIASES = {
    "codex": DEFAULT_MODEL,
    "gpt-5.6-luna": "gpt-5.6-luna",
    "gpt-5.6-sol": "gpt-5.6-sol",
    "agy": "agy",
}

def resolve_model(name: str) -> str:
    if name not in MODEL_ALIASES:
        available = ", ".join(MODEL_ALIASES)
        raise HTTPException(status_code=400, detail=f"unsupported model: {name}; available: {available}")
    return MODEL_ALIASES[name]
TIMEOUT_SECONDS = int(os.getenv("CODEX_TIMEOUT_SECONDS", "1800"))
MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_BYTES", str(15 * 1024 * 1024)))
ALLOW_REMOTE_IMAGES = os.getenv("ALLOW_REMOTE_IMAGES", "false").lower() == "true"
ADAPTER_API_KEY = os.getenv("ADAPTER_API_KEY", "")
DB_PATH = Path(os.getenv("CODEX_SESSION_DB", str(Path.cwd() / "sessions.sqlite3"))).resolve()
CODEX_BYPASS_SANDBOX = os.getenv("CODEX_BYPASS_SANDBOX", "false").lower() in {"1", "true", "yes", "on"}
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

def init_db():
    with sqlite3.connect(DB_PATH) as db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions (chat_key TEXT NOT NULL, model TEXT NOT NULL, thread_id TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(chat_key, model))")
        db.commit()

def get_thread_id(chat_key: str, model: str) -> str | None:
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("SELECT thread_id FROM sessions WHERE chat_key = ? AND model = ?", (chat_key, model)).fetchone()
    return row[0] if row else None

def save_thread_id(chat_key: str, model: str, thread_id: str):
    with sqlite3.connect(DB_PATH) as db:
        db.execute("INSERT INTO sessions(chat_key, model, thread_id, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(chat_key, model) DO UPDATE SET thread_id=excluded.thread_id, updated_at=excluded.updated_at", (chat_key, model, thread_id, time.time()))
        db.commit()

def delete_thread_id(chat_key: str, model: str | None = None):
    with sqlite3.connect(DB_PATH) as db:
        if model:
            db.execute("DELETE FROM sessions WHERE chat_key = ? AND model = ?", (chat_key, model))
        else:
            db.execute("DELETE FROM sessions WHERE chat_key = ?", (chat_key,))
        db.commit()

init_db()

if not PROJECT_ROOT.is_dir():
    print(f"warning: CODEX_PROJECT_ROOT does not exist yet: {PROJECT_ROOT}")

app = FastAPI(title="Codex HTTP Adapter", version="0.1.0")
app.mount("/files", StaticFiles(directory=str(PROJECT_ROOT), check_dir=False), name="files")

origins = [x.strip() for x in os.getenv("CORS_ORIGINS", "").split(",") if x.strip()]
if origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )


async def authenticate(authorization: str | None = Header(default=None)) -> None:
    if not ADAPTER_API_KEY:
        return
    expected = f"Bearer {ADAPTER_API_KEY}"
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="invalid API key")


def safe_extension(media_type: str) -> str:
    media_type = media_type.split(";", 1)[0].lower()
    return mimetypes.guess_extension(media_type) or ".bin"


def save_image_bytes(data: bytes, media_type: str, temp_dir: Path) -> Path:
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="image is too large")
    if not media_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="only image inputs are supported")
    path = temp_dir / f"image-{uuid.uuid4().hex}{safe_extension(media_type)}"
    path.write_bytes(data)
    return path


def data_url_to_file(url: str, temp_dir: Path) -> Path:
    match = re.fullmatch(r"data:(image/[^;]+);base64,(.+)", url, re.DOTALL)
    if not match:
        raise HTTPException(status_code=400, detail="invalid image data URL")
    try:
        data = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid base64 image") from exc
    return save_image_bytes(data, match.group(1), temp_dir)


def remote_url_to_file(url: str, temp_dir: Path) -> Path:
    if not ALLOW_REMOTE_IMAGES:
        raise HTTPException(status_code=400, detail="remote images are disabled")
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise HTTPException(status_code=400, detail="only HTTPS image URLs are allowed")
    request = Request(url, headers={"User-Agent": "codex-http-adapter/0.1"})
    try:
        with urlopen(request, timeout=20) as response:
            media_type = response.headers.get_content_type()
            data = response.read(MAX_IMAGE_BYTES + 1)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"could not download image: {exc}") from exc
    return save_image_bytes(data, media_type, temp_dir)


def content_to_prompt(messages: list[dict[str, Any]], temp_dir: Path) -> tuple[str, list[Path]]:
    parts: list[str] = []
    images: list[Path] = []

    for message in messages:
        role = str(message.get("role", "user"))
        content = message.get("content", "")
        text_parts: list[str] = []

        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                kind = item.get("type")
                if kind == "text":
                    text_parts.append(str(item.get("text", "")))
                elif kind == "image_url":
                    image_url = item.get("image_url", {})
                    url = image_url.get("url") if isinstance(image_url, dict) else image_url
                    if not isinstance(url, str):
                        raise HTTPException(status_code=400, detail="invalid image_url")
                    images.append(
                        data_url_to_file(url, temp_dir)
                        if url.startswith("data:")
                        else remote_url_to_file(url, temp_dir)
                    )
        else:
            text_parts.append(str(content))

        parts.append(f"{role.upper()}:\n{''.join(text_parts)}")

    return "\n\n".join(parts), images


def event_text(event: Any) -> tuple[str, bool]:
    """Return (text, is_delta) for common Codex JSONL event shapes."""
    if not isinstance(event, dict):
        return "", False
    event_type = str(event.get("type", event.get("method", "")))
    params = event.get("params", {})

    if isinstance(params, dict):
        for key in ("delta", "text_delta"):
            if isinstance(params.get(key), str):
                return params[key], True

    if isinstance(event.get("delta"), str):
        return event["delta"], True

    item = event.get("item")
    if isinstance(item, dict):
        item_type = str(item.get("type", ""))
        if item_type in {"agent_message", "agentMessage"} and "completed" in event_type:
            return str(item.get("text", item.get("content", ""))), False

    return "", False


async def run_codex(prompt: str, images: list[Path], model: str, previous_thread_id: str | None) -> AsyncIterator[tuple[str, bool, str | None]]:
    command = [CODEX_BIN, "exec"]
    if CODEX_BYPASS_SANDBOX:
        command.append("--dangerously-bypass-approvals-and-sandbox")
    if previous_thread_id:
        command += ["resume", previous_thread_id]
    command += ["--model", model, "--json", "--skip-git-repo-check"]
    for image in images:
        command += ["--image", str(image)]
    command.append(prompt)

    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(PROJECT_ROOT),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=os.environ.copy(),
    )

    stderr_task = asyncio.create_task(process.stderr.read())
    discovered_thread_id = previous_thread_id
    try:
        async def read_events():
            nonlocal discovered_thread_id
            async for raw_line in process.stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        candidate = event.get("thread_id")
                        if isinstance(candidate, str):
                            discovered_thread_id = candidate
                    text, is_delta = event_text(event)
                    if text:
                        yield text, is_delta, discovered_thread_id
                except json.JSONDecodeError:
                    yield line, False, discovered_thread_id

        async with asyncio.timeout(TIMEOUT_SECONDS):
            async for value in read_events():
                yield value
    except asyncio.TimeoutError as exc:
        process.kill()
        raise HTTPException(status_code=504, detail="Codex task timed out") from exc
    finally:
        if process.returncode is None:
            await process.wait()
        stderr = (await stderr_task).decode("utf-8", errors="replace").strip()
        if process.returncode not in (0, None):
            raise HTTPException(status_code=502, detail=stderr or f"codex exited with code {process.returncode}")


async def run_backend(prompt: str, images: list[Path], model: str, previous_thread_id: str | None) -> AsyncIterator[tuple[str, bool, str | None]]:
    if model == "agy":
        async for value in AGY_ADAPTER.run(prompt, images, model, previous_thread_id):
            yield value
        return
    async for value in run_codex(prompt, images, model, previous_thread_id):
        yield value


def openai_chunk(text: str, request_id: str, model: str) -> str:
    return json.dumps({
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }, ensure_ascii=False)


@app.get("/health")
async def health():
    return {"status": "ok", "project_root": str(PROJECT_ROOT)}




@app.get("/v1/models", dependencies=[Depends(authenticate)])
async def models():
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "agy" if name.startswith("agy") else "openai"} for name in MODEL_ALIASES]}


def chat_key_from_request(body: dict[str, Any], request: FastAPIRequest, fallback: str) -> str:
    metadata = body.get("metadata")
    candidates = [
        body.get("chat_id"),
        body.get("conversation_id"),
        body.get("session_id"),
        metadata.get("chat_id") if isinstance(metadata, dict) else None,
        metadata.get("conversation_id") if isinstance(metadata, dict) else None,
        request.headers.get("x-openwebui-chat-id"),
    ]
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def latest_user_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for message in reversed(messages):
        if str(message.get("role", "")) == "user":
            return [message]
    return [messages[-1]]


@app.delete("/v1/codex/sessions/{chat_key}", dependencies=[Depends(authenticate)])
async def delete_session(chat_key: str, model: str | None = None):
    delete_thread_id(chat_key, model)
    return {"deleted": True, "chat_key": chat_key, "model": model}


@app.post("/v1/chat/completions", dependencies=[Depends(authenticate)])
async def chat_completions(body: dict[str, Any], request: FastAPIRequest):
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail="messages must be a non-empty array")

    requested_model = str(body.get("model", "codex"))
    selected_model = resolve_model(requested_model)
    model = requested_model
    stream = bool(body.get("stream", False))
    request_id = f"chatcmpl-{uuid.uuid4().hex}"
    chat_key = chat_key_from_request(body, request, request_id)
    previous_thread_id = get_thread_id(chat_key, selected_model)

    temp = tempfile.TemporaryDirectory(prefix="codex-input-")
    prompt_messages = latest_user_messages(messages) if previous_thread_id else messages
    prompt, images = content_to_prompt(prompt_messages, Path(temp.name))

    if stream:
        async def generate():
            discovered_thread_id = previous_thread_id
            try:
                async for text, _is_delta, event_thread_id in run_backend(prompt, images, selected_model, previous_thread_id):
                    discovered_thread_id = event_thread_id or discovered_thread_id
                    if await request.is_disconnected():
                        break
                    yield f"data: {openai_chunk(text, request_id, model)}\n\n"
                if discovered_thread_id:
                    save_thread_id(chat_key, selected_model, discovered_thread_id)
                final = {
                    "id": request_id,
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(final)}\n\ndata: [DONE]\n\n"
            except Exception as exc:
                error = {"error": {"message": str(exc), "type": "codex_error"}}
                yield f"data: {json.dumps(error)}\n\n"
            finally:
                temp.cleanup()

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"X-Codex-Session": chat_key},
        )

    chunks: list[str] = []
    discovered_thread_id = previous_thread_id
    async for text, _is_delta, event_thread_id in run_backend(prompt, images, selected_model, previous_thread_id):
        discovered_thread_id = event_thread_id or discovered_thread_id
        chunks.append(text)
    if discovered_thread_id:
        save_thread_id(chat_key, selected_model, discovered_thread_id)

    response = JSONResponse({
        "id": request_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "".join(chunks)},
            "finish_reason": "stop",
        }],
    }, headers={"X-Codex-Session": chat_key})
    temp.cleanup()
    return response


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8787")))
