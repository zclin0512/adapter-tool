# Codex HTTP Adapter

[中文版](README.md)

An OpenAI-compatible HTTP gateway for running a local Codex CLI session from clients such as Open WebUI. The Adapter translates `POST /v1/chat/completions` requests into `codex exec` calls and preserves Codex thread IDs for chat sessions.

It can also invoke an optional Google Antigravity CLI backend through the `agy` model name.

## Architecture

```text
OpenAI-compatible client
        |
        v
FastAPI Adapter (/v1/chat/completions)
        |
        +--> codex exec  (model: codex)
        |
        +--> agy -p      (model: agy, optional)
```

This project provides a model gateway. It does not bundle Codex, AGY, Wind, credentials, or native MCP servers.

## Requirements

- Python 3.11 or newer
- A locally installed and authenticated `codex` CLI for the `codex` backend
- Optional `agy` CLI for the `agy` backend
- Network access appropriate for the selected backend and its tools

## Install and run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set a private random `ADAPTER_API_KEY`, then start the service:

```bash
./start.sh
```

The default listener is `http://127.0.0.1:8787`.

## Open WebUI or other OpenAI-compatible clients

- Base URL: `http://127.0.0.1:8787/v1`
- API key: the value of `ADAPTER_API_KEY`
- Model: `codex` or `agy`

Example request:

```bash
curl http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer $ADAPTER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "codex",
    "stream": false,
    "messages": [{"role": "user", "content": "Describe this project without modifying files."}]
  }'
```

Useful endpoints:

- `GET /health`
- `GET /v1/models`
- `POST /v1/chat/completions`
- `DELETE /v1/codex/sessions/{chat_key}`

## Skills and Wind

The Adapter passes the service process environment and filesystem through to the Codex CLI. To use local Skills, install them where the Codex process can discover them. To use the Wind Skill, configure the Wind API key outside this repository according to the Wind Skill documentation, then ask the `codex` model to use `wind-mcp-skill`.

This Adapter does not expose `mcp__wind__...` tools itself. Wind access works when the child Codex process can execute the installed Wind Skill's local CLI and read its credential configuration.

## Sandbox configuration

By default, `CODEX_BYPASS_SANDBOX=false`. If Linux `bubblewrap` cannot create a user namespace inside an already isolated container, set:

```dotenv
CODEX_BYPASS_SANDBOX=true
```

This passes `--dangerously-bypass-approvals-and-sandbox` to the child Codex process. Use this only inside a trusted outer sandbox or container. The safer long-term fix is to repair the host or container `bubblewrap` and user-namespace configuration.

## Sessions and storage

The Adapter stores Codex thread IDs in `CODEX_SESSION_DB` so follow-up messages can resume a conversation. The default database is `./sessions.sqlite3`; it is runtime data and is ignored by Git.

## Important security notes

This project launches local Codex/AGY command-line processes through an HTTP API. Pay attention to these two points:

- The current `/files` path statically exposes the entire directory configured by `CODEX_PROJECT_ROOT`. Do not expose the service to untrusted networks, and do not use a project root containing `.env`, credentials, or other sensitive files; before external deployment, change this to expose only the generated-image directory.
- If `ADAPTER_API_KEY` is unset or empty, the API is unauthenticated. Configure a long random API key in `.env` before starting the service, and use the service only on a trusted network.

## Publishing to GitHub

Before publishing, run:

```bash
rg -n --hidden -g '!.git' -g '!*.log' -g '!*.sqlite3' \
  'AKIA|BEGIN .*PRIVATE KEY|Bearer |API_KEY=|TOKEN=|secret|password' .
git add app.py adapters.py requirements.txt README.md README.en.md SECURITY.md .env.example .gitignore start.sh
git diff --cached
```

Do not commit `.env`, credentials, Codex auth files, Wind keys, logs, session databases, or private deployment URLs. Choose and add a license before making the repository public.

## Limitations

- The Adapter is a thin process gateway, not a full MCP host.
- Tool availability depends on the local Codex installation, Skills, CLI authentication, and outer runtime permissions.
- Non-interactive clients cannot respond to approval prompts; configure the runtime deliberately and review the security implications.
