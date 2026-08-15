from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import HTTPException


class AgyAdapter:
    """Adapter for Google's Antigravity CLI (agy) print mode."""

    def __init__(self) -> None:
        self.binary = os.getenv("AGY_BIN", "agy")
        self.cwd = os.getenv("AGY_CWD", os.getenv("CODEX_PROJECT_ROOT", "."))
        self.timeout = int(os.getenv("AGY_TIMEOUT_SECONDS", "1800"))
        self.model = os.getenv("AGY_MODEL", "")
        self.output_format = os.getenv("AGY_OUTPUT_FORMAT", "stream-json")
        self.image_root = Path(os.getenv("AGY_IMAGE_ROOT", str(Path.home() / ".gemini" / "antigravity-cli" / "brain")))
        self.image_dest = Path(os.getenv("AGY_IMAGE_DEST", str(Path.cwd() / "agy-generated")))
        self.public_base_url = os.getenv("AGY_PUBLIC_BASE_URL", "http://127.0.0.1:8789").rstrip("/")

    @staticmethod
    def _event_text(event: Any) -> tuple[str, bool]:
        if not isinstance(event, dict):
            return "", False
        for container_key in ("data", "result", "response", "event", "step_update"):
            nested = event.get(container_key)
            if isinstance(nested, dict):
                text, is_delta = AgyAdapter._event_text(nested)
                if text:
                    return text, is_delta
        for key in ("delta", "text_delta", "text", "content", "output", "response"):
            value = event.get(key)
            if isinstance(value, str):
                return value, key == "delta"
        message = event.get("message")
        if isinstance(message, dict):
            return AgyAdapter._event_text(message)
        return "", False

    def _copy_generated_images(self, since: float) -> list[str]:
        if not self.image_root.is_dir():
            return []
        self.image_dest.mkdir(parents=True, exist_ok=True)
        urls = []
        for source in self.image_root.rglob("*"):
            if not source.is_file() or source.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                continue
            if source.stat().st_mtime < since - 2:
                continue
            name = str(int(time.time())) + "-" + uuid.uuid4().hex + source.suffix.lower()
            shutil.copy2(source, self.image_dest / name)
            urls.append(self.public_base_url + "/files/agy-generated/" + name)
        return urls

    async def run(
        self,
        prompt: str,
        images: list[Path],
        model: str,
        previous_thread_id: str | None = None,
    ) -> AsyncIterator[tuple[str, bool, str | None]]:
        # AGY's public print mode does not expose a stable thread-id resume flag.
        # The HTTP layer therefore sends the available conversation text each time.
        if images:
            prompt += "\n\nAttached image files:\n" + "\n".join(str(path) for path in images)
        command = [self.binary, "-p", prompt, "--output-format", self.output_format]
        selected_model = self.model if self.model and model == "agy" else ""
        if selected_model:
            command += ["--model", selected_model]
        try:
            if not os.path.isabs(self.binary) and shutil.which(self.binary) is None:
                raise HTTPException(status_code=502, detail=f"AGY CLI not found: {self.binary}; set AGY_BIN to its absolute path")
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd,
                env=os.environ.copy(),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=502, detail=f"AGY CLI not found: {self.binary}") from exc

        stderr_task = asyncio.create_task(process.stderr.read())
        started_at = time.time()
        emitted_any = False
        try:
            async with asyncio.timeout(self.timeout):
                async for raw_line in process.stdout:
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\n")
                    if not line:
                        continue
                    event = {}
                    try:
                        event = json.loads(line)
                        text, is_delta = self._event_text(event)
                    except json.JSONDecodeError:
                        text, is_delta = line, False
                    if text and not ("result" in event and emitted_any):
                        emitted_any = True
                        yield text, is_delta, None
        except asyncio.TimeoutError as exc:
            process.kill()
            raise HTTPException(status_code=504, detail="AGY task timed out") from exc
        finally:
            if process.returncode is None:
                await process.wait()
            stderr = (await stderr_task).decode("utf-8", errors="replace").strip()
            if process.returncode not in (0, None):
                raise HTTPException(status_code=502, detail=stderr or f"agy exited with code {process.returncode}")
            for image_url in self._copy_generated_images(started_at):
                yield f"\n\n![AGY generated image]({image_url})\n\n", False, None
