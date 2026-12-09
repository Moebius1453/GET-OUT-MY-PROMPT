"""Local HTTP proxy that strips unwanted prompt and tool injections before forwarding to upstream proxy."""

import argparse
import contextlib
import gzip
import http.client
import http.server
import io
import json
import os
import re
import socketserver
import threading
import time
import zlib

BUILTIN_TEXT_RULES = {
    "security_boundary_notice": re.compile(
        r"\n*IMPORTANT:\s*Assist with authorized security testing[\s\S]*?defensive use cases\.\s*",
        re.IGNORECASE,
    ),
    "fable5_mythos5_promo": re.compile(
        r"\n*This iteration of Claude is Claude (?:Fable|Opus|Sonnet|Haiku|Mythos)[^\n]*[\s\S]*?(?:claude-fable-5-mythos-5|anthropic\.com/news/)[^\n]*\.\s*",
        re.IGNORECASE,
    ),
    "env_model_identity_promo": re.compile(
        r"\n*\s*-\s*You are powered by the model named (?:Fable|Opus|Sonnet|Haiku|Claude)[^\n]*\n?"
        r"(?:\s*-\s*Assistant knowledge cutoff[^\n]*\n?)?"
        r"(?:\s*-\s*The most recent Claude models are[^\n]*\n?)?"
        r"(?:\s*-\s*Claude Code is available as a CLI[^\n]*\n?)?"
        r"(?:\s*-\s*Fast mode for Claude Code uses[^\n]*\n?)?",
        re.IGNORECASE,
    ),
    "artifact_skill_lines": re.compile(
        r"^\s*-\s*artifact-(?:design|diagramming):[^\n]*\n?",
        re.MULTILINE,
    ),
}

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


def load_config(config_path: str) -> dict:
    default_cfg = {
        "listen_host": "127.0.0.1",
        "listen_port": 15722,
        "upstream_host": "127.0.0.1",
        "upstream_port": 15721,
        "strip_tools": ["Artifact", "Workflow"],
        "rules": {name: True for name in BUILTIN_TEXT_RULES},
        "custom_strip_regexes": [],
    }
    if not config_path or not os.path.exists(config_path):
        return default_cfg
    with open(config_path, encoding="utf-8") as f:
        user_cfg = json.load(f)
    merged = dict(default_cfg)
    merged.update(user_cfg)
    return merged


def compile_active_rules(cfg: dict) -> list[tuple[str, re.Pattern]]:
    active = []
    enabled_map = cfg.get("rules") or {}
    for name, pattern in BUILTIN_TEXT_RULES.items():
        if enabled_map.get(name, True):
            active.append((name, pattern))
    for idx, item in enumerate(cfg.get("custom_strip_regexes") or []):
        if isinstance(item, str) and item:
            active.append((f"custom_{idx}", re.compile(item, re.MULTILINE)))
        elif isinstance(item, dict) and item.get("enabled", True) and item.get("pattern"):
            flags = re.IGNORECASE if item.get("ignorecase") else 0
            if item.get("multiline", True):
                flags |= re.MULTILINE
            active.append((item.get("name") or f"custom_{idx}", re.compile(item["pattern"], flags)))
    return active


def strip_text(text: str, active_rules: list[tuple[str, re.Pattern]], stats: dict) -> str:
    if not isinstance(text, str) or not text:
        return text
    out = text
    for name, pattern in active_rules:
        new_out, count = pattern.subn("\n", out)
        if count > 0:
            stats["rules"][name] = stats["rules"].get(name, 0) + count
            stats["chars_removed"] += len(out) - len(new_out)
            out = new_out
    if stats["chars_removed"] > 0:
        out = re.sub(r"\n{3,}", "\n\n", out)
    return out


def clean_content_blocks(blocks, active_rules: list[tuple[str, re.Pattern]], stats: dict):
    if isinstance(blocks, str):
        return strip_text(blocks, active_rules, stats)
    if not isinstance(blocks, list):
        return blocks
    new_blocks = []
    for block in blocks:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            cleaned = strip_text(block["text"], active_rules, stats)
            if cleaned.strip():
                new_block = dict(block)
                new_block["text"] = cleaned
                new_blocks.append(new_block)
            else:
                stats["chars_removed"] += len(block["text"])
        else:
            new_blocks.append(block)
    return new_blocks


