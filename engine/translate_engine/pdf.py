"""不依赖版面模型的 PDF 操作：探测、分块、合并、取页。"""

from __future__ import annotations

import re
import time
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import pymupdf
from pymupdf import mupdf

from . import actualtext
from .model import EngineError

# 一页的可见文字少于这个数、同时有大图盖住页面，就当作扫描页。
SCAN_MAX_CHARS = 20
SCAN_MIN_IMAGE_AREA = 0.5
# 扫描页超过这个比例，整份按扫描件处理
SCAN_MIN_PAGES = 0.8
MAX_PAGES = 500

# 探查总时限 180 秒，读不出文字的提示只占其中 60 秒，给原有检查留出时间。
_UNREADABLE_SECONDS = 60
# 整页正文转曲通常几千条路径，工程图和地图可能几十万条，避免一次性构造全部路径对象。
_MAX_PATHS = 50_000

# 34 份样本各看前 40 页：缺映射的 Arial 一页有 617 个，零星图标不报。
# CMEX10 的括号、求和号每页也有 1 到 27 个，不能只靠数量排除数学符号。
_UNKNOWN = 0xFFFD
_MIN_UNMAPPED = 10
_MATH_FONT = re.compile(r"^(?:[A-Z]{6}\+)?(?:CMEX|CMSY|CMMI|MSAM|MSBM)", re.I)

# 同批样本里，转曲正文有 89 个、43 种，标志里的字有 104 个、92 种。
# 地图、箭头和小图标各不超过 9 个。还要看形状种数，以免误报整排相同的标记。
_MIN_OUTLINES = 20
_MIN_SHAPES = 10
_MIN_HEIGHT, _MAX_HEIGHT = 4, 40
_MIN_WIDTH, _MAX_ASPECT = 1, 1.6
_MIN_SEGMENTS = 6
_MIN_OVERLAP = 0.5
_MIN_HEIGHT_RATIO, _MAX_HEIGHT_RATIO = 0.4, 2.5
_MAX_GAP_HEIGHTS = 1
_MIN_ADVANCE = 0.3

# 文字处理软件导出时写进文件属性的名字：Word 各平台、Acrobat 的 Word 插件、WPS、LibreOffice。
# 单独一个 Word 是 macOS 版 Word 的写法，要整个相等，免得认进 WordPress 之类。
_WORD = re.compile(
    r"microsoft\W{0,3}(?:office\W{1,3})?word\b|pdfmaker\b.*\bfor word\b|^word$"
    r"|\bwps\s*(?:writer|文字)|^writer$",
    re.I,
)


def open_pdf(path: str | Path) -> pymupdf.Document:
    try:
        doc = pymupdf.open(str(path), filetype="pdf")
    except Exception as e:
        raise EngineError("corrupted", type(e).__name__) from None
    if doc.needs_pass:
        doc.close()
        raise EngineError("encrypted")
    n = doc.page_count
    if not 0 < n <= MAX_PAGES:
        doc.close()
        raise EngineError("too_large", f"共 {n} 页") if n else EngineError("corrupted", "没有页面")
    return doc


def derotation(page: pymupdf.Page) -> pymupdf.Matrix:
    """旋转后的显示坐标转回取字坐标。原矩阵的平移量可能没有乘 UserUnit。"""
    matrix = pymupdf.Matrix(page.derotation_matrix)
    matrix.e = matrix.f = 0
    bounds = page.rect * matrix
    matrix.e, matrix.f = -bounds.x0, -bounds.y0
    return matrix


def _is_page_sized(page: pymupdf.Page, box) -> bool:
    # 图片坐标没有随页面旋转，横长页旋转 90 度后不能用竖长的显示框裁它。
    bounds = page.rect * derotation(page)
    area = abs(bounds)
    return bool(area) and abs(pymupdf.Rect(box) & bounds) / area >= SCAN_MIN_IMAGE_AREA


