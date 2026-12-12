"""Tools the assistant can call.

Each tool is an async function taking a dict of arguments and returning text.
Safety rules:

* file tools are confined to ``config.WORKSPACE_DIR`` and refuse sensitive
  files (.env, private keys, .git, virtualenvs, node_modules);
* the URL fetcher refuses localhost, private and link-local addresses (SSRF
  guard) and caps response size;
* code execution runs in a temp directory with a scrubbed environment, a hard
  timeout and capped output. It is *not* a hardened security boundary -- the
  code runs with the same OS privileges as the server. Disable with
  ``CODE_EXEC=false``.
"""

from __future__ import annotations

import ast
import asyncio
import html
import ipaddress
import json
import math
import operator
import os
import re
import socket
from html.parser import HTMLParser
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from . import config

MAX_READ_BYTES = 200_000
MAX_WRITE_CHARS = 200_000
MAX_OUTPUT_CHARS = 4000
MAX_CODE_CHARS = 20_000
MAX_CMD_SECONDS = 10
MAX_FETCH_BYTES = 400_000
MAX_FETCH_CHARS = 8000

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

BLOCKED_DIR_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
}


class ToolError(Exception):
    """A user-facing tool failure."""


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def _resolve(path: str, *, must_exist: bool) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ToolError("A non-empty 'path' argument is required.")

    root = config.WORKSPACE_DIR
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise ToolError(f"Cannot resolve path: {exc}") from exc

    if resolved != root and root not in resolved.parents:
        raise ToolError("Path is outside the workspace.")

    name = resolved.name.lower()
    if (
        name.startswith(".env")
        or name in {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
        or name.startswith("credentials")
        or name.endswith((".pem", ".key", ".p12", ".pfx"))
        or any(part in BLOCKED_DIR_NAMES for part in resolved.parts)
    ):
        raise ToolError("That file or folder is protected.")

    if must_exist and not resolved.exists():
        raise ToolError("That path does not exist.")
    return resolved


# ---------------------------------------------------------------------------
# Web
# ---------------------------------------------------------------------------


def _strip_html(fragment: str) -> str:
    fragment = re.sub(r"(?s)<(script|style).*?</\1>", " ", fragment)
    fragment = re.sub(r"(?s)<[^>]+>", " ", fragment)
    return html.unescape(re.sub(r"\s+", " ", fragment)).strip()


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "template"}
    BLOCK = {
        "address", "article", "blockquote", "br", "div", "footer", "h1", "h2",
        "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "p",
        "pre", "section", "table", "tr", "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag in self.BLOCK:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self.BLOCK:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        raw = re.sub(r"\n\s*\n+", "\n\n", raw)
        lines = [line.strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _assert_public_host(host: str) -> None:
    host = (host or "").strip().rstrip(".").lower()
    if not host:
        raise ToolError("URL is missing a hostname.")
    if host in {"localhost", "metadata", "metadata.google.internal"} or host.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise ToolError("Refusing to fetch local or internal addresses.")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ToolError(f"Cannot resolve host '{host}'.") from exc
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        ):
            raise ToolError("Refusing to fetch a private or reserved address.")


async def fetch_url(args: dict[str, Any]) -> str:
    url = (args.get("url") or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ToolError("'url' must be an http:// or https:// URL.")
    _assert_public_host(parsed.hostname or "")

    async with httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9"},
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        raw = resp.content[:MAX_FETCH_BYTES]

    if "html" not in content_type and "xml" not in content_type and "text" not in content_type:
        raise ToolError(f"Unsupported content type: {content_type or 'unknown'}")

    charset = resp.encoding or "utf-8"
    body = raw.decode(charset, errors="replace")

    if parsed.path.endswith((".json", ".xml")) or "json" in content_type or "xml" in content_type:
        return body[:MAX_FETCH_CHARS] or "(empty response)"

    if "html" in content_type:
        parser = _TextExtractor()
        parser.feed(body)
        text = parser.text()
    else:
        text = body

    if not text.strip():
        return "(no readable text found)"
    if len(text) > MAX_FETCH_CHARS:
        text = text[:MAX_FETCH_CHARS] + "\n\n[truncated]"
    return text


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


async def web_search(args: dict[str, Any]) -> str:
    from .search import web_search as _search

    query = (args.get("query") or "").strip()
    if not query:
        raise ToolError("'query' is required.")
    try:
        num_results = int(args.get("num_results") or 5)
    except (TypeError, ValueError):
        num_results = 5
    try:
        results = await _search(query, num_results)
    except Exception as exc:
        raise ToolError(str(exc)) from exc
    return json.dumps(results, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Calculator (no eval())
# ---------------------------------------------------------------------------

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def calculator(args: dict[str, Any]) -> str:
    expression = (args.get("expression") or "").strip()
    if not expression:
        raise ToolError("'expression' is required.")
    if len(expression) > 200:
        raise ToolError("Expression is too long.")

    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ToolError(f"Invalid expression: {exc.msg}") from exc

    def evaluate(node: ast.AST) -> int | float:
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left = evaluate(node.left)
            right = evaluate(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ToolError("Exponent too large.")
            return _OPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](evaluate(node.operand))
        raise ToolError("Unsupported expression. Use numbers and + - * / // % **.")

    result = evaluate(tree)
    if isinstance(result, float) and (math.isnan(result) or math.isinf(result)):
        raise ToolError("Result is not a finite number.")
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return str(result)


# ---------------------------------------------------------------------------
# Code execution (best-effort isolation, not a security boundary)
# ---------------------------------------------------------------------------


async def run_code(args: dict[str, Any]) -> str:
    if not config.CODE_EXEC:
        raise ToolError("Code execution is disabled (CODE_EXEC=false).")
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ToolError("'code' is required.")
    if len(code) > MAX_CODE_CHARS:
        raise ToolError("Code is too long.")

    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": tempfile.gettempdir(),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NOVA_WORKSPACE": str(config.WORKSPACE_DIR),
    }

    with tempfile.TemporaryDirectory(prefix="nova-run-") as tmp:
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-c",
                code,
                cwd=tmp,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=MAX_CMD_SECONDS)
        except asyncio.TimeoutError as exc:
            raise ToolError(f"Code timed out after {MAX_CMD_SECONDS}s.") from exc
        except OSError as exc:
            raise ToolError(f"Could not start Python: {exc}") from exc

    out = stdout.decode(errors="replace")
    err = stderr.decode(errors="replace")
    if proc.returncode != 0:
        detail = err.strip() or out.strip() or f"exit code {proc.returncode}"
        return f"Error (exit {proc.returncode}):\n{detail[:MAX_OUTPUT_CHARS]}"
    combined = out.strip()
    if err.strip():
        combined = (combined + "\n" + err.strip()).strip()
    return combined[:MAX_OUTPUT_CHARS] or "(no output)"


# ---------------------------------------------------------------------------
# File tools
# ---------------------------------------------------------------------------


def list_files(args: dict[str, Any]) -> str:
    target = _resolve(args.get("path") or ".", must_exist=True)
    if not target.is_dir():
        raise ToolError("Path is not a directory.")
    entries = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:200]:
        rel = str(child.relative_to(config.WORKSPACE_DIR))
        if child.is_dir():
            entries.append({"name": child.name + "/", "type": "dir"})
        else:
            entries.append({"name": child.name, "type": "file", "size": child.stat().st_size})
    if len(list(target.iterdir())) > 200:
        entries.append({"note": "showing first 200 entries"})
    return json.dumps({"path": str(target), "entries": entries}, indent=2)


