"""把别的软件识别过的扫描页摆平：上游只收水平的字，斜一点的整行都不成段。

扫描时纸没放正，识别软件就把隐藏文字也写成斜的。先连底图把整页转正，再把剩下一点点
斜度的行摆成水平。只动「大图盖住页面、文字看不见」的页，看得见的字不会移位。
"""

from __future__ import annotations

import math
import re
import zlib
from pathlib import Path

import pymupdf

from .pdf import has_hidden_layer

# 不到这个角度不动底图，只摆平文字
PAGE_MIN = 0.3
# 斜过这个角度的不当成没放正：可能是竖排、印章或手写批注
LIMIT = 5.0

_NUMBER = rb"[-+]?(?:\d+\.?\d*|\.\d+)"
_STEP = re.compile(
    rb"(?<![\w./])(?:(?P<stack>[qQ])(?!\w)|"
    + rb"\s+".join([rb"(" + _NUMBER + rb")"] * 6)
    + rb"\s+(?P<name>cm|Tm)\b)",
    re.S,
)
# 指令之外的几种内容：字符串、十六进制串、注释、内联图片。里面可能碰巧有像指令的字，要整段跳过
# 「<<」「>>」是字典的括号，不是十六进制串
# 指令前后可以是空白，也可以直接是分隔符；前面是「/」时是名字的一部分
_BEFORE, _AFTER = rb"(?:^|(?<=[\s\])>}]))", rb"(?=[\s\[\]()<>{}/%]|$)"
_LITERAL = rb"\(|(?<!<)<(?!<)|%"
_OPAQUE = re.compile(_LITERAL + rb"|" + _BEFORE + rb"BI" + _AFTER)
_PAREN = re.compile(rb"\\.|[()]", re.S)
_LINE_END = re.compile(rb"[\r\n]")
# ID 后面恰好跟一个空白，数据从它之后开始
_IMAGE_DATA = re.compile(_LITERAL + rb"|" + _BEFORE + rb"ID[\x00\t\n\f\r ]")
_IMAGE_END = re.compile(rb"\s*EI" + _AFTER)
_IMAGE_TOKEN = re.compile(rb"/[^\s/\[\]()<>{}%]*|[-+]?\d+|true|false|\[|\]")
_COMPONENTS = {
    b"/G": 1, b"/DeviceGray": 1, b"/CalGray": 1,
    b"/RGB": 3, b"/DeviceRGB": 3, b"/CalRGB": 3,
    b"/CMYK": 4, b"/DeviceCMYK": 4,
    b"/I": 1, b"/Indexed": 1,
}