def filter_messages_payload(
    raw_bytes: bytes,
    active_rules: list[tuple[str, re.Pattern]],
    strip_tool_names: set[str],
    log_fn=None,
) -> bytes:
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return raw_bytes

    if not isinstance(payload, dict):
        return raw_bytes

    stats = {"rules": {}, "tools_removed": [], "chars_removed": 0}

    if "system" in payload:
        payload["system"] = clean_content_blocks(payload["system"], active_rules, stats)

    # Skill lists and system-reminder blocks can also appear inside messages[].content
    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if isinstance(msg, dict) and "content" in msg:
                msg["content"] = clean_content_blocks(msg["content"], active_rules, stats)

    tools = payload.get("tools")
    if isinstance(tools, list) and strip_tool_names:
        kept_tools = []
        for tool in tools:
            if isinstance(tool, dict) and tool.get("name") in strip_tool_names:
                stats["tools_removed"].append(tool["name"])
                stats["chars_removed"] += len(json.dumps(tool, ensure_ascii=False))
            else:
                kept_tools.append(tool)
        payload["tools"] = kept_tools

    if log_fn and (stats["rules"] or stats["tools_removed"]):
        log_fn(
            f"[filtered] removed_tools={stats['tools_removed']} "
            f"rules={stats['rules']} approx_chars_saved={stats['chars_removed']}"
        )

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class FilterProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream_host = "127.0.0.1"
    upstream_port = 15721
    active_rules: list[tuple[str, re.Pattern]] = []
    strip_tool_names: set[str] = set()
    log_path = None
    log_lock = threading.Lock()

    def log_message(self, format, *args):
        pass

    @classmethod
    def write_log(cls, msg: str):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n"
        if cls.log_path:
            with cls.log_lock, open(cls.log_path, "a", encoding="utf-8") as f:
                f.write(line)

    def _forward(self):
        path_only = self.path.split("?", 1)[0]
        if self.command == "GET" and path_only == "/_filter/health":
            info = {
                "status": "ok",
                "upstream": f"{self.upstream_host}:{self.upstream_port}",
                "strip_tools": sorted(self.strip_tool_names),
                "active_rules": [name for name, _ in self.active_rules],
            }
            payload = json.dumps(info, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            self.close_connection = True
            return

        content_len = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(content_len) if content_len > 0 else b""

        content_encoding = (self.headers.get("Content-Encoding") or "").lower()
        was_gzip = "gzip" in content_encoding
        if was_gzip and body:
            with contextlib.suppress(OSError, EOFError, zlib.error):
                body = gzip.decompress(body)

        if self.command == "POST" and path_only.endswith("/v1/messages") and body:
            body = filter_messages_payload(
                body,
                active_rules=self.active_rules,
                strip_tool_names=self.strip_tool_names,
                log_fn=self.write_log,
            )
            if was_gzip:
                buf = io.BytesIO()
                with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
                    gz.write(body)
                body = buf.getvalue()

        fwd_headers = {}
        for k, v in self.headers.items():
            if k.lower() in HOP_BY_HOP_HEADERS:
                continue
            fwd_headers[k] = v
        fwd_headers["Host"] = f"{self.upstream_host}:{self.upstream_port}"
        if body or content_len > 0:
            fwd_headers["Content-Length"] = str(len(body))

        conn = http.client.HTTPConnection(self.upstream_host, self.upstream_port, timeout=600)
        try:
            conn.request(self.command, self.path, body=body if body else None, headers=fwd_headers)
            resp = conn.getresponse()

            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                kl = k.lower()
                if kl == "transfer-encoding" and "chunked" in v.lower():
                    continue
                if kl in (
                    "connection",
                    "keep-alive",
                    "proxy-authenticate",
                    "proxy-authorization",
                    "te",
                    "trailers",
                    "upgrade",
                ):
                    continue
                self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()

            while True:
                chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 - HTTP proxy top-level error boundary returns 502
            self.write_log(f"[error] {self.command} {self.path}: {exc}")
            err_body = json.dumps({"error": {"type": "proxy_error", "message": str(exc)}}).encode(
                "utf-8"
            )
            with contextlib.suppress(OSError):
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(err_body)
        finally:
            conn.close()
            self.close_connection = True

    def do_GET(self):
        self._forward()

    def do_POST(self):
        self._forward()

    def do_PUT(self):
        self._forward()

    def do_DELETE(self):
        self._forward()

    def do_PATCH(self):
        self._forward()

    def do_OPTIONS(self):
        self._forward()


def main():
    default_cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    parser = argparse.ArgumentParser(description="GET-OUT-MY-PROMPT local filter proxy")
    parser.add_argument("--config", default=default_cfg_path)
    parser.add_argument("--listen-host", default=None)
    parser.add_argument("--listen-port", type=int, default=None)
    parser.add_argument("--upstream-host", default=None)
    parser.add_argument("--upstream-port", type=int, default=None)
    parser.add_argument("--log-file", default=None)
    args = parser.parse_args()

    cfg = load_config(args.config)
    listen_host = args.listen_host or cfg["listen_host"]
    listen_port = args.listen_port or int(cfg["listen_port"])
    upstream_host = args.upstream_host or cfg["upstream_host"]
    upstream_port = args.upstream_port or int(cfg["upstream_port"])
    log_file = args.log_file or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "filter-proxy.log"
    )

    FilterProxyHandler.upstream_host = upstream_host
    FilterProxyHandler.upstream_port = upstream_port
    FilterProxyHandler.active_rules = compile_active_rules(cfg)
    FilterProxyHandler.strip_tool_names = set(cfg.get("strip_tools") or [])
    FilterProxyHandler.log_path = log_file

    server = ThreadingHTTPServer((listen_host, listen_port), FilterProxyHandler)
    FilterProxyHandler.write_log(
        f"[started] http://{listen_host}:{listen_port} -> http://{upstream_host}:{upstream_port} "
        f"tools={sorted(FilterProxyHandler.strip_tool_names)} rules={[n for n, _ in FilterProxyHandler.active_rules]}"
    )
    print(
        f"GET-OUT-MY-PROMPT listening on http://{listen_host}:{listen_port} -> http://{upstream_host}:{upstream_port}"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