def _is_scanned(page: pymupdf.Page, chars: int) -> bool:
    if chars >= SCAN_MAX_CHARS:
        return False
    return any(_is_page_sized(page, i["bbox"]) for i in page.get_image_info())


class _ImageClips(mupdf.FzDevice2):
    """按绘制顺序取每张图生效的裁剪框。复杂路径可能有洞，不能只取它的外框。"""

    def __init__(self):
        super().__init__()
        self.clips = []
        # 轴对齐裁剪由设备的 scissor 处理。另存每层斜矩形和图片蒙版，None 表示裁剪形状未知。
        self.stack = [((), None)]
        self.groups = [True]
        self.use_virtual_begin_group()
        self.use_virtual_end_group()
        self.use_virtual_fill_image()
        self.use_virtual_clip_path()
        self.use_virtual_clip_stroke_path()
        self.use_virtual_clip_text()
        self.use_virtual_clip_stroke_text()
        self.use_virtual_clip_image_mask()
        self.use_virtual_end_mask()
        self.use_virtual_pop_clip()

    def begin_group(self, ctx, area, colorspace, isolated, knockout, blendmode, alpha):
        # 组内图片自身不透明，也可能通过外层组与下方文字混合。
        self.groups.append(self.groups[-1] and blendmode == mupdf.FZ_BLEND_NORMAL and alpha == 1)

    def end_group(self, ctx):
        self.groups.pop()

    def clip_path(self, ctx, path, even_odd, ctm, scissor):
        checks, mask = self.stack[-1]
        if checks is not None and not mupdf.ll_fz_path_is_rect(path, ctm):
            # 旋转或斜切让矩形不再轴对齐。先在路径坐标中验证矩形，再把字符中心变换回去。
            bounds = mupdf.fz_rect()
            inverse = pymupdf.Matrix(ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f)
            if mupdf.ll_fz_path_is_rect_with_bounds(path, mupdf.fz_identity, bounds) and not inverse.invert():
                rect = pymupdf.Rect(bounds.x0, bounds.y0, bounds.x1, bounds.y1)
                checks = (*checks, (inverse, rect))
            else:
                checks = None
        self.stack.append((checks, mask))

    def clip_image_mask(self, ctx, image, ctm, scissor):
        # 整页扫描图常自带软蒙版。只放行紧接着使用同一蒙版的图片，外层复杂裁剪仍然有效。
        checks, mask = self.stack[-1]
        self.stack.append((checks if mask is None else None, image.this))

    def _unknown(self, *args):
        self.stack.append((None, None))

    clip_stroke_path = clip_text = clip_stroke_text = end_mask = _unknown

    def pop_clip(self, *args):
        if len(self.stack) > 1:
            self.stack.pop()

    def fill_image(self, ctx, image, ctm, alpha, params):
        checks, mask = self.stack[-1]
        if (checks is None or not self.groups[-1] or alpha < 1
                or (mask is not None and (not image.mask or image.mask.this != mask))):
            self.clips.append(None)
            return
        r = self.fz_device_current_scissor()
        self.clips.append((pymupdf.Rect(r.x0, r.y0, r.x1, r.y1), checks))


def _image_covers(page, images, big):
    info = page.get_image_info()
    # 缺少图片信息时无法确认小图是否透明，只保留整页扫描图的判断。
    if len(info) != len(images) or any("bbox" not in item for item in info):
        return [(n, *box, ()) for (n, box), large in zip(images, big) if large]

    # get_bboxlog 没有裁剪信息。让 MuPDF 用同一绘制顺序走一遍，不解码图片像素。
    # 直接按取字坐标绘制，让裁剪框和图片外框使用同一坐标系。
    transform = mupdf.FzMatrix(*derotation(page))
    device = _ImageClips()
    try:
        mupdf.fz_run_page(page.this, device, transform, mupdf.FzCookie())
    finally:
        mupdf.fz_close_device(device)
    if len(device.clips) != len(images):
        return []
    covers = []
    for (n, box), large, item, clip in zip(images, big, info, device.clips, strict=True):
        if clip is None or (not large and item.get("has-mask", False)):
            continue
        scissor, checks = clip
        visible = pymupdf.Rect(box) & scissor
        if visible.is_empty:
            continue
        # 旋转或斜切后的外接框含有空白角，把字符中心还原到图片的单位正方形再判断。
        matrix = pymupdf.Matrix(item["transform"])
        if not matrix.is_rectilinear:
            if matrix.invert():
                continue
            checks = (*checks, (matrix, pymupdf.Rect(0, 0, 1, 1)))
        covers.append((n, *visible, checks))
    return covers


