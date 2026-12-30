"""第一遍：把一份 PDF 变成段清单。"""

from __future__ import annotations

import re
import shutil
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from . import actualtext, level, upstream
from .contract import MAX_JSON_BYTES, MAX_SEGMENTS, clean, signature
from .model import EngineError, Region, Segment
from .pdf import chunk_ranges, open_pdf, write_chunk

Progress = Callable[[int, int], None]
# segments.schema.json 的 objects 数量上限与段数分别计算。
MAX_OBJECTS = 50_000


def _skip_reason(p: upstream.RawParagraph) -> str:
    if p.vertical:
        return "vertical"
    if not any(c.isalpha() for c in p.text):
        return "no_words"
    return "other"


def read_chunk(
    result: upstream.RunResult, chunk: int, first_page: int
) -> tuple[list[Segment], list[Region]]:
    """把上游的结果变成段。两遍都用它，回填时据此核对切段没有变。order、flow 只在本块内有效。"""
    pages = result.pages("styles")
    tracked, orders, missed = upstream.match_tracked(pages, result.tracked())
    if missed:
        # 有段交去翻译却找不到位置，继续下去译文会放错地方
        raise EngineError("internal", f"{missed} 段对不上位置")
    segments: list[Segment] = []
    for i, page in enumerate(pages):
        for k in orders[i]:
            p = page[k]
            item, flow = tracked.get((i, k), (None, None))
            source = clean(item["input"] if item else p.text)
            if not re.sub(r"\s", "", source):
                continue
            skip = None if item else _skip_reason(p)
            if skip is None and signature(source) is None:
                skip = "placeholder_conflict"
            number = first_page + i
            segments.append(
                Segment(
                    id=f"p{number}-{p.id}",
                    page=number,
                    order=len(segments) + 1,
                    chunk=chunk,
                    kind=upstream.kind_of(p.role),
                    bbox=p.bbox,
                    source=source,
                    flow=flow,
                    skip=skip,
                )
            )
    # 接续的另一半没有文字、不翻译时，组里只剩一段，它就不接着谁：契约要求一组至少两段
    members = Counter(s.flow for s in segments)
    for s in segments:
        if members[s.flow] < 2:
            s.flow = None
    regions = [
        Region(first_page + i, kind, box)
        for i, page in enumerate(result.regions())
        for kind, box in page
    ]
    return segments, regions


def extract(
    pdf: Path, work: Path, parse: dict, on_progress: Progress | None = None
) -> tuple[list[Segment], list[Region], list[tuple[int, int]], dict[int, float]]:
    """最后一项是底图转正过的页（1 起算）原来顺时针歪了多少度。"""
    with open_pdf(pdf) as doc:
        total = doc.page_count
        changes = actualtext.prepare(doc)
    chunks = chunk_ranges(total, parse["chunk_pages"])
    segments: list[Segment] = []
    regions: list[Region] = []
    skews: dict[int, float] = {}
    flows = source_bytes = 0
    for n, (first, last) in enumerate(chunks):
        d = work / f"extract-{n}"
        d.mkdir(parents=True)
        part = d / "part.pdf"
        turned = write_chunk(pdf, first, last, part, changes=changes)
        if parse["ocr_mode"] == "on":
            skews |= {first + i: v for i, v in level.straighten(part).items() if v}
        result = upstream.run_chunk(
            part,
            d,
            parse["lang_in"],
            # 目标语言不影响切段（引擎验证报告 E1），第一遍固定用一个
            "en" if parse["lang_in"].startswith("zh") else "zh-CN",
            min_text_length=parse["min_text_length"],
            ocr_mode=parse["ocr_mode"],
        )
        mine, areas = read_chunk(result, n, first)
        shutil.rmtree(d)  # 上游产物已经读完，清单超限提前退出时也要清掉
        # 超出清单的硬上限就停，避免先做坐标换算再把整块加入累计结果。
        if len(segments) + len(mine) > MAX_SEGMENTS:
            raise EngineError("too_large", f"超过 {MAX_SEGMENTS} 段")
        if len(regions) + len(areas) > MAX_OBJECTS:
            raise EngineError("too_large", f"超过 {MAX_OBJECTS} 个对象")
        # UTF-8 原文字节数是最终 JSON 大小的下界，转义和其它字段仍由写文件时精确检查。
        for segment in mine:
            source_bytes += len(segment.source.encode("utf-8"))
            if source_bytes > MAX_JSON_BYTES:
                raise EngineError("too_large", "段清单超过 16 MiB")
        for item in [*mine, *areas]:
            if item.page in turned:
                item.bbox = turned[item.page].back(item.bbox)
        for s in mine:
            s.order += len(segments)
            s.flow = s.flow and s.flow + flows
        flows = max([flows, *(s.flow for s in mine if s.flow)])
        segments += mine
        regions += areas
        if on_progress:
            on_progress(last, total)
    return segments, regions, chunks, skews
