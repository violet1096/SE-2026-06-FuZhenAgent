"""HTTP 服务层：静态页面 + JSON 接口。

只用 Python 标准库，不装任何第三方包：
    python -m app.server --port 8000
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import agent, tools

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
ACCESS_LOG = LOG_DIR / "access.log"


def _log(method: str, path: str, status: int, cost_ms: float, note: str = "") -> None:
    line = (f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            f"\t{method}\t{path}\t{status}\t{cost_ms:.1f}ms\t{note}\n")
    with open(ACCESS_LOG, "a", encoding="utf-8") as f:
        f.write(line)


class Handler(BaseHTTPRequestHandler):
    server_version = "FuzhenBot/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 关闭默认 stderr 噪声
        return

    # ------------------------------------------------------------ 工具
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    # ------------------------------------------------------------ GET
    def do_GET(self) -> None:
        t0 = time.perf_counter()
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._serve_file(WEB / "index.html")
        elif path.startswith("/static/"):
            self._serve_file(WEB / path[len("/static/"):])
        elif path == "/api/health":
            self._json(200, {"status": "ok", "time": datetime.now().isoformat(timespec="seconds"),
                             "tools": len(tools.tool_manifest())})
        elif path == "/api/tools":
            self._json(200, {"tools": tools.tool_manifest()})
        elif path == "/api/hospitals":
            self._json(200, {"hospitals": [
                {"id": h["id"], "name": h["name"], "departments": [d["name"] for d in h["departments"]]}
                for h in tools.HOSPITALS]})
        else:
            self._json(404, {"error": "not found"})
        self._finish(t0, path, 200)

    def _serve_file(self, fp: Path) -> None:
        if not fp.exists() or not fp.is_file():
            self._json(404, {"error": "not found"})
            return
        ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, fp.read_bytes(), ctype)

    # ------------------------------------------------------------ POST
    def do_POST(self) -> None:
        t0 = time.perf_counter()
        path = urlparse(self.path).path
        data = self._read_json()

        if path == "/api/chat":
            text = str(data.get("text", ""))
            sid = data.get("session_id")
            try:
                out = agent.chat(sid, text)
                code = 200
            except Exception as exc:  # 兜底：不让一次异常打断整段对话
                out = {"session_id": sid or "", "state": "ERROR",
                       "messages": [{"role": "agent", "kind": "warning",
                                     "text": "系统出了点问题，刚才那步没办成，请再说一次或转人工。"}],
                       "error": str(exc)}
                code = 500
            self._json(code, out)
            # 日志只记长度，不落用户原话，避免把姓名、电话写进日志
            self._finish(t0, path, code, f"len={len(text)}")

        elif path == "/api/reset":
            sid = data.get("session_id")
            self._json(200, agent.reset(sid))
            self._finish(t0, path, 200)

        elif path == "/api/simfail":
            # 演示/测试钩子：注入模拟工具故障，用于第 3 章异常场景验证
            if os.environ.get("SIM_DEMO", "1") != "1":
                self._json(403, {"error": "demo hook disabled"})
            else:
                names = data.get("tools", [])
                tools.set_fail(names)
                self._json(200, {"fail": names})
            self._finish(t0, path, 200)

        else:
            self._json(404, {"error": "not found"})
            self._finish(t0, path, 404)

    def _finish(self, t0: float, path: str, code: int, note: str = "") -> None:
        if path.startswith("/api/"):
            _log(self.command, path, code, (time.perf_counter() - t0) * 1000, note)


def serve(port: int = 8000, host: str = "127.0.0.1") -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"复诊协同智能体已启动： http://{host}:{port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    serve(a.port, a.host)