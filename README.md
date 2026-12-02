# GET-OUT-MY-PROMPT

English | [简体中文](README.zh-CN.md)

A lightweight local HTTP filter proxy for Claude Code that strips unwanted system prompt blocks and unused built-in tool definitions before forwarding requests to an upstream Anthropic-compatible proxy (such as CC Switch).

## Why

Claude Code injects hardcoded prompt blocks and large tool schemas into `/v1/messages` requests:
- Security testing / CTF / dual-use disclaimers
- Model identity and marketing blurbs (for example Fable 5 / Mythos 5 blocks even when routed to a third-party model)
- Large unused tool schemas (`Artifact`, `Workflow`, etc.)

This proxy sits between Claude Code and your upstream proxy (`127.0.0.1:15722 -> 127.0.0.1:15721` by default) and removes those blocks on the fly while streaming responses untouched.

## Files

- `main/filter_proxy.py`: Zero-dependency Python 3.12+ HTTP proxy with gzip handling and SSE streaming passthrough.
- `main/config.json`: Ports, tools to strip, built-in rule toggles, and custom regexes.
- `main/manage_proxy.ps1`: Start, stop, restart, status, and Windows Startup auto-launch helper.

## Usage

1. Edit `main/config.json` if your upstream proxy listens on a port other than `15721`.
2. Start the proxy:

```powershell
pwsh -File main\manage_proxy.ps1 -Action start
```

3. Point Claude Code `ANTHROPIC_BASE_URL` in `~/.claude/settings.json` to `http://127.0.0.1:15722`.
4. Verify health:

```powershell
Invoke-RestMethod http://127.0.0.1:15722/_filter/health
```

5. Enable auto-start on Windows login (no UAC needed):

```powershell
pwsh -File main\manage_proxy.ps1 -Action install-startup
```

## License

[MIT](LICENSE)
