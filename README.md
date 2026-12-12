# Nova

An unofficial, Gemini-style AI assistant that runs in your browser. It chats with
a Groq-hosted model and can actively help: search the web, read pages, run Python,
do arithmetic, and read/write files inside a workspace you choose.

- Streaming answers with a Stop button
- Markdown rendering, including tables and code blocks with copy buttons
- Server-side tool loop (the model decides which tools to call)
- No build step, no frontend bundler — FastAPI + vanilla JS
- Keys stay server-side; the browser only talks to your own server

> Unofficial and not affiliated with Google or Gemini. "Nova" is a name for this
> project, not a Google product.

## Features

| Capability | Tool |
| --- | --- |
| Web search (titles, URLs, snippets) | `web_search` |
| Fetch and read a page as text | `fetch_url` |
| Arithmetic without `eval()` | `calculator` |
| Run Python with a 10s timeout | `code_exec` |
| List / read / write workspace files | `list_files`, `read_file`, `write_file` |
| Current UTC time | `get_time` |

The UI shows every tool call and its output, streams the answer, keeps your
conversations in the browser (localStorage), and remembers the selected model.

## Quick start

Requirements: Python 3.10+ and a Groq API key (free tier is fine):
<https://console.groq.com/keys>

```bash
git clone https://github.com/elalaouifarouk794-lgtm/AI.BEE.git
cd AI.BEE
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env and paste your GROQ_API_KEY

uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000>.

Docker alternative:

```bash
docker build -t nova-ai .
docker run --rm -p 8000:8000 -e GROQ_API_KEY=your_key_here -v "$PWD/workspace:/workspace" nova-ai
```

## Tools and safety

- **Workspace confinement.** File tools are limited to `WORKSPACE_DIR` (default:
  the project root). Paths that escape it, `.env`, private keys, `.git`, virtual
  environments and `node_modules` are rejected.
- **SSRF guard.** `fetch_url` refuses localhost, private, link-local and reserved
  addresses.
- **Code execution.** `code_exec` runs in a temp directory with a scrubbed
  environment, a 10-second timeout and capped output. It is **not** a hardened
  security boundary — the code runs with the same OS privileges as the server.
  Set `CODE_EXEC=false` to disable it entirely.
- **No public auth.** The app has no login. Keep it bound to `127.0.0.1` on a
  trusted machine, or put it behind a reverse proxy with authentication before
  exposing it. Anyone who reaches the server can spend your API quota and run
  tools with your permissions.
- **Provider limits.** Groq rate limits (TPM/ITPM) surface as a friendly error in
  the chat. Searches can also be rate-limited or blocked by the provider; the
  app falls back from Bing to Wikipedia's search API, and `fetch_url` still works
  for known URLs.

## Configuration

All settings are optional except `GROQ_API_KEY`:

| Variable | Default | Purpose |
| --- | --- | --- |
| `GROQ_API_KEY` | — | Groq API key (required) |
| `GROQ_MODEL` | `openai/gpt-oss-20b` | Model id (also available: `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`) |
| `GROQ_BASE_URL` | `https://api.groq.com/openai/v1` | Any OpenAI-compatible base URL |
| `WORKSPACE_DIR` | project root | Directory file tools are confined to |
| `CODE_EXEC` | `true` | Set `false` to disable Python execution |
| `MAX_TOOL_ITERATIONS` | `4` | Max tool rounds before a final answer |

## Development

```bash
pip install -r requirements-dev.txt
pytest -q
```

GitHub Actions runs the tests on every push (`.github/workflows/ci.yml`).

## Project layout

```
app/
  main.py      FastAPI app, SSE streaming endpoint, static files
  llm.py       Groq client, tool loop, final-answer fallback
  tools.py     Tool implementations and safety rules
  search.py    Bing RSS search + Wikipedia fallback
  static/      Chat UI (HTML/CSS/JS, no build step)
tests/         Tool safety and API tests
```

## Roadmap

- Conversation persistence on the server (multi-device history)
- Image/PDF input and generation
- Streaming tool results and richer citations
- Optional login and per-user rate limits
- Configurable search provider (Brave/Google) via API key

## License

MIT — see [LICENSE](LICENSE).