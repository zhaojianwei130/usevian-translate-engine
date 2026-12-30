"""第二遍：按段编号放回译文并排版，随后逐个位置核对。"""

from __future__ import annotations

import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path

import numpy
import pymupdf

from . import actualtext, covers, level, upstream
from .contract import signature
from .extract import read_chunk
from .model import EngineError, OutputPage, Placed, Region, Segment
from .pdf import derotation, make_dual, merge, open_pdf, page_box, write_chunk

Progress = Callable[[int, int], None]

# 内容完全相同的批次可能被上游以任意次序交来，译文又各不相同时会放反。次序每次不同，重做几次多半能对上。
MAX_ATTEMPTS = 3


def _groups(segments: list[Segment]) -> list[list[tuple[str, str]]]:
    """还原上游的分组：接续段各成一组，其余按页。"""
    groups: dict[object, list[tuple[str, str]]] = defaultdict(list)
    for s in segments:
        # 占位符没配对的段上游也会交来，要占住位置；它不会有译文，所以原样返回
        if s.skip in (None, "placeholder_conflict"):
            groups[("flow", s.flow) if s.flow else ("page", s.page)].append((s.id, s.source))
    return list(groups.values())


def split_translations(
    segments: list[Segment], items: dict[str, str]
) -> tuple[dict[str, str], set[str]]:
    """分出能放进去的译文和占位符不相等的段。"""
    source = {s.id: s.source for s in segments}
    rejected = {
        i
        for i, text in items.items()
        if (sig := signature(text)) is None or sig != signature(source[i])
    }
    return {i: t for i, t in items.items() if i not in rejected}, rejected


def _same_segmentation(old: list[Segment], new: list[Segment]) -> bool:
    return [(s.id, s.source, s.skip) for s in old] == [(s.id, s.source, s.skip) for s in new]


def _place(result, segments, good, rejected, first) -> tuple[list[Placed], int]:
    """逐段读回排版后的文字，按契约 7.3 的表定状态。返回各段情况和放错的数量。"""
    before = {f"p{first + i}-{p.id}": p for i, pg in enumerate(result.pages("styles")) for p in pg}
    after = {
        f"p{first + i}-{p.id}": p for i, pg in enumerate(result.pages("typesetting")) for p in pg
    }
    placed: list[Placed] = []
    wrong = 0
    for s in segments:
        p = after.get(s.id)
        if p is None:
            raise EngineError("segmentation_drift", "排版后少了段")
        want = good.get(s.id)
        # 保留原文时，读回的文字没有占位符，与排版前同一位置的文字比
        kept = p.text == before[s.id].text and p.outcome != "Translated"
        text, status = s.source, "untranslated"
        if want is not None and p.text == upstream.shorten_leaders(want):
            text, status = want, "translated"
        elif kept and want == s.source:
            status = "translated"
        elif kept and (want is not None or s.id in rejected):
            status = "rejected"
        elif not kept and not (want is None and p.text == s.source):
            wrong += 1
        placed.append(Placed(s.id, s.page, p.bbox, p.scale or 1.0, p.overflow, status, text))
    return placed, wrong


# 公式里取不到字符时改看画出来的样子：原来画了东西的像素有这么多还在，才算保留
INK_KEPT = 0.8
INK_CONTRAST = 40
INK_DPI = 144
INK_PIXELS = 1_000_000


