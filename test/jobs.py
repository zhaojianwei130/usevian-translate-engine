"""在进程内跑一个完整作业：和容器里一样的目录、一样的校验。"""

import hashlib
import json
import shutil

from translate_engine import ENGINE_VERSION, contract, worker

URL = "https://files.example.com/x"
PARSE = {
    "engine_version": ENGINE_VERSION,
    "lang_in": "en",
    "ocr_mode": "off",
    "chunk_pages": 20,
    "min_text_length": 1,
}
RENDER = {
    "lang_out": "zh-CN",
    "outputs": ["mono"],
    "dual_mode": "side_by_side",
    "translated_first": False,
    "font_family": "auto",
}


def describe(data):
    return {"url": URL, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def run_job(tmp, pdf, kind, parse=None, segments=None, items=None, **render):
    """返回 (结果, 产物目录)。items 是 {段编号: 译文}。"""
    d = tmp / kind
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    data = pdf.read_bytes()
    (d / "pdf").write_bytes(data)
    job = {
        "contract": 1,
        "job_id": "jb_test",
        "tenant_id": "tn_test",
        "kind": kind,
        "input": describe(data),
        "callback_url": "https://t.example.com/internal/engine/t/tn_test",
        "callback_token": "0" * 64,
        "timeout_ms": 600_000,
    }
    parse = PARSE | (parse or {})
    if kind == "extract":
        job |= {"parse": parse, "output_urls": {"segments": URL}}
    if kind == "render":
        r = RENDER | render
        digest = contract.extraction_digest(job["input"]["sha256"], parse)
        source = {s["id"]: s["source_sha256"] for s in segments["segments"]}
        translations = {
            "contract": 1,
            "extraction_digest": digest,
            "items": [
                {"id": i, "source_sha256": source.get(i, "0" * 64), "text": t}
                for i, t in (items or {}).items()
            ],
        }
        for name, value in (("segments", segments), ("translations", translations)):
            raw = json.dumps(value, ensure_ascii=False).encode()
            (d / name).write_bytes(raw)
            job[name] = describe(raw)
        job |= {
            "parse": parse,
            "render": r,
            "output_urls": {n: URL for n in [*r["outputs"], "layout"]},
        }
    (d / "job.json").write_text(json.dumps(job))
    return worker.run(d), d / "out"


def load(path):
    return json.loads(path.read_text("utf-8"))


def fake(segment, n):
    """每段一条不同的译文，长度与原文相当，占位符照抄。"""
    from translate_engine.contract import _TOKEN

    marks = "".join(m.group(0) for m in _TOKEN.finditer(segment["source"]))
    return f"第{n}条" + "译" * (len(segment["source"]) // 3) + marks