def read_file(args: dict[str, Any]) -> str:
    path = _resolve(args.get("path") or "", must_exist=True)
    if not path.is_file():
        raise ToolError("Path is not a file.")
    if path.stat().st_size > MAX_READ_BYTES:
        raise ToolError(f"File is too large to read (limit {MAX_READ_BYTES} bytes).")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ToolError(f"Cannot read file: {exc}") from exc
    if len(text) > MAX_READ_BYTES:
        text = text[:MAX_READ_BYTES] + "\n\n[truncated]"
    return text


def write_file(args: dict[str, Any]) -> str:
    path = _resolve(args.get("path") or "", must_exist=False)
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("'content' must be a string.")
    if len(content) > MAX_WRITE_CHARS:
        raise ToolError(f"Content is too large (limit {MAX_WRITE_CHARS} chars).")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise ToolError(f"Cannot write file: {exc}") from exc
    return f"Wrote {len(content)} characters to {path}"


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


def get_time(args: dict[str, Any]) -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the public web and return the best matching page titles, URLs and "
                "snippets. Use for current events, prices, documentation and anything that "
                "changed recently. Returns JSON with title/url/snippet fields."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query."},
                    "num_results": {"type": "integer", "description": "Results 1-10. Default 5."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": (
                "Download a public web page and return its readable text (HTML stripped, "
                "scripts removed). Use after web_search when you need the full content of "
                "a specific URL. JSON/XML is returned raw. Refuses local/private addresses."
            ),
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Absolute http(s) URL."}},
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Evaluate a basic arithmetic expression with + - * / // % **.",
            "parameters": {
                "type": "object",
                "properties": {"expression": {"type": "string", "description": "E.g. '12*(3+4)'"}},
                "required": ["expression"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "code_exec",
            "description": (
                "Run Python 3 code in a temporary directory with a 10-second timeout and "
                "a scrubbed environment. Use for calculations, parsing and small experiments. "
                "The working directory is temporary: use absolute paths (the workspace path is "
                "available in NOVA_WORKSPACE) or keep everything in memory. The code runs with "
                "the server's OS privileges, so only run it when it is appropriate for the user's request."
            ),
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string", "description": "Python 3 source code."}},
                "required": ["code"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and folders inside the workspace directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative or absolute path. Default '.'."}},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file from the workspace (up to 200 KB).",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "File path inside the workspace."}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a text file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path inside the workspace."},
                    "content": {"type": "string", "description": "Full text content to write."},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Get the current UTC date and time.",
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        },
    },
]

TOOL_IMPL: dict[str, Callable[[dict[str, Any]], Any]] = {
    "web_search": web_search,
    "fetch_url": fetch_url,
    "calculator": calculator,
    "code_exec": run_code,
    "list_files": list_files,
    "read_file": read_file,
    "write_file": write_file,
    "get_time": get_time,
}


async def run_tool(name: str, args: dict[str, Any]) -> str:
    impl = TOOL_IMPL.get(name)
    if impl is None:
        raise ToolError(f"Unknown tool: {name}")
    if not isinstance(args, dict):
        raise ToolError("Tool arguments must be a JSON object.")
    result = impl(args)
    if asyncio.iscoroutine(result):
        result = await result
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)