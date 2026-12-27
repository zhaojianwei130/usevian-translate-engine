"""容器里的作业服务。只和宿主 Worker 通信，自己不访问网络。

    GET    /health
    PUT    /jobs/{id}/input/{name}   name 为 pdf、segments、translations，请求体是原始字节
    POST   /jobs/{id}                请求体是作业 JSON；开始执行
    GET    /jobs/{id}                状态、进度、结果
    GET    /jobs/{id}/output/{name}  产物
    DELETE /jobs/{id}                停止并删除全部文件

一个容器同一时间只做一个作业。每个作业在独立进程里跑：原生代码崩溃或超时不会带走服务，内存也随进程归还。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ENGINE_VERSION

INPUTS = {"pdf": 60 << 20, "segments": 200 << 20, "translations": 200 << 20}
OUTPUTS = {"segments", "mono", "dual", "layout"}
MAX_JOB_BYTES = 64 << 10
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


class Jobs:
    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.Lock()
        self.current: str | None = None
        self.process: subprocess.Popen | None = None
        self.deadline = 0.0
        self.timer: threading.Timer | None = None
        self.stopping = False
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)

    def dir(self, job: str) -> Path:
        return self.root / job

    def busy(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def claim(self, job: str) -> bool:
        """占住容器。上一个作业没删掉之前不接新的，避免两个客户的文件同时在盘上。"""
        with self.lock:
            if self.stopping or (self.current not in (None, job)):
                return False
            self.current = job
            self.dir(job).mkdir(exist_ok=True)
            return True

    def start(self, job: str, body: dict, deadline_ms: int | None = None) -> str | None:
        with self.lock:
            if self.current != job or self.process is not None:
                return "conflict"
            d = self.dir(job)
            (d / "job.json").write_text(json.dumps(body), "utf-8")
            seconds = body.get("timeout_ms", 900_000) / 1000
            # 不改作业正文的契约下限。跨进程传绝对时间，收到后用单调时钟计时。
            if deadline_ms is not None:
                seconds = min(seconds, (deadline_ms - time.time_ns() // 1_000_000) / 1000)
                if seconds <= 0:
                    return "timeout"
            self.deadline = time.monotonic() + seconds
            self.process = subprocess.Popen(
                [sys.executable, "-m", "translate_engine.worker", str(d)],
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            # 宿主不来查询（比如卡在发结果回调）时也要到点停下，不能靠查询顺带检查时限
            delay = max(0.0, self.deadline - time.monotonic())
            self.timer = threading.Timer(delay, self._expire, (self.process,))
            self.timer.daemon = True
            self.timer.start()
            return None

    def _expire(self, process: subprocess.Popen) -> None:
        with self.lock:
            if self.process is process and self.busy():
                self._timeout()

    def _timeout(self) -> None:
        self._kill()
        _write(self.dir(self.current) / "result.json", _failed("timeout", True))

    def _kill(self) -> None:
        # 作业提前结束时别让旧定时器一直等到原定截止时间。
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.busy():
            os.killpg(self.process.pid, signal.SIGKILL)
        if self.process:
            self.process.wait()

    def state(self, job: str) -> dict | None:
        with self.lock:
            if self.current != job:
                return None
            d = self.dir(job)
            if self.process is None:
                return {"state": "waiting"}
            if self.busy():
                if time.monotonic() < self.deadline:
                    return {"state": "running", **_read(d / "progress.json", {})}
                self._timeout()
            result = _read(d / "result.json", None)
            if result is None:  # 进程被系统杀掉或原生代码崩溃，来不及写结果
                code = self.process.returncode
                result = _failed("internal", True, f"进程退出 {code}")
            return result

    def delete(self, job: str) -> bool:
        with self.lock:
            if self.current != job:
                return False
            self._kill()
            shutil.rmtree(self.dir(job), ignore_errors=True)
            self.current = self.process = None
            return True

    def stop(self) -> None:
        with self.lock:
            self.stopping = True
            running = self.busy()
            self._kill()
            if running:
                _write(self.dir(self.current) / "result.json", _failed("internal", True, "容器停止"))


def _failed(code: str, retryable: bool, message: str = "") -> dict:
    return {"state": "failed", "code": code, "retryable": retryable, "message": message}


def _read(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, value) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), "utf-8")
    tmp.replace(path)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    jobs: Jobs

    def log_message(self, *args):
        """不记访问日志：路径里有作业编号，量大且没有用。"""

    def _json(self, status: int, value) -> None:
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        # 出错时请求体可能没读完，不能复用连接
        if status >= 400:
            self.send_header("connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _route(self) -> list[str] | None:
        parts = self.path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] == "jobs" and _JOB_ID.fullmatch(parts[1]):
            return parts[1:]
        return None

    def _length(self) -> int:
        try:
            return int(self.headers.get("content-length", ""))
        except ValueError:
            return -1

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"engine_version": ENGINE_VERSION, "job": self.jobs.current})
        r = self._route()
        if r and len(r) == 1:
            s = self.jobs.state(r[0])
            return self._json(200, s) if s else self._json(404, {"error": "not_found"})
        if r and len(r) == 3 and r[1] == "output" and r[2] in OUTPUTS:
            s = self.jobs.state(r[0]) or {}
            name = s.get("files", {}).get(r[2]) if s.get("state") == "done" else None
            if name:
                return self._file(self.jobs.dir(r[0]) / "out" / name)
        return self._json(404, {"error": "not_found"})

    def _file(self, path: Path) -> None:
        with path.open("rb") as f:
            self.send_response(200)
            kind = "application/pdf" if path.suffix == ".pdf" else "application/json"
            self.send_header("content-type", kind)
            self.send_header("content-length", str(path.stat().st_size))
            self.end_headers()
            shutil.copyfileobj(f, self.wfile, 1 << 20)

    def do_PUT(self):
        r = self._route()
        if not (r and len(r) == 3 and r[1] == "input" and r[2] in INPUTS):
            return self._json(404, {"error": "not_found"})
        n = self._length()
        if n < 0:
            return self._json(411, {"error": "length_required"})
        if n > INPUTS[r[2]]:
            return self._json(413, {"error": "too_large"})
        if not self.jobs.claim(r[0]) or self.jobs.process is not None:
            return self._json(409, {"error": "busy"})
        with (self.jobs.dir(r[0]) / r[2]).open("wb") as f:
            left = n
            while left:
                data = self.rfile.read(min(left, 1 << 20))
                if not data:
                    return self._json(400, {"error": "truncated"})
                f.write(data)
                left -= len(data)
        return self._json(200, {"bytes": n})

    def do_POST(self):
        r = self._route()
        if not (r and len(r) == 1):
            return self._json(404, {"error": "not_found"})
        n = self._length()
        if not 0 < n <= MAX_JOB_BYTES:
            return self._json(413 if n > 0 else 411, {"error": "bad_length"})
        try:
            body = json.loads(self.rfile.read(n))
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self._json(400, {"error": "bad_json"})
        deadline = self.headers.get("x-job-deadline-ms")
        if deadline is not None and not re.fullmatch(r"[0-9]{1,16}", deadline):
            return self._json(400, {"error": "bad_deadline"})
        if error := self.jobs.start(r[0], body, int(deadline) if deadline else None):
            return self._json(408 if error == "timeout" else 409, {"error": error})
        return self._json(202, {"state": "running"})

    def do_DELETE(self):
        r = self._route()
        if r and len(r) == 1 and self.jobs.delete(r[0]):
            return self._json(200, {})
        return self._json(404, {"error": "not_found"})


def main() -> None:
    root = Path(os.environ.get("ENGINE_WORK", "/tmp/translate-engine"))
    Handler.jobs = Jobs(root)
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler)

    def stop(*_):
        # 先结束作业并写下「可重试」，留几秒让宿主取走状态，再退出
        Handler.jobs.stop()
        threading.Timer(5, server.shutdown).start()

    signal.signal(signal.SIGTERM, stop)
    server.serve_forever()


if __name__ == "__main__":
    main()
