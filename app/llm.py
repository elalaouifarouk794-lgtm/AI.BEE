"""Groq (OpenAI-compatible) client with a server-side tool loop.

The assistant runs a loop: ask the model -> if it asks for tools, run them and
feed the results back -> repeat -> stream the final answer to the browser.
If the tool budget is exhausted, a final no-tools turn gives the model a chance
to answer with what it already has instead of failing.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import httpx

from . import config, tools

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]

AVAILABLE_MODELS = [
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
]

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class LLMError(Exception):
    pass


class RateLimitError(LLMError):
    pass


def _system_prompt() -> str:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return (
        "You are Nova, a friendly, capable AI assistant. Answer the user's request directly "
        "and in the language the user wrote in.\n\n"
        "Tools:\n"
        "- Use web_search for anything current, specific or that you cannot verify: news, prices, "
        "releases, sports, addresses. Then use fetch_url on the most promising result when you need "
        "details from the page itself. Never invent URLs, quotes or statistics.\n"
        "- Use calculator for arithmetic and code_exec for real computation or data manipulation. "
        "code_exec runs in a temporary directory, so use absolute paths (the workspace path is in "
        "the NOVA_WORKSPACE environment variable) or do the work in memory.\n"
        "- Use list_files/read_file/write_file for tasks involving the user's workspace files. "
        "write_file only when the user explicitly asks to create or change a file.\n"
        "- Use get_time when the current date/time matters.\n"
        "- You may call several tools in one turn when the requests are independent; do not call "
        "tools for simple questions you can answer directly. Stop calling tools as soon as you have "
        "what you need and answer the user.\n\n"
        f"Today's UTC date is {today}. Keep answers well organized (short paragraphs, bullets or "
        "tables when useful) and say when you are unsure."
    )


async def _request_once(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[str, dict[int, dict[str, str]]]:
    """Stream one chat completion and return (text, tool_calls by index)."""
    content_parts: list[str] = []
    tool_calls: dict[int, dict[str, str]] = {}

    async with client.stream("POST", url, json=payload, headers=headers) as resp:
        if resp.status_code == 429:
            raise RateLimitError("The model provider is rate limiting requests. Please try again in a moment.")
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", errors="replace")
            if resp.status_code == 401:
                raise LLMError("The model provider rejected the API key (401). Check GROQ_API_KEY.")
            raise LLMError(f"Model request failed ({resp.status_code}): {body[:600]}")

        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            if delta.get("content"):
                content_parts.append(delta["content"])
            for call in delta.get("tool_calls") or []:
                index = call.get("index", 0)
                slot = tool_calls.setdefault(index, {"id": "", "name": "", "args": ""})
                if call.get("id"):
                    slot["id"] = call["id"]
                function = call.get("function") or {}
                if function.get("name"):
                    slot["name"] += function["name"]
                if function.get("arguments"):
                    slot["args"] += function["arguments"]

    return "".join(content_parts).strip(), tool_calls


async def stream_chat(
    messages: list[dict[str, str]],
    model: str,
    emit: Emit,
) -> None:
    if not config.GROQ_API_KEY:
        raise LLMError("GROQ_API_KEY is not set. Add it to .env or export it, then restart the server.")

    url = f"{config.GROQ_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {config.GROQ_API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    working: list[dict[str, Any]] = [{"role": "system", "content": _system_prompt()}]
    working.extend(messages)

    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0)) as client:
        for iteration in range(1, config.MAX_TOOL_ITERATIONS + 1):
            payload = {
                "model": model,
                "messages": working,
                "tools": tools.TOOL_DEFS,
                "stream": True,
                "max_tokens": 4000,
                "temperature": 1,
            }
            text, tool_calls = await _request_once(client, url, headers, payload)

            if tool_calls:
                for index in sorted(tool_calls):
                    call = tool_calls[index]
                    name = call["name"]
                    if not name:
                        continue
                    call_id = call["id"] or f"call_{index}"
                    try:
                        arguments = json.loads(call["args"] or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                    if not isinstance(arguments, dict):
                        arguments = {}

                    await emit("tool", {"name": name, "status": "running", "input": arguments})
                    try:
                        result = await tools.run_tool(name, arguments)
                        await emit("tool", {"name": name, "status": "done", "input": arguments, "output": result[:1500]})
                    except Exception as exc:  # noqa: BLE001 - surfaced to the model and UI
                        result = f"Error: {exc}"
                        await emit("tool", {"name": name, "status": "error", "input": arguments, "output": result})

                    working.append(
                        {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": name, "arguments": call["args"]},
                                }
                            ],
                        }
                    )
                    working.append({"role": "tool", "tool_call_id": call_id, "content": result})
                continue

            if text:
                await emit("token", {"delta": text})
                await emit("done", {"content": text, "iterations": iteration})
                return

            raise LLMError("The model returned an empty response. Please try again.")

        # Tool budget exhausted: one final turn without tools so the user still
        # gets an answer instead of an error.
        working.append(
            {
                "role": "user",
                "content": "Tool limit reached. Answer the user's latest request now using the information "
                "you already have. Do not call any tools.",
            }
        )
        payload = {
            "model": model,
            "messages": working,
            "stream": True,
            "max_tokens": 4000,
            "temperature": 1,
        }
        text, _ = await _request_once(client, url, headers, payload)
        if text:
            await emit("token", {"delta": text})
            await emit("done", {"content": text, "iterations": config.MAX_TOOL_ITERATIONS})
            return

    raise LLMError("The tool limit was reached before the model produced an answer.")