def has_hidden_layer(page: pymupdf.Page, chars: int, *, bboxlog=None) -> bool:
    """大图盖住页面，文字都看不见：别的软件识别过的扫描页。

    看不见有两种做法：文字画成不可见，或者先写文字再用图盖住。按普通页排版的话，
    译文会直接叠在图里的原文上。

    压在图下面要同时看先后和位置：图在左右或上下另一半时，先写的字并没有被它盖住。
    要有一张大图才算扫描页；有没有被盖住则看后画的图，扫描页也可能是几张图拼起来的。
    带透明蒙版的小图（标志、印章）不算挡住，大图照旧都算。
    """
    if chars < SCAN_MAX_CHARS:
        return False
    if bboxlog is None:
        bboxlog = page.get_bboxlog()
    images = [(n, box) for n, (kind, box) in enumerate(bboxlog) if kind == "fill-image"]
    big = [_is_page_sized(page, box) for _, box in images]
    if not any(big):
        return False
    covers = _image_covers(page, images, big)
    # 字的坐标以裁剪框左上角为原点，不随旋转属性转动
    sx0, sy0, sx1, sy1 = page.rect * derotation(page)
    visible = 0
    for span in page.get_texttrace():
        if span["type"] == 3:
            continue
        # 先按整段文字的外框排除无交集的小图，避免每个字符重复遍历所有图片。
        left, top, right, bottom = span["bbox"]
        later = [
            (a, b, c, d, checks)
            for n, a, b, c, d, checks in reversed(covers)
            if n > span["seqno"] and a < right and b < bottom and c > left and d > top
        ]
        for c in span["chars"]:
            if chr(c[0]).isspace():
                continue
            x0, y0, x1, y1 = c[3]
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            # 裁剪框外的字本来就看不见
            if not (sx0 <= x < sx1 and sy0 <= y < sy1):
                continue
            if any(
                a <= x < b and c0 <= y < d
                and (not checks or all(pymupdf.Point(x, y) * inv in rect for inv, rect in checks))
                for a, c0, b, d, checks in later
            ):
                continue
            visible += 1
            if visible >= SCAN_MAX_CHARS:
                return False
    return True


def is_scanned_document(doc: pymupdf.Document) -> bool:
    scanned = sum(_is_scanned(p, len("".join(p.get_text().split()))) for p in doc)
    return scanned >= doc.page_count * SCAN_MIN_PAGES


def is_from_word(metadata: dict) -> bool:
    """只看文件属性里的创建软件，标题、作者不看：那是文件内容，也可能碰巧写着 Word。"""
    return any(_WORD.search((metadata.get(k) or "").strip()) for k in ("creator", "producer"))


def _is_math_font(name: str) -> bool:
    return bool(_MATH_FONT.match(name))


def _inside(box, bounds) -> bool:
    # 同隐藏层判断，按中心点看是否落在未旋转的裁剪框内。
    x0, y0, x1, y1 = box
    return bounds.x0 <= (x0 + x1) / 2 < bounds.x1 and bounds.y0 <= (y0 + y1) / 2 < bounds.y1


