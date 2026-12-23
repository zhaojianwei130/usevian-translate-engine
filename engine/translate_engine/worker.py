"""一个作业一个进程。目录里有 job.json 和输入文件，结果写进 result.json。"""

from __future__ import annotations

import hashlib
import json
import logging
import resource
import sys
import time
from pathlib import Path

from . import ENGINE_VERSION, contract
from .model import EngineError
from .server import _failed, _write

RETRYABLE = {"timeout", "internal"}


def _load(path: Path, name: str) -> dict:
    try:
        return json.loads(path.read_bytes())
    except ValueError:
        raise EngineError("invalid_job", f"{name} 不是 JSON") from None


def _verify(path: Path, spec: dict) -> None:
    data = path.read_bytes()
    if len(data) != spec["bytes"] or hashlib.sha256(data).hexdigest() != spec["sha256"]:
        raise EngineError("internal", "输入文件与作业里的摘要不同", True)


def run(d: Path) -> dict:
    job = _load(d / "job.json", "作业")
    contract.check_job(job)
    pdf, out = d / "pdf", d / "out"
    out.mkdir(exist_ok=True)
    _verify(pdf, job["input"])

    def progress(done: int, total: int) -> None:
        _write(d / "progress.json", {"done": done, "total": total})

    from . import pdf as pdf_tools

    if job["kind"] == "probe":
        return {"probe": pdf_tools.probe(pdf)}

    parse = job["parse"]
    digest = contract.extraction_digest(job["input"]["sha256"], parse)
    with pdf_tools.open_pdf(pdf) as doc:
        page_count = doc.page_count
        pages_info = [(pdf_tools.page_box(p), p.rotation) for p in doc]
        scanned = parse["ocr_mode"] == "off" and pdf_tools.is_scanned_document(doc)
    if scanned:
        raise EngineError("scanned")

    # 版面模型和上游在这里才加载，探测作业不必等
    if job["kind"] == "extract":
        from .extract import extract

        segments, regions, chunks, skews = extract(pdf, d, parse, progress)
        if len(segments) > contract.MAX_SEGMENTS:
            raise EngineError("too_large", f"共 {len(segments)} 段")
        contract.write_json(
            out / "segments.json",
            "segments",
            contract.segments_json(digest, segments, regions, chunks, pages_info, skews),
        )
        return {"files": {"segments": "segments.json"}}

    from .render import render

    for name in ("segments", "translations"):
        _verify(d / name, job[name])
    segments, chunks = contract.read_segments(_load(d / "segments", "段清单"), digest)
    if chunks != pdf_tools.chunk_ranges(page_count, parse["chunk_pages"]):
        raise EngineError("invalid_job", "段清单的分块与文件不符")
    items = contract.read_translations(_load(d / "translations", "译文"), digest, segments)
    r = job["render"]
    pages = r.get("pages") or list(range(1, page_count + 1))
    if pages[-1] > page_count:
        raise EngineError("invalid_job", "页号超过总页数")
    files, placed, formulas, shown = render(
        pdf, d, out, parse, segments, chunks, items, pages,
        {
            "lang_out": r["lang_out"],
            "outputs": r["outputs"],
            "alternating": r["dual_mode"] == "alternating",
            "translated_first": r["translated_first"],
            "font_family": {"auto": None, "serif": "serif", "sans": "sans-serif"}[r["font_family"]],
        },
        progress,
    )
    for name, path in files.items():
        if path.stat().st_size > contract.MAX_PDF_BYTES:
            raise EngineError("too_large", f"{name} 超过 100 MB")
    contract.write_json(
        out / "layout.json", "layout", contract.layout_json(digest, placed, formulas, shown)
    )
    return {"files": {**{n: p.name for n, p in files.items()}, "layout": "layout.json"}}


def _describe(path: Path) -> dict:
    data = path.read_bytes()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def main() -> None:
    d = Path(sys.argv[1])
    logging.disable(logging.CRITICAL)  # 上游日志里会带原文
    start = time.monotonic()
    try:
        result = {"state": "done", "engine_version": ENGINE_VERSION, **run(d)}
        if "files" in result:
            result["outputs"] = {k: _describe(d / "out" / v) for k, v in result["files"].items()}
    except EngineError as e:
        result = _failed(e.code, e.code in RETRYABLE, e.message)
    except MemoryError:
        result = _failed("internal", True, "内存不足")
    except BaseException as e:  # noqa: BLE001  任何意外都要给出结果；只写类型，异常文字里可能有原文
        result = _failed("internal", True, type(e).__name__)
    result["seconds"] = round(time.monotonic() - start, 1)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result["peak_mb"] = peak >> (20 if sys.platform == "darwin" else 10)
    _write(d / "result.json", result)


if __name__ == "__main__":
    main()