def _image_format(params: bytes) -> int | bytes | None:
    """返回未压缩图片的字节数，或最外层过滤器的名字。"""
    tokens, values, i = _IMAGE_TOKEN.findall(params), {}, 0
    while i + 1 < len(tokens):
        key, value = tokens[i], tokens[i + 1]
        i += 2
        if value == b"[":
            # 数组只认第一个元素：索引色写成 [/I /RGB 255 <…>]
            value = tokens[i] if i < len(tokens) else b"]"
            while i < len(tokens) and tokens[i] != b"]":
                i += 1
            i += 1
        values[key] = value

    def get(short: bytes, full: bytes) -> bytes | None:
        return values.get(short, values.get(full))

    if (codec := get(b"/F", b"/Filter")) is not None:
        return codec
    if get(b"/IM", b"/ImageMask") == b"true":
        components, bits = 1, b"1"
    else:
        components = _COMPONENTS.get(get(b"/CS", b"/ColorSpace"))
        bits = get(b"/BPC", b"/BitsPerComponent")
    width, height = get(b"/W", b"/Width"), get(b"/H", b"/Height")
    if components is None or not all(v and v.isdigit() for v in (width, height, bits)):
        return None
    return int(height) * -(-int(width) * components * int(bits) // 8)


def _payload_end(data: bytes, begin: int, fmt: int | bytes | None) -> int | None:
    if isinstance(fmt, int):
        return begin + fmt
    if fmt in (b"/AHx", b"/ASCIIHexDecode", b"/A85", b"/ASCII85Decode"):
        marker = b">" if fmt in (b"/AHx", b"/ASCIIHexDecode") else b"~>"
        pos = data.find(marker, begin)
        return None if pos < 0 else pos + len(marker)
    if fmt not in (b"/Fl", b"/FlateDecode"):
        return None
    # 压缩字节里也可能出现 EI。按块验证到校验和，不保留像素，解压超过 32 MiB 就放弃改写。
    decoder = zlib.decompressobj()
    pos, total = begin, 0
    try:
        while pos < len(data):
            chunk = data[pos : pos + 65536]
            total += len(decoder.decompress(chunk, 65536))
            if total > 32 * 1024 * 1024:
                return None
            if decoder.eof:
                return pos + len(chunk) - len(decoder.unused_data)
            consumed = len(chunk) - len(decoder.unconsumed_tail)
            if not consumed:
                return None
            pos += consumed
    except zlib.error:
        return None
    return None


def _opaque_end(data: bytes, at: int) -> int | None:
    """返回非指令内容的终点。图片边界不明时返回 None，区别于恰好在流末结束。"""
    kind = data[at : at + 1]
    if kind == b"(":
        # 字符串里成对的括号不用转义，可以套好几层，正则数不了层数
        depth = 0
        for m in _PAREN.finditer(data, at):
            if m[0] == b"(":
                depth += 1
            elif m[0] == b")":
                depth -= 1
                if not depth:
                    return m.end()
        return len(data)
    if kind == b"<":
        end = data.find(b">", at)
        return len(data) if end < 0 else end + 1
    if kind == b"%":
        m = _LINE_END.search(data, at)
        return len(data) if m is None else m.start()
    # 内联图片的数据是任意字节，也可能碰巧有「 EI 」，能按参数算出长度就按长度跳。
    # 无法验证终点时保留流的剩余部分，不能让二进制数据进入指令替换。
    # 参数里的注释和字符串既不能冒充 ID，也不能让里面的参数名干扰长度计算。
    pos = at + 2
    params = []
    while start := _IMAGE_DATA.search(data, pos):
        params.append(data[pos : start.start()])
        if start[0].startswith(b"ID"):
            break
        pos = _opaque_end(data, start.start())
        if pos is None:
            return None
    else:
        return None
    fmt = _image_format(b" ".join(params))
    # ID 后面按规定是一个空白，有的软件写成 CRLF 两个字节：两种都试，后面接得上 EI 的才对
    begins = [start.end()]
    if data[start.end() - 1 : start.end() + 1] == b"\r\n":
        begins.append(start.end() + 1)
    for begin in begins:
        pos = _payload_end(data, begin, fmt)
        if pos is not None and (end := _IMAGE_END.match(data, pos)):
            return end.end()
    return None


def _lines(page: pymupdf.Page) -> list[tuple[float, int, pymupdf.Point, float]]:
    """每行：顺时针斜了多少度、字数、起点（PDF 坐标）、长度。"""
    back = ~page.transformation_matrix
    out = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip()]
            if spans:
                angle = math.degrees(math.atan2(line["dir"][1], line["dir"][0]))
                box = pymupdf.Rect(line["bbox"])
                start = pymupdf.Point(line["spans"][0]["origin"]) * back
                out.append((angle, sum(len(s["text"]) for s in spans), start, box.width))
    return out


def _skew(lines) -> float:
    """整页斜了多少：各行角度按字数取中位数，几个字的短行量不准，占不了主导。"""
    near = sorted((a, n) for a, n, *_ in lines if abs(a) <= LIMIT)
    half, seen = sum(n for _, n in near) / 2, 0
    for angle, n in near:
        seen += n
        if seen >= half:
            return angle
    return 0.0