def _check_time(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise TimeoutError


def _has_unmapped(page, bounds, deadline) -> bool:
    # 默认取字会用字形编号顶替未知字，甚至可能碰巧是空白，不能拿 char_count 初筛。
    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    if page.get_text(flags=flags).count(chr(_UNKNOWN)) < _MIN_UNMAPPED:
        return False
    _check_time(deadline)
    count = 0
    for span in page.get_texttrace():
        _check_time(deadline)
        if span["type"] == 3 or span["opacity"] <= 0 or _is_math_font(span["font"]):
            continue
        for char in span["chars"]:
            # 只认替换字符，私用区里的图标不算。
            if char[0] == _UNKNOWN and _inside(char[3], bounds):
                count += 1
                if count >= _MIN_UNMAPPED:
                    return True
    return False


def _glyph_size(width, height) -> bool:
    return _MIN_HEIGHT <= height <= _MAX_HEIGHT and _MIN_WIDTH <= width <= _MAX_ASPECT * height


def _enough_in_rows(glyphs, deadline) -> bool:
    # 密集的重复标记即使全部成行也不够十种，直接跳过配对。
    if len(glyphs) < _MIN_OUTLINES or len({shape for _, shape in glyphs}) < _MIN_SHAPES:
        return False
    # 同一个字左右都可能有邻居。按下标去重，形状也只统计确实成行的字。
    glyphs.sort(key=lambda item: item[0].x0)
    lefts = [box.x0 for box, _ in glyphs]
    matched, shapes = set(), set()
    for i, (a, shape) in enumerate(glyphs):
        # 密集图形的配对可能耗尽整份预算，不能等到换页才停。
        _check_time(deadline)
        start = bisect_left(lefts, a.x0 + a.width * _MIN_ADVANCE, i + 1)
        # 下一个字可能更高，用允许的最大高度推算最远距离，不能在第一个矮字处停。
        limit = a.x1 + min(_MAX_HEIGHT, a.height * _MAX_HEIGHT_RATIO) * _MAX_GAP_HEIGHTS
        for j in range(start, len(glyphs)):
            b, other = glyphs[j]
            if b.x0 > limit:
                break
            if not _MIN_HEIGHT_RATIO <= b.height / a.height <= _MAX_HEIGHT_RATIO:
                continue
            if b.x0 - a.x1 > _MAX_GAP_HEIGHTS * max(a.height, b.height):
                continue
            overlap = min(a.y1, b.y1) - max(a.y0, b.y0)
            if overlap <= _MIN_OVERLAP * min(a.height, b.height):
                continue
            matched.update((i, j))
            shapes.update((shape, other))
            if len(matched) >= _MIN_OUTLINES and len(shapes) >= _MIN_SHAPES:
                return True
    return False


def _has_outlines(page, bboxlog, bounds, back, deadline) -> bool:
    # 只认逐字转曲。整行合成一条路径、特大号标题和只有几个字的转曲会漏掉。
    rotation = page.rotation
    sideways = rotation in (90, 270)
    count = 0
    for kind, box in bboxlog:
        if kind != "fill-path":
            continue
        width, height = box[2] - box[0], box[3] - box[1]
        if sideways:
            width, height = height, width
        if _glyph_size(width, height) and _inside(box, bounds):
            count += 1
            if count >= _MIN_OUTLINES:
                break
    else:
        return False

    # 只有外框足够多才取路径。用紧凑格式，避免为每段的控制点都构造对象。
    _check_time(deadline)
    display = ~back
    glyphs = []
    for path in page.get_cdrawings():
        _check_time(deadline)
        if path["type"] not in ("f", "fs") or path["fill_opacity"] <= 0:
            continue
        segments = len(path["items"])
        if segments < _MIN_SEGMENTS or not _inside(path["rect"], bounds):
            continue
        box = pymupdf.Rect(path["rect"])
        if rotation:
            box = box * display
        if _glyph_size(box.width, box.height):
            glyphs.append((box, (round(box.width, 1), round(box.height, 1), segments)))
    return _enough_in_rows(glyphs, deadline)


def _is_unreadable(page, bboxlog, deadline) -> bool:
    if bboxlog is None:
        bboxlog = page.get_bboxlog()
    if len(bboxlog) > _MAX_PATHS:
        paths = 0
        for kind, _ in bboxlog:
            if kind in ("fill-path", "stroke-path"):
                paths += 1
                if paths > _MAX_PATHS:
                    raise OverflowError

    _check_time(deadline)
    back = derotation(page)
    bounds = page.rect * back
    has_text = any(kind in ("fill-text", "stroke-text") for kind, _ in bboxlog)
    if has_text and _has_unmapped(page, bounds, deadline):
        return True
    _check_time(deadline)
    return _has_outlines(page, bboxlog, bounds, back, deadline)


def probe(path: str | Path) -> dict:
    """契约里 done.probe 的内容。"""
    with open_pdf(path) as doc:
        scanned = layered = total = 0
        unreadable: list[int] | None = []
        remaining = _UNREADABLE_SECONDS
        try:
            for page in doc:
                n = len("".join(page.get_text().split()))
                total += n
                if _is_scanned(page, n):
                    scanned += 1
                    continue
                # 字少时隐藏层检查不取外框，这时取外框的耗时和异常都只算在提示里。
                bboxlog = page.get_bboxlog() if n >= SCAN_MAX_CHARS else None
                if has_hidden_layer(page, n, bboxlog=bboxlog):
                    layered += 1
                    continue
                if unreadable is None:
                    continue
                try:
                    deadline = time.monotonic() + remaining
                    if _is_unreadable(page, bboxlog, deadline):
                        unreadable.append(page.number + 1)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        unreadable = None
                except Exception:
                    # 缺字段表示不知道，不能把部分页号或空列表当成整份的检查结果。
                    unreadable = None
        except Exception as e:
            raise EngineError("corrupted", type(e).__name__) from None
        p = doc.permissions
        result = {
            "page_count": doc.page_count,
            "encrypted": bool(doc.metadata.get("encryption")),
            "permissions": {
                "copy": bool(p & pymupdf.PDF_PERM_COPY),
                "modify": bool(p & pymupdf.PDF_PERM_MODIFY),
            },
            "scanned_pages": scanned,
            "layered_pages": layered,
            "char_count": total,
            "from_word": is_from_word(doc.metadata),
        }
        if unreadable is not None:
            result["unreadable_pages"] = unreadable
        return result


def chunk_ranges(page_count: int, chunk_pages: int) -> list[tuple[int, int]]:
    """按固定页数切块，返回 1 起算的闭区间。"""
    if chunk_pages < 1:
        raise ValueError("chunk_pages 必须大于 0")
    return [
        (a, min(a + chunk_pages - 1, page_count))
        for a in range(1, page_count + 1, chunk_pages)
    ]


def page_box(page: pymupdf.Page) -> tuple[float, float, float, float]:
    """可见范围，PDF 用户空间坐标（y 向上，不减原点，不按旋转转动）。"""
    c, top = page.cropbox, page.mediabox.y1
    return c.x0, top - c.y1, c.x1, top - c.y0


def _is_upright(page: pymupdf.Page) -> bool:
    """按旋转属性显示时文字是不是正的。没有文字的页按正的算。"""
    want = {90: (0, -1), 180: (-1, 0), 270: (0, 1)}[page.rotation]
    lines = Counter()
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block["lines"]:
            d = tuple(round(v) for v in line["dir"])
            lines[d] += sum(len(s["text"]) for s in line["spans"])
    return not lines or lines.most_common(1)[0][0] == want


def _rotate_box(box, rotation: int, media) -> tuple[float, float, float, float]:
    """原坐标换成摆正以后的坐标。"""
    x0, y0, x1, y1 = box
    sx, sy = media[0] + media[2], media[1] + media[3]
    return {
        90: (y0, sx - x1, y1, sx - x0),
        180: (sx - x1, sy - y1, sx - x0, sy - y0),
        270: (sy - y1, x0, sy - y0, x1),
    }[rotation]


class Turned(NamedTuple):
    """一页被摆正过：原来的旋转角度和页面框，用来把外框换算回去。"""

    rotation: int
    media: tuple[float, float, float, float]

    def back(self, box) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = self.media
        turned = self.media if self.rotation == 180 else (y0, x0, y1, x1)
        return _rotate_box(box, 360 - self.rotation, turned)


def _turn(doc: pymupdf.Document, n: int) -> Turned:
    page = doc[n]
    rotation, media, crop = page.rotation, tuple(page.mediabox), page_box(page)
    # remove_rotation 遇到裁剪框会算错位置，先去掉，摆正后再放回
    doc.xref_set_key(page.xref, "CropBox", "[{} {} {} {}]".format(*media))
    page = doc.reload_page(page)
    page.remove_rotation()
    box = _rotate_box(crop, rotation, media)
    doc.xref_set_key(page.xref, "CropBox", "[{} {} {} {}]".format(*box))
    return Turned(rotation, media)


def write_chunk(
    src: str | Path, first: int, last: int, out: str | Path, *, changes: dict[int, bytes] | None = None,
) -> dict[int, Turned]:
    """取出一块。切段会受同一文件里其他页影响，所以两遍都必须用这个函数得到的同一块。

    靠旋转属性才显示成正的页，上游会当成竖排而整页不翻，所以先摆正。返回摆正过的页（原页号）。
    """
    turned = {}
    with open_pdf(src) as doc, pymupdf.open() as part:
        if changes is None:
            changes = actualtext.prepare(doc)
        if changes:
            try:
                actualtext.apply(doc, changes)
            except Exception:
                # 改到一半失败时丢弃整个内存副本，不能让前几个字体的改动漏进块里。
                return write_chunk(src, first, last, out, changes={})
        part.insert_pdf(doc, from_page=first - 1, to_page=last - 1)
        for n in range(part.page_count):
            if part[n].rotation and _is_upright(part[n]):
                turned[first + n] = _turn(part, n)
        part.save(str(out))
    return turned


def make_dual(
    source: Path, translated: Path, out: Path, *, alternating: bool, translated_first: bool
) -> None:
    """原文和译文拼成双语 PDF。上游也能拼，但它不看裁剪框：左右会错开，裁掉的内容会露出来。"""
    with pymupdf.open(source) as a, pymupdf.open(translated) as b, pymupdf.open() as doc:
        order = (b, a) if translated_first else (a, b)
        for n in range(a.page_count):
            if alternating:
                for d in order:
                    doc.insert_pdf(d, from_page=n, to_page=n)
                continue
            sizes = [d[n].rect for d in order]
            page = doc.new_page(
                width=sum(r.width for r in sizes), height=max(r.height for r in sizes)
            )
            x = 0.0
            for d, r in zip(order, sizes, strict=True):
                # 空白页没有内容可放，show_pdf_page 会报错
                if d[n].get_contents():
                    page.show_pdf_page(pymupdf.Rect(x, 0, x + r.width, r.height), d, n)
                x += r.width
        doc.save(out, garbage=3, deflate=True)


def merge(
    parts: list[tuple[str | Path, list[int]]],
    out: str | Path,
    toc: list | None = None,
    metadata: dict | None = None,
) -> int:
    """按次序合并各块里选中的页（0 起算），返回总页数。"""
    with pymupdf.open() as doc:
        for path, pages in parts:
            with pymupdf.open(str(path)) as part:
                # 连续的页一次插入，保住页间链接，也比逐页快。
                start = prev = None
                for p in [*pages, None]:
                    if start is None:
                        start = prev = p
                    elif p is not None and p == prev + 1:
                        prev = p
                    else:
                        doc.insert_pdf(part, from_page=start, to_page=prev)
                        start = prev = p
        if toc:
            doc.set_toc(toc)
        if metadata:
            doc.set_metadata(metadata)
        n = doc.page_count
        # 每种字体都带一张几百 KB 的宽度表，多块之间还会重复：合并相同的流，对象也压缩
        doc.save(str(out), garbage=4, deflate=True, use_objstms=1)
        return n
