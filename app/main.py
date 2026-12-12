"""FastAPI app: chat streaming endpoint + static frontend."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, llm

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="Nova AI",
    version="1.0.0",
    description="A Gemini-style web assistant with web search, URLs, code, files and more.",
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=60)
    model: str | None = None


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok" if config.GROQ_API_KEY else "missing_key",
        "model": config.GROQ_MODEL,
        "code_exec": config.CODE_EXEC,
        "workspace": str(config.WORKSPACE_DIR),
    }


@app.get("/api/models")
async def models() -> dict[str, Any]:
    return {
        "models": llm.AVAILABLE_MODELS,
        "default": config.GROQ_MODEL,
        "code_exec": config.CODE_EXEC,
    }


@app.post("/api/chat")
async def chat(request: ChatRequest):
    """Stream a response as server-sent events.

    Event types: token, tool (running/done/error), done, error.
    """
    if not config.GROQ_API_KEY:
        raise HTTPException(
            status_code=500,
            detail="GROQ_API_KEY is not set. Add it to .env or export it, then restart the server.",
        )

    messages: list[dict[str, str]] = []
    total_chars = 0
    for message in request.messages:
        content = (message.content or "").strip()
        if not content:
            continue
        if message.role not in {"user", "assistant"}:
            raise HTTPException(status_code=400, detail="Messages must be from 'user' or 'assistant'.")
        total_chars += len(content)
        if total_chars > 200_000:
            raise HTTPException(status_code=400, detail="Conversation is too long.")
        messages.append({"role": message.role, "content": content})

    if not messages:
        raise HTTPException(status_code=400, detail="Please send a message.")

    model = request.model if request.model in llm.AVAILABLE_MODELS else config.GROQ_MODEL

    async def event_stream():
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

        async def emit(event: str, data: dict[str, Any]) -> None:
            await queue.put((event, data))

        async def run() -> None:
            try:
                await llm.stream_chat(messages, model, emit)
            except Exception as exc:  # noqa: BLE001 - surfaced to the UI
                await emit("error", {"message": str(exc)})
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                event, data = item
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        finally:
            task.cancel()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )