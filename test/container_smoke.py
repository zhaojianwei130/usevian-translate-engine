"""在断网的容器里走一遍三种作业：

    docker run -d --name engine --network none usevian-translate-engine
    docker exec -i engine python - < test/container_smoke.py [容器里的其他 PDF …]
"""

import hashlib
import http.client
import json
import socket
import sys
import time
from pathlib import Path

URL = "https://files.example.com/x"
PDFS = Path("/app/schema/vectors/pdf")


def call(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", 8080, timeout=60)
    c.request(method, path, body)
    r = c.getresponse()
    data = r.read()
    c.close()
    assert r.status < 300, (method, path, r.status, data[:300])
    return json.loads(data) if "json" in (r.getheader("content-type") or "") else data


def describe(data):
    return {"url": URL, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def run(job_id, kind, files, **rest):
    job = {
        "contract": 1,
        "job_id": job_id,
        "tenant_id": "tn_test",
        "kind": kind,
        "input": describe(files["pdf"]),
        "callback_url": "https://t.example.com/internal/engine/t/tn_test",
        "callback_token": "0" * 64,
        "timeout_ms": 900_000,
        **{k: describe(v) for k, v in files.items() if k != "pdf"},
        **rest,
    }
    for name, data in files.items():
        call("PUT", f"/jobs/{job_id}/input/{name}", data)
    start = time.monotonic()
    call("POST", f"/jobs/{job_id}", json.dumps(job))
    while (state := call("GET", f"/jobs/{job_id}"))["state"] == "running":
        time.sleep(0.2)
    assert state["state"] == "done", state
    print(f"  {kind}: {time.monotonic() - start:.1f} 秒，内存峰值 {state.get('peak_mb')} MB")
    out = {n: call("GET", f"/jobs/{job_id}/output/{n}") for n in state.get("outputs", {})}
    call("DELETE", f"/jobs/{job_id}")
    return state, out


def main(paths):
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=3).close()
        sys.exit("容器能联网，应当用 --network none 启动")
    except OSError:
        pass
    while True:
        try:
            health = call("GET", "/health")
            break
        except OSError:
            time.sleep(0.2)
    print(health)
    for path in paths:
        pdf = path.read_bytes()
        print(path.name)
        state, _ = run("j1", "probe", {"pdf": pdf})
        parse = {
            "engine_version": state["engine_version"],
            "lang_in": "en",
            "ocr_mode": "off",
            "chunk_pages": 20,
            "min_text_length": 1,
        }
        _, out = run("j2", "extract", {"pdf": pdf}, parse=parse, output_urls={"segments": URL})
        segments = out["segments"] if isinstance(out["segments"], dict) else json.loads(out["segments"])
        items = [
            {"id": s["id"], "source_sha256": s["source_sha256"], "text": s["source"] + "。"}
            for s in segments["segments"]
            if not s["skip"]
        ]
        translations = {
            "contract": 1,
            "extraction_digest": segments["extraction_digest"],
            "items": items,
        }
        files = {
            "pdf": pdf,
            "segments": json.dumps(segments, ensure_ascii=False).encode(),
            "translations": json.dumps(translations, ensure_ascii=False).encode(),
        }
        _, out = run(
            "j3",
            "render",
            files,
            parse=parse,
            render={
                "lang_out": "zh-CN",
                "outputs": ["mono", "dual"],
                "dual_mode": "side_by_side",
                "translated_first": False,
                "font_family": "auto",
            },
            output_urls={"mono": URL, "dual": URL, "layout": URL},
        )
        layout = out["layout"] if isinstance(out["layout"], dict) else json.loads(out["layout"])
        done = sum(i["status"] == "translated" for i in layout["items"])
        assert done == len(items) and out["mono"][:5] == out["dual"][:5] == b"%PDF-"
        print(f"  {done} 段全部放对")


main([Path(p) for p in sys.argv[1:]] or [PDFS / "basic.pdf", PDFS / "cross-page.pdf"])
