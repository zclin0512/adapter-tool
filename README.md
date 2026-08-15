# Codex HTTP Adapter

[English version](README.en.md)

一个兼容 OpenAI API 的 HTTP 网关，用于让 Open WebUI 等客户端调用本地 Codex CLI 会话。Adapter 会将 `POST /v1/chat/completions` 请求转换为 `codex exec` 调用，并保存 Codex thread ID，以便在聊天会话中继续对话。

项目也支持通过模型名 `agy` 调用可选的 Google Antigravity CLI 后端。

## 架构

```text
兼容 OpenAI API 的客户端
        |
        v
FastAPI Adapter（/v1/chat/completions）
        |
        +--> codex exec（模型：codex）
        |
        +--> agy -p（模型：agy，可选）
```

本项目提供的是模型网关，不包含 Codex、AGY、Wind、任何凭据或原生 MCP 服务。

## 环境要求

- Python 3.11 或更高版本
- 已在本机安装并完成认证的 `codex` CLI（使用 `codex` 后端时需要）
- 可选的 `agy` CLI（使用 `agy` 后端时需要）
- 能够访问所选后端及其工具所需网络的运行环境

## 安装与运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`，设置一个私有且随机的 `ADAPTER_API_KEY`，然后启动服务：

```bash
./start.sh
```

默认监听地址为 `http://127.0.0.1:8787`。

## 配置 Open WebUI 或其他 OpenAI 兼容客户端

- Base URL：`http://127.0.0.1:8787/v1`
- API key：`ADAPTER_API_KEY` 的值
- Model：`codex` 或 `agy`

请求示例：

```bash
curl http://127.0.0.1:8787/v1/chat/completions \
  -H "Authorization: Bearer $ADAPTER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "codex",
    "stream": false,
    "messages": [{"role": "user", "content": "介绍这个项目，不要修改文件"}]
  }'
```

常用接口：

- `GET /health`
- `GET /v1/models`
- `POST /v1/chat/completions`
- `DELETE /v1/codex/sessions/{chat_key}`

## Skills 与 Wind

Adapter 会将服务进程的环境变量和文件系统传递给 Codex CLI。要使用本地 Skills，请将它们安装到 Codex 进程能够发现的位置。要使用 Wind Skill，请按照 Wind Skill 文档在本仓库之外配置 Wind API key，然后让 `codex` 模型使用 `wind-mcp-skill`。

Adapter 本身不会直接暴露 `mcp__wind__...` 工具。只有当子 Codex 进程能够执行已安装 Wind Skill 的本地 CLI，并且能够读取对应的凭据配置时，Wind 数据访问才会生效。

## 沙箱配置

默认情况下，`CODEX_BYPASS_SANDBOX=false`。如果 Linux `bubblewrap` 在已经隔离的容器内无法创建 user namespace，可以设置：

```dotenv
CODEX_BYPASS_SANDBOX=true
```

该配置会向子 Codex 进程传入 `--dangerously-bypass-approvals-and-sandbox`。只有在外层沙箱或容器可信的情况下才应启用。更安全的长期方案是修复宿主机或容器中的 `bubblewrap` 与 user namespace 配置。

## 会话与数据存储

Adapter 会将 Codex thread ID 保存到 `CODEX_SESSION_DB`，以便后续消息继续已有对话。默认数据库路径为 `./sessions.sqlite3`，这是运行时数据，已被 Git 忽略。


## 重要安全注意事项

本项目会通过 HTTP 接口启动本地 Codex/AGY 命令行进程，请注意以下两点：

- 当前 `/files` 路径会静态暴露 `CODEX_PROJECT_ROOT` 指向的整个目录。不要将服务暴露到不可信网络，也不要把包含 `.env`、凭据或其他敏感文件的目录作为项目根目录；对外部署前应改为只暴露生成图片目录。
- 当 `ADAPTER_API_KEY` 未设置或为空时，接口不会鉴权。启动服务前必须在 `.env` 中配置长随机 API Key，并仅在可信网络中使用。

## 发布到 GitHub 前的检查

发布前运行：

```bash
rg -n --hidden -g '!.git' -g '!*.log' -g '!*.sqlite3' \
  'AKIA|BEGIN .*PRIVATE KEY|Bearer |API_KEY=|TOKEN=|secret|password' .
git add app.py adapters.py requirements.txt README.md README.en.md SECURITY.md .env.example .gitignore start.sh
git diff --cached
```

不要提交 `.env`、凭据文件、Codex 认证文件、Wind key、日志、会话数据库或私有部署 URL。将仓库设为公开前，请选择并添加合适的开源许可证。

## 限制

- Adapter 是轻量级进程网关，不是完整的 MCP 主机。
- 工具是否可用取决于本地 Codex 安装、Skills、CLI 认证状态以及外层运行环境权限。
- 非交互式客户端无法响应授权确认提示；请谨慎配置运行环境，并评估相关安全影响。
