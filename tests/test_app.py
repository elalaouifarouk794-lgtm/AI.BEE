import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import config, tools
from app.main import app
from app.search import parse_rss

client = TestClient(app)


# ---------------------------------------------------------------- tools


def test_calculator_basic():
    assert tools.calculator({"expression": "12*(3+4)"}) == "84"


def test_calculator_division():
    assert tools.calculator({"expression": "7/2"}) == "3.5"


def test_calculator_rejects_code_execution():
    with pytest.raises(tools.ToolError):
        tools.calculator({"expression": "__import__('os').system('echo hacked')"})


def test_calculator_rejects_huge_exponent():
    with pytest.raises(tools.ToolError):
        tools.calculator({"expression": "2**100000"})


def test_read_file_escape_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    (tmp_path.parent / "outside.txt").write_text("nope", encoding="utf-8")
    with pytest.raises(tools.ToolError):
        tools.read_file({"path": "../outside.txt"})


def test_write_read_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    tools.write_file({"path": "notes/hello.txt", "content": "hi there"})
    assert tools.read_file({"path": "notes/hello.txt"}) == "hi there"


def test_write_outside_workspace_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    with pytest.raises(tools.ToolError):
        tools.write_file({"path": "../escaped.txt", "content": "nope"})


def test_dotenv_is_protected(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    (tmp_path / ".env").write_text("SECRET=s***", encoding="utf-8")
    with pytest.raises(tools.ToolError):
        tools.read_file({"path": ".env"})


def test_list_files(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    data = json.loads(tools.list_files({"path": "."}))
    assert any(entry["name"] == "a.txt" for entry in data["entries"])


def test_fetch_url_rejects_localhost():
    with pytest.raises(tools.ToolError):
        asyncio.run(tools.fetch_url({"url": "http://localhost:8000/"}))


def test_fetch_url_rejects_private_ip():
    with pytest.raises(tools.ToolError):
        asyncio.run(tools.fetch_url({"url": "http://192.168.1.10/"}))


def test_parse_rss():
    sample = """<?xml version="1.0"?>
    <rss><channel><item>
      <title>Hello</title>
      <link>https://example.com/post</link>
      <description><![CDATA[<b>Hi</b> there]]></description>
    </item></channel></rss>
    """
    items = parse_rss(sample)
    assert len(items) == 1
    assert items[0]["title"] == "Hello"
    assert items[0]["url"] == "https://example.com/post"
    assert items[0]["snippet"] == "Hi there"


# ---------------------------------------------------------------- api


def test_index_loads():
    response = client.get("/")
    assert response.status_code == 200
    assert "Nova" in response.text


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert "status" in body
    assert "model" in body


def test_models_endpoint():
    response = client.get("/api/models")
    assert response.status_code == 200
    body = response.json()
    assert body["default"] in body["models"]


def test_chat_requires_api_key(monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    response = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 500


def test_chat_rejects_empty_messages():
    response = client.post("/api/chat", json={"messages": []})
    assert response.status_code == 422