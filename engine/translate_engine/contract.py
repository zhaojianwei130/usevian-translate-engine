"""作业契约 v1（schema/CONTRACT.md）的读写与核对。"""

from __future__ import annotations

import hashlib
import json
import re
from functools import cache
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from . import ENGINE_VERSION
from .model import EngineError, OutputPage, Placed, Region, Segment

MAX_SEGMENTS = 50_000
MAX_JSON_BYTES = 16 << 20
MAX_PDF_BYTES = 100_000_000

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schema"
_TOKEN = re.compile(r"\{v(0|[1-9][0-9]{0,4})\}|<style id='(0|[1-9][0-9]{0,4})'>|</style>")


@cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text("utf-8"))
    return Draft202012Validator(schema)


def check(name: str, value) -> None:
    error = next(_validator(name).iter_errors(value), None)
    if error is not None:
        # 只写路径：校验库的说明里带有原值，可能是原文
        where = "/".join(str(p) for p in error.absolute_path)
        raise EngineError("invalid_job", f"{name} 不合契约：{where or '顶层'}")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean(text: str) -> str:
    """落单的代理项换成 U+FFFD，否则无法编码成 UTF-8。"""
    return re.sub("[\ud800-\udfff]", "\ufffd", text)


def signature(text: str) -> list[str] | None:
    """占位符记号（第 6.2 节）。样式没有配对时为 None。"""
    out: list[str] = []
    stack: list[str] = []
    for m in _TOKEN.finditer(text):
        formula, style = m.groups()
        if formula is not None:
            out.append(f"v{formula}")
        elif style is not None:
            out.append(f"s{style}<{stack[-1] if stack else 'root'}")
            stack.append(style)
        elif not stack:
            return None
        else:
            stack.pop()
    return None if stack else sorted(out)


def extraction_digest(input_sha256: str, parse: dict) -> str:
    return sha256(
        "usevian-translate/extraction/v1\n"
        f"input_sha256={input_sha256}\n"
        f"engine_version={parse['engine_version']}\n"
        f"lang_in={parse['lang_in']}\n"
        f"ocr_mode={parse['ocr_mode']}\n"
        f"chunk_pages={parse['chunk_pages']}\n"
        f"min_text_length={parse['min_text_length']}\n"
    )


def _box(box) -> list[float]:
    x0, y0, x1, y1 = box
    return [round(v, 2) for v in (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))]


def _regions(regions: list[Region]) -> list[dict]:
    return [{"page": r.page, "kind": r.kind, "bbox": _box(r.bbox)} for r in regions]


def segments_json(digest, segments: list[Segment], regions, chunks, pages, skews) -> dict:
    return {
        "contract": 1,
        "extraction_digest": digest,
        "page_count": chunks[-1][1],
        "chunks": [
            {"index": i, "first_page": a, "last_page": b} for i, (a, b) in enumerate(chunks)
        ],
        "pages": [
            {"page": n, "box": _box(box), "rotation": rotation}
            | ({"skew": round(skews[n], 2)} if n in skews else {})
            for n, (box, rotation) in enumerate(pages, 1)
        ],
        "segments": [
            {
                "id": s.id,
                "page": s.page,
                "order": s.order,
                "flow": s.flow,
                "kind": s.kind,
                "bbox": _box(s.bbox),
                "source": s.source,
                "source_sha256": sha256(s.source),
                "skip": s.skip,
            }
            for s in segments
        ],
        "objects": _regions(regions),
    }


