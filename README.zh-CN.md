# GET-OUT-MY-PROMPT

[English](README.md) | 简体中文

一个放在 Claude Code 与本地反代（如 CC Switch）之间的轻量级本地 HTTP 过滤代理。在透传请求和 SSE 流式响应的同时，实时剔除 `/v1/messages` 中不需要的内置提示词和未使用的工具定义。

## 解决的问题

Claude Code 客户端会在每次 `/v1/messages` 请求中硬编码注入大量内容：
- 授权安全测试 / CTF / 两用工具边界声明
- 模型身份与宣传文案（即使通过反代接第三方模型，客户端仍会注入 Fable 5 / Mythos 5 介绍与模型列表）
- 体积庞大但用不到的内置工具定义（如 `Artifact`、`Workflow`）

默认监听 `127.0.0.1:15722` 并转发到 `127.0.0.1:15721`（CC Switch），仅用 Python 3.12+ 标准库实现，无第三方依赖。

## 目录结构

- `main/filter_proxy.py`：过滤代理主程序（支持 gzip 请求解压与 SSE 流式透传，提供 `/_filter/health` 健康检查接口）。
- `main/config.json`：端口配置、需要移除的工具名列表、内置规则开关及自定义正则列表。
- `main/manage_proxy.ps1`：启停、重启、状态检查与 Windows 登录自启动管理脚本。

## 使用方法

1. 如上游端口不是 `15721`，修改 `main/config.json`。
2. 启动代理：

```powershell
pwsh -File main\manage_proxy.ps1 -Action start
```

3. 将 `~/.claude/settings.json` 中的 `ANTHROPIC_BASE_URL` 设为 `http://127.0.0.1:15722`。
4. 检查运行状态与生效规则：

```powershell
Invoke-RestMethod http://127.0.0.1:15722/_filter/health
```

5. 配置开机自启动（写入当前用户启动目录，无需管理员权限）：

```powershell
pwsh -File main\manage_proxy.ps1 -Action install-startup
```

## 许可证

[MIT](LICENSE)