def _level(streams: list[bytes], skew: float, lines) -> list[bytes]:
    """skew 是整页随后要转回来的角度。转完之后要水平，现在就得留着这么多斜度。

    斜度可能写在文字矩阵里，也可能写在外层的坐标变换里，所以沿途累计变换，按页面坐标判断。
    """
    target = math.radians(-skew)
    cos, sin = math.cos(target), math.sin(target)
    current, stack = pymupdf.Matrix(1, 1), []

    def fix(match: re.Match) -> bytes:
        nonlocal current
        if match["stack"] == b"q":
            stack.append(current)
        elif match["stack"] == b"Q":
            current = stack.pop() if stack else current
        elif match["name"]:
            own = pymupdf.Matrix(*map(float, match.groups()[1:7]))
            if match["name"] == b"cm":
                current = own * current
            elif abs(current.a * current.d - current.b * current.c) > 1e-9:
                return _fixed(own, current) or match[0]
        return match[0]

    def _fixed(own: pymupdf.Matrix, outer: pymupdf.Matrix) -> bytes | None:
        a, b, c, d, e, f = own * outer
        width, height, was = math.hypot(a, b), math.hypot(c, d), math.atan2(b, a)
        if not width or abs(math.degrees(was) + skew) > LIMIT or a * d - b * c <= 0:
            return None
        # 绕行的中点摆平，长行的两头才不会偏出去。对不上是哪一行的就绕起点
        here = pymupdf.Point(e, f)
        size = next((w for _, _, start, w in lines if abs(start - here) < 1), 0.0)
        e += size / 2 * (math.cos(was) - cos)
        f += size / 2 * (math.sin(was) - sin)
        flat = pymupdf.Matrix(width * cos, width * sin, -height * sin, height * cos, e, f)
        return b" ".join(b"%.8f" % v for v in flat * ~outer) + b" Tm"

    result = streams.copy()
    for i, data in enumerate(streams):
        parts, at = [], 0
        while m := _OPAQUE.search(data, at):
            start = m.start()
            parts.append(_STEP.sub(fix, data[at:start]))
            end = _opaque_end(data, start)
            if end is None:
                # 未读到的指令可能恢复或改变坐标系，后续流也不能再用当前矩阵。
                parts.append(data[start:])
                result[i] = b"".join(parts)
                return result
            parts.append(data[start:end])
            at = end
        parts.append(_STEP.sub(fix, data[at:]))
        result[i] = b"".join(parts)
    return result


def straighten(path: Path) -> dict[int, float]:
    """就地改写，返回动过的页（0 起算）和底图转掉的角度，只摆平了文字的页是 0。同一份输入每次结果都一样，两遍切段才对得上。"""
    changed = {}
    with pymupdf.open(path) as doc:
        for page in doc:
            lines = _lines(page)
            if not any(0 < abs(a) <= LIMIT for a, *_ in lines):
                continue
            if not has_hidden_layer(page, len("".join(page.get_text().split()))):
                continue
            skew = _skew(lines)
            if abs(skew) < PAGE_MIN:
                skew = 0.0
            xrefs = page.get_contents()
            old = [doc.xref_stream(xref) for xref in xrefs]
            for xref, before, after in zip(xrefs, old, _level(old, skew, lines), strict=True):
                if after != before:
                    doc.update_stream(xref, after)
            if skew:
                _turn(doc, page, skew)
            changed[page.number] = skew
        if changed:
            small = path.with_suffix(".level.pdf")
            doc.save(small, deflate=True)
    if changed:
        small.replace(path)
    return changed


def _turn(doc: pymupdf.Document, page: pymupdf.Page, degrees: float) -> None:
    """整页内容绕可见范围的中心逆时针转，抵消顺时针的歪斜。露出来的角是白的。"""
    middle = (page.rect.tl + page.rect.br) / 2 * ~page.transformation_matrix
    x, y = middle
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    matrix = (cos, sin, -sin, cos, x - cos * x + sin * y, y - sin * x - cos * y)
    head = b"q " + b" ".join(b"%.9f" % v for v in matrix) + b" cm\n"
    if not page.is_wrapped:
        page.wrap_contents()  # 内容流自己的 q、Q 不成对时，外面再包一层会乱
    streams = []
    for data in (head, b"\nQ\n"):
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, data)
        streams.append(xref)
    inside = " ".join(f"{x} 0 R" for x in (streams[0], *page.get_contents(), streams[1]))
    doc.xref_set_key(page.xref, "Contents", f"[{inside}]")