def _formulas(source: Path, output: Path, first: int, regions: list[Region]) -> list[Region]:
    """在输出的 PDF 里找独立公式：原来的位置上，原有的字符都还在，才算保留。

    公式是画出来的线条或图片时没有字符可比，空的字符集怎么减都是空，不能据此算保留。
    """
    found = []
    with pymupdf.open(source) as a, pymupdf.open(output) as b:
        for r in regions:
            if r.kind != "formula":
                continue
            pages = [doc[r.page - first] for doc in (a, b)]
            boxes = [_page_rect(page, r.bbox) + (-2, -2, 2, 2) for page in pages]
            chars = [
                Counter(re.sub(r"\s", "", page.get_text("text", clip=box)))
                for page, box in zip(pages, boxes, strict=True)
            ]
            if chars[0]:
                kept = not chars[0] - chars[1]
            else:
                was, now = (_ink(page, box) for page, box in zip(pages, boxes, strict=True))
                drawn = int(was.sum())
                kept = (
                    drawn > 0
                    and was.shape == now.shape
                    and int((was & now).sum()) >= drawn * INK_KEPT
                )
            if kept:
                found.append(r)
    return found


def _user_unit(page: pymupdf.Page) -> float:
    # 旋转页的两个变换矩阵都可能漏掉 UserUnit。显示宽度已缩放，裁剪框仍用原单位。
    width = page.cropbox.height if page.rotation in (90, 270) else page.cropbox.width
    return page.rect.width / width if width else 1.0


def _page_rect(page: pymupdf.Page, bbox) -> pymupdf.Rect:
    """PDF 用户空间的框换成取字用的坐标：以可见范围左上角为原点，y 向下，不随旋转属性转动。

    page.transformation_matrix 在转过的页上不带裁剪框的偏移，所以按可见范围自己算。
    """
    x0, _, _, top = page_box(page)
    a, b, c, d = bbox
    return pymupdf.Rect(a - x0, top - d, c - x0, top - b) * _user_unit(page)


def _ink(page: pymupdf.Page, box: pymupdf.Rect) -> numpy.ndarray:
    """框里画了东西的像素：与底色（最多的那种灰度）差得多的。浅色笔画、深色底都认得。

    box 和取字一样不随旋转属性转动，渲染的裁剪框却是转过的。大框降低分辨率，像素数不超过 INK_PIXELS。
    """
    clip = (box * ~derotation(page)).normalize() & page.rect
    # UserUnit 很大时连 1 DPI 也超预算。浮点缩放后再按实际像素边界检查，兼顾细长框和小数偏移。
    scale = min(INK_DPI / 72, (INK_PIXELS / max(abs(clip), 1)) ** 0.5)
    while True:
        matrix = pymupdf.Matrix(scale, scale)
        bounds = (clip * matrix).irect
        pixels = bounds.width * bounds.height
        if pixels <= INK_PIXELS:
            break
        scale *= 0.99 * (INK_PIXELS / pixels) ** 0.5
    pix = page.get_pixmap(clip=clip, matrix=matrix, colorspace=pymupdf.csGRAY, alpha=False)
    gray = numpy.frombuffer(pix.samples, numpy.uint8).reshape(pix.height, pix.stride)[:, : pix.width]
    background = int(numpy.bincount(gray.ravel(), minlength=256).argmax())
    return numpy.abs(gray.astype(numpy.int16) - background) > INK_CONTRAST


def render(
    pdf: Path,
    work: Path,
    out: Path,
    parse: dict,
    segments: list[Segment],
    chunks: list[tuple[int, int]],
    translations: dict[str, str],
    pages: list[int],
    opts: dict,
    on_progress: Progress | None = None,
) -> tuple[dict[str, Path], list[Placed], list[Region], list[OutputPage]]:
    """opts：lang_out、outputs、alternating、translated_first、font_family。"""
    good, rejected = split_translations(segments, translations)
    wanted = set(pages)
    parts: dict[str, list[tuple[Path, list[int]]]] = {n: [] for n in opts["outputs"]}
    placed: list[Placed] = []
    formulas: list[Region] = []
    shown: list[OutputPage] = []
    todo = [(n, a, b) for n, (a, b) in enumerate(chunks) if wanted & set(range(a, b + 1))]
    total, done = sum(b - a + 1 for _, a, b in todo), 0
    with open_pdf(pdf) as doc:
        changes = actualtext.prepare(doc)
    for n, first, last in todo:
        mine = [s for s in segments if s.chunk == n]
        groups, plan = _groups(mine), None
        for attempt in range(MAX_ATTEMPTS):
            d = work / f"render-{n}-{attempt}"
            d.mkdir(parents=True)
            part = d / "part.pdf"
            write_chunk(pdf, first, last, part, changes=changes)
            if parse["ocr_mode"] == "on":
                level.straighten(part)
            result = upstream.run_chunk(
                part,
                d,
                parse["lang_in"],
                opts["lang_out"],
                min_text_length=parse["min_text_length"],
                ocr_mode=parse["ocr_mode"],
                groups=groups,
                translations=good,
                font_family=opts["font_family"],
                plan=plan,
            )
            again, regions = read_chunk(result, n, first)
            if not _same_segmentation(mine, again):
                raise EngineError("segmentation_drift", f"第 {n} 块切段与清单不同")
            wrong = result.translator.unknown
            if not wrong:
                items, wrong = _place(result, mine, good, rejected, first)
            if not wrong:
                break
            # 切段没变，只是有几批认错了位置。这时全部批次都见过了，算出各在哪里再排一次
            plan = upstream.plan_batches(groups, result.translator.batches)
            if plan is None and result.translator.unknown:
                raise EngineError("segmentation_drift", f"第 {n} 块切段与清单不同")
            shutil.rmtree(d)
        else:
            raise EngineError("segmentation_drift", f"{wrong} 段译文位置不符")
        if parse["ocr_mode"] == "on":
            covers.tighten(
                result.mono, part, [[p.bbox for p in page] for page in result.pages("styles")]
            )
        # 永远处理整块，只在这里取出需要的页
        keep = [p - first for p in range(first, last + 1) if p in wanted]
        formulas += [r for r in _formulas(part, result.mono, first, regions) if r.page in wanted]
        with pymupdf.open(result.mono) as doc:
            shown += [OutputPage(first + p, page_box(doc[p]), doc[p].rotation) for p in keep]
        for name in opts["outputs"]:
            kept = work / f"{name}-{n}.pdf"
            if name == "dual":
                # 双语版的原文页要保留原文件的字体和复制行为，仍按原流程摆正。
                if changes:
                    part = d / "original.pdf"
                    write_chunk(pdf, first, last, part, changes={})
                    if parse["ocr_mode"] == "on":
                        level.straighten(part)
                make_dual(
                    part,
                    result.mono,
                    kept,
                    alternating=opts["alternating"],
                    translated_first=opts["translated_first"],
                )
            else:
                shutil.copyfile(result.mono, kept)
            each = _pages_each(name, opts)
            parts[name].append((kept, [p * each + i for p in keep for i in range(each)]))
        shutil.rmtree(d)
        placed += [p for p in items if p.page in wanted]
        done += last - first + 1
        if on_progress:
            on_progress(done, total)
    with open_pdf(pdf) as doc:
        toc = _toc(doc.get_toc(simple=True), pages)
        meta = doc.metadata
    files: dict[str, Path] = {}
    for name, items in parts.items():
        each = _pages_each(name, opts)
        files[name] = out / f"{name}.pdf"
        merge(
            items,
            files[name],
            [[level, title, (p - 1) * each + 1] for level, title, p in toc],
            {k: meta.get(k) for k in ("title", "author", "subject", "keywords")},
        )
        for path, _ in items:
            path.unlink()
    return files, placed, formulas, shown


def _pages_each(name: str, opts: dict) -> int:
    """原文一页在这份输出里占几页。"""
    return 2 if name == "dual" and opts["alternating"] else 1


def _toc(toc: list, pages: list[int]) -> list:
    """只留输出页里的目录项，页码换成输出后的页码，层级从 1 起不跳级。"""
    at = {p: n for n, p in enumerate(pages, 1)}
    out: list = []
    for level, title, page in toc:
        if page in at:
            out.append([min(level, out[-1][0] + 1 if out else 1), title, at[page]])
    return out
