"""扫描模式里盖住原文的底色块：缩到真正要盖的地方。

上游排版时把每段的框扩到能用的整块空白，再按扩大后的框画底色。扫描件的线条、印章、
签名都在底图里，会被一起盖掉。这里改成只盖原文的框，和译文实际占的行。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

import pymupdf

from .model import Box

# 上游画的底色块：一层 q…Q，先设同色的填充和描边，里面只有矩形
_BLOCK = re.compile(
    rb"(?P<head>q [\d.]+(?: [\d.]+){0,3} (?:g|rg|k) [\d.]+(?: [\d.]+){0,3} (?:G|RG|K)\n)"
    rb"(?P<rects>(?:-?[\d.]+ -?[\d.]+ [\d.]+ [\d.]+ re f\n)+)(?P<tail>Q)"
)
# 原文的框有这么多落在色块里，就是这块要盖的。色块的坐标取过整，不会正好包住
INSIDE = 0.9
# 识别框、字形边缘都不精确，多盖一点
PAD = 1.5


def _lines(page: pymupdf.Page) -> list[pymupdf.Rect]:
    """各行文字占的地方，PDF 坐标。按字号算高度：字体自带的上下界有的高出一截，有的短一截。"""
    back = ~page.transformation_matrix
    out = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block["lines"]:
            box = pymupdf.EMPTY_RECT()
            for s in line["spans"]:
                if s["text"].strip():
                    y, size = s["origin"][1], s["size"]
                    box |= pymupdf.Rect(s["bbox"][0], y - size * 0.9, s["bbox"][2], y + size * 0.25)
            if not box.is_empty:
                out.append((box * back).normalize())
    return out


def _middle(box: pymupdf.Rect) -> pymupdf.Point:
    return (box.tl + box.br) / 2


def _rows(boxes: list[pymupdf.Rect]) -> list[pymupdf.Rect]:
    """逐字排的译文每个字都是单独一行，同一行的合成一块。

    隔得远的不合：同一行左右两段字中间可能是印章、签名或表格线，合成一块会把它们盖掉。
    字与字之间的空隙不会超过一个字高。
    """
    rows: list[pymupdf.Rect] = []
    for r in sorted(boxes, key=lambda r: (-r.y1, r.x0)):
        last = rows[-1] if rows else None
        if (
            last
            and abs(last.y0 - r.y0) < 1
            and abs(last.y1 - r.y1) < 1
            # 按上下排序，左右谁先谁后不定，两个方向的空隙都要算
            and max(r.x0 - last.x1, last.x0 - r.x1) <= max(last.height, r.height)
        ):
            rows[-1] = last | r
        else:
            rows.append(r)
    return rows


def tighten(pdf: Path, source: Path, pages: Sequence[Sequence[Box]]) -> int:
    """就地改写 pdf。source 是排版前的文件，pages 逐页给各段原文的框，返回改了几块。

    找不到原文的色块不动：宁可多盖，不能让原文露出来。
    """
    changed = 0
    with pymupdf.open(pdf) as doc, pymupdf.open(source) as origin:
        for page, old_page, boxes in zip(doc, origin, pages, strict=True):
            lines = None
            for xref in page.get_contents():
                data = doc.xref_stream(xref)
                if not _BLOCK.search(data):
                    continue
                if lines is None:
                    lines, was = _lines(page), _lines(old_page)

                def shrink(match: re.Match, lines=lines, was=was, boxes=boxes) -> bytes:
                    nonlocal changed
                    rects = []
                    for row in match["rects"].splitlines(keepends=True):
                        x, y, w, h = map(float, row.split()[:4])
                        cover = pymupdf.Rect(x, y, x + w, y + h)
                        own = [
                            old
                            for old in map(pymupdf.Rect, boxes)
                            if abs(old) and abs(old & cover) >= abs(old) * INSIDE
                        ]
                        if not own:
                            rects.append(row)
                            continue
                        changed += 1
                        # 大字的底边会超出段的框，所以原文的各行也按字号盖一遍
                        inside = [r for r in lines if _middle(r) in cover]
                        inside += [r for r in was if any(_middle(r) in b for b in own)]
                        for r in [*own, *_rows(inside)]:
                            r = r + (-PAD, -PAD, PAD, PAD)
                            rects.append(
                                b"%.3f %.3f %.3f %.3f re f\n" % (r.x0, r.y0, r.width, r.height)
                            )
                    return match["head"] + b"".join(rects) + match["tail"]

                doc.update_stream(xref, _BLOCK.sub(shrink, data))
        if changed:
            small = pdf.with_suffix(".covers.pdf")
            doc.save(small, deflate=True)
    if changed:
        small.replace(pdf)
    return changed