def read_segments(data: dict, digest: str) -> tuple[list[Segment], list[tuple[int, int]]]:
    check("segments", data)
    if data["extraction_digest"] != digest:
        raise EngineError("invalid_job", "段清单的解析摘要不符")
    if [p["page"] for p in data["pages"]] != list(range(1, data["page_count"] + 1)) or any(
        x0 >= x1 or y0 >= y1 for x0, y0, x1, y1 in (p["box"] for p in data["pages"])
    ):
        raise EngineError("invalid_job", "段清单的页面信息不对")
    # 块号由次序决定。页范围由 worker 按页数核对，块号要在这里查：重号、倒序时页范围仍可能对得上
    if [c["index"] for c in data["chunks"]] != list(range(len(data["chunks"]))):
        raise EngineError("invalid_job", "段清单的块号不对")
    chunks = [(c["first_page"], c["last_page"]) for c in data["chunks"]]
    chunk_of = {p: n for n, (a, b) in enumerate(chunks) for p in range(a, b + 1)}
    segments: list[Segment] = []
    for n, s in enumerate(data["segments"], 1):
        if s["order"] != n or s["page"] not in chunk_of or not s["id"].startswith(f"p{s['page']}-"):
            raise EngineError("invalid_job", f"段清单第 {n} 项的次序或页号不对")
        if clean(s["source"]) != s["source"] or sha256(s["source"]) != s["source_sha256"]:
            raise EngineError("invalid_job", f"段清单第 {n} 项的原文摘要不对")
        paired = signature(s["source"]) is not None
        if s["skip"] == "placeholder_conflict" if paired else s["skip"] is None:
            raise EngineError("invalid_job", f"段清单第 {n} 项的 skip 与占位符不符")
        segments.append(
            Segment(
                s["id"], s["page"], s["order"], chunk_of[s["page"]], s["kind"],
                tuple(s["bbox"]), s["source"], s["flow"], s["skip"],
            )
        )
    if len({s.id for s in segments}) != len(segments):
        raise EngineError("invalid_job", "段编号重复")
    if any(a.page > b.page for a, b in pairwise(segments)):
        raise EngineError("invalid_job", "段清单的页号倒退")
    flows: dict[int, list[int]] = {}
    for s in segments:
        if s.flow is not None:
            flows.setdefault(s.flow, []).append(s.chunk)
    if any(len(c) < 2 or len(set(c)) > 1 for c in flows.values()):
        raise EngineError("invalid_job", "接续段不足两段或跨了块")
    for item in [*data["segments"], *data["objects"]]:
        x0, y0, x1, y1 = item["bbox"]
        if x0 > x1 or y0 > y1 or item["page"] not in chunk_of:
            raise EngineError("invalid_job", "段清单的外框或页号不对")
    return segments, chunks


def read_translations(data: dict, digest: str, segments: list[Segment]) -> dict[str, str]:
    check("translations", data)
    if data["extraction_digest"] != digest:
        raise EngineError("invalid_job", "译文的解析摘要不符")
    by_id = {s.id: s for s in segments}
    out: dict[str, str] = {}
    for n, item in enumerate(data["items"], 1):
        s = by_id.get(item["id"])
        if s is None or s.skip or item["id"] in out or item["source_sha256"] != sha256(s.source):
            raise EngineError("invalid_job", f"第 {n} 条译文与段清单不符")
        if clean(item["text"]) != item["text"]:
            raise EngineError("invalid_job", f"第 {n} 条译文有落单的代理项")
        out[s.id] = item["text"]
    return out


def layout_json(
    digest: str, placed: list[Placed], formulas: list[Region], pages: list[OutputPage]
) -> dict:
    return {
        "contract": 1,
        "extraction_digest": digest,
        "items": [
            {
                "id": p.id,
                "bbox": _box(p.bbox),
                "font_scale": round(p.font_scale, 4),
                "overflow": p.overflow,
                "status": p.status,
                "placed_sha256": sha256(p.text),
            }
            for p in placed
        ],
        "objects": _regions(formulas),
        "pages": [
            {"page": p.page, "box": _box(p.box), "rotation": p.rotation} for p in pages
        ],
    }


def write_json(path: Path, name: str, value: dict) -> None:
    check_output(name, value)
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_JSON_BYTES:
        raise EngineError("too_large", f"{name} 超过 16 MiB")
    path.write_bytes(data)


def check_output(name: str, value: dict) -> None:
    """自己的产物不合契约是引擎的错，不能报成作业的错。"""
    try:
        check(name, value)
    except EngineError as e:
        raise EngineError("internal", e.message, True) from None


def check_job(job: dict) -> None:
    check("job", job)
    if urlsplit(job["callback_url"]).path != f"/internal/engine/t/{job['tenant_id']}":
        raise EngineError("invalid_job", "回调地址与空间不符")
    if job["kind"] != "probe" and job["parse"]["engine_version"] != ENGINE_VERSION:
        raise EngineError("engine_mismatch", "引擎版本不同，需要重新解析")
    if job["kind"] == "render":
        pages = job["render"].get("pages")
        if pages is not None and pages != sorted(set(pages)):
            raise EngineError("invalid_job", "页号没有升序")
        if set(job["output_urls"]) != {*job["render"]["outputs"], "layout"}:
            raise EngineError("invalid_job", "上传地址与要求的产物不对应")
