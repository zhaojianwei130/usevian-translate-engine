"""作业服务。用假的作业进程，不加载版面模型。"""

import http.client
import json
import sys
import textwrap
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from translate_engine import server as srv

FAKE = """
import json, os, sys, time
d = sys.argv[1]
job = json.load(open(d + "/job.json"))
if job.get("crash"): os.abort()
if job.get("sleep"): time.sleep(job["sleep"])
os.makedirs(d + "/out", exist_ok=True)
data = open(d + "/pdf", "rb").read()
open(d + "/out/mono.pdf", "wb").write(data[::-1])
json.dump({"state": "done", "files": {"mono": "mono.pdf"}}, open(d + "/result.json", "w"))
"""


@pytest.fixture
def call(tmp_path, monkeypatch):
    script = tmp_path / "fake.py"
    script.write_text(textwrap.dedent(FAKE))
    real = srv.subprocess.Popen
    monkeypatch.setattr(
        srv.subprocess, "Popen", lambda a, **k: real([sys.executable, str(script), a[-1]], **k)
    )
    handler = type("H", (srv.Handler,), {"jobs": srv.Jobs(tmp_path / "work")})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def send(method, path, body=None, headers=None):
        c = http.client.HTTPConnection(*server.server_address, timeout=30)
        c.request(method, path, json.dumps(body) if isinstance(body, dict) else body, headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        kind = r.getheader("content-type")
        return r.status, json.loads(data) if "json" in kind else data

    send.jobs = handler.jobs
    yield send
    handler.jobs.stop()
    server.shutdown()


def wait(call, job, limit=60):
    end = time.time() + limit
    while time.time() < end:
        s = call("GET", f"/jobs/{job}")[1]
        if s["state"] in ("done", "failed"):
            return s
        time.sleep(0.05)
    raise AssertionError("作业没有结束")


def test_完整流程_删除后不留文件(call, tmp_path):
    assert call("PUT", "/jobs/a/input/pdf", b"abc") == (200, {"bytes": 3})
    assert call("POST", "/jobs/a", {"kind": "render"})[0] == 202
    assert wait(call, "a")["state"] == "done"
    assert call("GET", "/jobs/a/output/mono") == (200, b"cba")
    assert call("GET", "/jobs/a/output/dual")[0] == 404
    assert call("DELETE", "/jobs/a")[0] == 200
    assert list((tmp_path / "work").iterdir()) == []


def test_一次只做一个作业_删掉后才接下一个(call):
    call("PUT", "/jobs/a/input/pdf", b"abc")
    assert call("PUT", "/jobs/b/input/pdf", b"x")[0] == 409
    assert call("GET", "/jobs/b")[0] == 404
    call("DELETE", "/jobs/a")
    assert call("PUT", "/jobs/b/input/pdf", b"x")[0] == 200


def test_超时停止作业并可重试(call):
    call("PUT", "/jobs/a/input/pdf", b"abc")
    call("POST", "/jobs/a", {"sleep": 60, "timeout_ms": 100})
    s = wait(call, "a")
    assert (s["code"], s["retryable"]) == ("timeout", True)
    assert not call.jobs.busy()


def test_没人查询也到点停止作业(call, tmp_path):
    # 宿主卡在发结果回调时不会来查询，作业进程不能因此一直跑下去
    call("PUT", "/jobs/a/input/pdf", b"abc")
    call("POST", "/jobs/a", {"sleep": 60, "timeout_ms": 200})
    # 不能用 GET 查：那会顺带检查时限。直接等结果文件；定时器先杀进程再写，进程停了文件未必已在
    path = tmp_path / "work" / "a" / "result.json"
    end = time.time() + 10
    while not path.exists() and time.time() < end:
        time.sleep(0.05)
    assert not call.jobs.busy()
    result = json.loads(path.read_text("utf-8"))
    assert (result["code"], result["retryable"]) == ("timeout", True)


def test_剩余时间短于契约下限时容器也能自己停(call):
    call("PUT", "/jobs/a/input/pdf", b"abc")
    headers = {"x-job-deadline-ms": str(int(time.time() * 1000) + 500)}
    assert call("POST", "/jobs/a", {"sleep": 60, "timeout_ms": 60_000}, headers)[0] == 202
    assert call.jobs.deadline <= time.monotonic() + 1
    call.jobs.process.wait(timeout=10)
    assert call("GET", "/jobs/a")[1]["code"] == "timeout"


def test_请求送到容器时已经超时就不启动进程(call):
    call("PUT", "/jobs/a/input/pdf", b"abc")
    assert call("POST", "/jobs/a", {"timeout_ms": 60_000}, {"x-job-deadline-ms": "1"})[0] == 408
    assert call.jobs.process is None


def test_删除作业后定时线程也要退出(call, monkeypatch):
    timers = []
    real = threading.Timer

    def timer(*args, **kwargs):
        timers.append(real(*args, **kwargs))
        return timers[-1]

    monkeypatch.setattr(srv.threading, "Timer", timer)
    call("PUT", "/jobs/a/input/pdf", b"abc")
    call("POST", "/jobs/a", {"sleep": 60})
    call("DELETE", "/jobs/a")
    timers[0].join(timeout=1)
    assert not timers[0].is_alive()


def test_作业进程崩溃不影响服务(call):
    call("PUT", "/jobs/a/input/pdf", b"abc")
    call("POST", "/jobs/a", {"crash": True})
    s = wait(call, "a")
    assert (s["code"], s["retryable"]) == ("internal", True)
    assert call("GET", "/health")[0] == 200


def test_收到停止信号后写下可重试失败_不再接新作业(call):
    call("PUT", "/jobs/a/input/pdf", b"abc")
    call("POST", "/jobs/a", {"sleep": 60})
    call.jobs.stop()
    assert call("GET", "/jobs/a")[1]["retryable"] is True
    call("DELETE", "/jobs/a")
    assert call("PUT", "/jobs/b/input/pdf", b"x")[0] == 409


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("PUT", "/jobs/../input/pdf", 404),
        ("PUT", "/jobs/a/input/other", 404),
        ("GET", "/jobs/a/output/..%2fjob.json", 404),
        ("POST", "/other", 404),
        ("DELETE", "/jobs/none", 404),
    ],
)
def test_不认识的路径(call, method, path, status):
    assert call(method, path, b"x")[0] == status


def test_超过大小直接拒绝(call, monkeypatch):
    monkeypatch.setitem(srv.INPUTS, "pdf", 2)
    assert call("PUT", "/jobs/a/input/pdf", b"abc")[0] == 413
