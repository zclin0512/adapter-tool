# Security notes

This service launches local command-line agents on behalf of HTTP clients. Treat it as a privileged local gateway.

## Before deployment

- Set a long random `ADAPTER_API_KEY` and keep it outside Git.
- Bind to `127.0.0.1` unless a trusted reverse proxy, firewall, and TLS endpoint protect the service.
- Do not commit `.env`, logs, session databases, CLI auth files, Wind keys, or generated images.
- Give the service account the smallest filesystem and network permissions practical.
- Keep `ALLOW_REMOTE_IMAGES=false` unless remote image fetching and its SSRF implications are understood.

## Sandbox bypass

`CODEX_BYPASS_SANDBOX=true` adds Codex's `--dangerously-bypass-approvals-and-sandbox` option. Use it only when the Adapter is already inside a trusted outer container or equivalent isolation boundary. Prefer fixing the host/container `bubblewrap` user-namespace configuration and leaving this option disabled.

## Wind data

The Adapter does not implement Wind authentication itself. A Codex Skill or local Wind CLI must be installed and configured separately. Keep `WIND_API_KEY` out of this repository and out of logs.

## Publishing checklist

1. Search the tree for API keys, bearer tokens, private URLs, personal paths, and logs.
2. Remove runtime databases, caches, generated files, and shell history.
3. Review `git diff --cached` before pushing.
4. Rotate any credential that has ever been committed or exposed.
