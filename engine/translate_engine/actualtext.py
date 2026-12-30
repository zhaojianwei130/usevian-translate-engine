"""只用单字标注纠正工作副本的 ToUnicode，不重画文字。"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field

import pymupdf
from pymupdf import mupdf as mu

# 整份共享预算，重复调用同一个 Form 也计费。超限不能使用半份证据，否则可能漏掉反例。
_STREAM = 8 << 20
_TOTAL = 32 << 20
_DEPTH = 32
_MAX_CODES = 65536


@dataclass
class _Budget:
    remaining: int = _TOTAL
    refs: int = 20_000
    # 实测 500 页、每页 1500 字、5% 标注约 402 万词元。留出换行、切字体和映射表的余量。
    tokens: int = 5_000_000
    buffer: mu.uchar_array = field(default_factory=lambda: mu.uchar_array(65536))

    def visit(self):
        self.refs -= 1
        if self.refs < 0:
            raise ValueError

    def read(self, ref):
        self.visit()
        if not ref.pdf_is_stream():
            raise ValueError
        # xref_stream 会先解压完整个流，事后量长度挡不住压缩炸弹。
        stream = ref.pdf_open_stream()
        data = bytearray()
        while True:
            size = mu.fz_read(stream, self.buffer.cast(), 65536)
            self.remaining -= size
            if self.remaining < 0 or len(data) + size > _STREAM or stream.m_internal.error:
                raise ValueError
            if not size:
                return bytes(data)
            data.extend(mu.raw_to_python_bytes(self.buffer.cast(), size))


# 括号串要数嵌套层数。名字、注释和字符串里的 BDC、Tj 都不能当成操作符。
_TOKEN = re.compile(rb"[\s\0]*+(%[^\r\n]*|<<|>>|<[^>]*>|/?[^\s\0/()<>\[\]{}%]+|.)", re.S)
# Skia 常把未标注的汉字逐个定位。只在词元边界尝试，遇到换字体、标注或其他指令就停。
# 每批最多 128 个字，限制正则的工作空间。十六进制串里不会有 Tj，可以据此精确计费。
_PLAIN_RUN = re.compile(
    rb"(?:[-+]?\d{1,12}(?:\.\d{1,12})?\s++[-+]?\d{1,12}(?:\.\d{1,12})?\s++"
    rb"Td\s*+<[a-fA-F0-9]{4}>\s*+Tj(?=[\s\0/()<>\[\]{}%]|$)\s*+){1,128}"
)
_ESCAPE = re.compile(rb"\\([0-7]{1,3}|\r\n|.)|\r\n?", re.S)
_ESCAPES = {
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"b": b"\b",
    b"f": b"\f",
    b"\r": b"",
    b"\n": b"",
    b"\r\n": b"",
}


def _tokens(data, budget, spans=None):
    from .level import _opaque_end

    pos = 0
    while pos < len(data):
        match = _TOKEN.match(data, pos)
        if not match:  # 尾部只剩空白
            break
        start, pos = match.span(1)
        token = match[1]
        if token.startswith(b"%"):
            continue
        # spans 是当前仍未闭合的 ActualText 栈，外层标注跨 Form 时也要逐字统计。
        if spans is not None and not spans and token[0] in b"+-.0123456789":
            run = _PLAIN_RUN.match(data, start)
            if run:
                pos = run.end()
                budget.tokens -= 5 * data.count(b"Tj", start, pos)
                if budget.tokens < 0:
                    raise ValueError
                continue
        budget.tokens -= 1
        if budget.tokens < 0:
            raise ValueError
        if token == b"(":
            pos = _opaque_end(data, start)
            if not data.endswith(b")", start, pos):
                raise ValueError
            token = data[start:pos]
        elif token == b"BI":
            # 图片数据可以碰巧是整段合法指令，只有能验证边界时才继续。
            pos = _opaque_end(data, start)
            if pos is None:
                raise ValueError
            continue
        if len(token) > 65536:
            raise ValueError
        if token.startswith(b"/") and b"#" in token:
            token = re.sub(rb"#([a-fA-F0-9]{2})", lambda m: bytes([int(m[1], 16)]), token)
        yield token, start, pos


def _unescape(match):
    value = match[1]
    if value is None:
        return b"\n"
    if value[:1] in b"01234567":
        return bytes([int(value, 8) & 255])
    return _ESCAPES.get(value, value)


def _string(token):
    if token.startswith(b"("):
        return _ESCAPE.sub(_unescape, token[1:-1])
    if token.startswith(b"<") and token.endswith(b">"):
        digits = b"".join(token[1:-1].split())
        return bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode("ascii"))
    raise ValueError


def _one(text):
    # 软连字符和零宽控制符属于 Cf，孤立变体选择符、组合记号也不代表一个可见的字。
    return len(text) == 1 and text != "\ufffd" and unicodedata.category(text)[0] not in "CMZ"


def _actual(pdf, resources, prop):
    if isinstance(prop, dict):
        value = prop.get(b"/ActualText")
        if value is None:
            return None
    else:
        obj = _resource(resources, "Properties", prop).pdf_dict_gets("ActualText")
        if obj.pdf_is_null():
            return None
        if not obj.pdf_is_string() or obj.pdf_to_str_len() > 7:
            return ""
        # 直接取字符串遇到内嵌零会被截断，先取 PDF 串，再跟内联属性走相同的解码。
        buf = pymupdf.JM_object_to_buffer(obj.pdf_resolve_indirect(), 1, 1)
        value = mu.fz_buffer_extract(buf)
    raw = _string(value)
    if len(raw) > 7:
        return ""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    if len(raw) != 1:
        return ""
    # 无 BOM 用 PDFDocEncoding，不能按系统编码猜。
    return pymupdf.JM_pdf_obj_from_str(pdf, "<%02x>" % raw[0]).pdf_to_text_string()


def _resource(resources, kind, key):
    if not key.startswith(b"/"):
        raise ValueError
    return resources.pdf_dict_gets(kind).pdf_dict_gets(key[1:].decode("ascii"))


def _font(font):
    """在选字体时取一次对象号和编码宽度，避免每个标注都跨语言查询资源字典。"""
    ref = font.pdf_to_num()
    subtype = font.pdf_dict_gets("Subtype").pdf_to_name()
    if subtype in ("Type1", "MMType1", "TrueType", "Type3"):
        return ref, 1, False
    if subtype == "Type0":
        encoding = font.pdf_dict_gets("Encoding").pdf_to_name()
        if re.fullmatch(r"(Identity|Uni(GB|CNS|JIS|KS)-(UCS2|UTF16))-[HV]", encoding):
            return ref, 2, "UTF16" in encoding
    # 其他可变长编码的两个字节也可能画两个字形。
    return None


@dataclass
class _Span:
    text: str
    codes: set[tuple[int, bytes]] = field(default_factory=set)
    count: int = 0


class _Scan:
    def __init__(self, doc):
        self.pdf = pymupdf._as_pdf_document(doc)
        self.budget = _Budget()
        self.votes = defaultdict(dict)
        self.spans = []
        self.count = 0

    def show(self, font, strings):
        if not self.spans:
            return
        ref, width, utf16 = font or (0, 0, False)
        for token in strings:
            if not token.startswith((b"(", b"<")):
                continue
            data = _string(token)
            if not data:
                continue
            # UTF-16 的代理对占四字节，不把其中任一半当作单字编码。
            if utf16 and any(0xD8 <= c <= 0xDF for c in data[::2]):
                raise ValueError
            if not ref or len(data) % width:
                for span in self.spans:
                    span.count += 2
                continue
            self.count += len(data) // width * len(self.spans)
            if self.count > _MAX_CODES:
                raise ValueError
            for span in self.spans:
                span.count += len(data) // width
                span.codes.update((ref, data[i : i + width]) for i in range(0, len(data), width))

    def end(self, span):
        if span is None:
            return
        self.spans.pop()
        value = span.text if span.count == 1 and _one(span.text) else None
        for font, code in span.codes:
            votes = self.votes[font]
            # 一个反例就否决整个字形，包括另一块里的标注。
            votes[code] = value if votes.get(code, value) == value else None

    def parse(self, data, resources, font=None, depth=0):
        args, stack, marks, groups = [], [], [], []
        for token, _, _ in _tokens(data, self.budget, self.spans):
            if token in (b"<<", b"["):
                if len(groups) >= _DEPTH:
                    raise ValueError
                groups.append((token, args))
                args = []
                continue
            if token in (b">>", b"]"):
                opening, outer = groups.pop()
                if (opening, token) == (b"<<", b">>"):
                    if len(args) % 2:
                        raise ValueError
                    outer.append(dict(zip(args[::2], args[1::2])))
                elif (opening, token) == (b"[", b"]"):
                    outer.append(args)
                else:
                    raise ValueError
                args = outer
                continue
            if len(args) > 65536:
                raise ValueError
            if groups or token[:1] in b"/(<+-.0123456789" or token in (b"true", b"false", b"null"):
                args.append(token)
                continue
            if token == b"q":
                stack.append(font)
            elif token == b"Q":
                font = stack.pop()
            elif token == b"Tf":
                font = _font(_resource(resources, "Font", args[-2]))
            elif token == b"gs":
                fonts = _resource(resources, "ExtGState", args[-1]).pdf_dict_gets("Font")
                if fonts.pdf_is_array():
                    font = _font(fonts.pdf_array_get(0))
            elif token in (b"BDC", b"BMC"):
                text = _actual(self.pdf, resources, args[-1]) if token == b"BDC" else None
                span = _Span(text) if text is not None else None
                marks.append(span)
                if span is not None:
                    self.spans.append(span)
            elif token == b"EMC":
                self.end(marks.pop())
            elif token in (b"Tj", b"'", b'"', b"TJ"):
                self.show(font, args[-1] if token == b"TJ" else [args[-1]])
            elif token == b"Do":
                obj = _resource(resources, "XObject", args[-1])
                if obj.pdf_dict_gets("Subtype").pdf_to_name() == "Form":
                    if depth >= _DEPTH:
                        raise ValueError
                    local = obj.pdf_dict_gets("Resources")
                    self.parse(
                        self.budget.read(obj),
                        local if local.pdf_is_dict() else resources,
                        font,
                        depth + 1,
                    )
            if max(len(marks), len(stack), len(self.spans)) > _DEPTH:
                raise ValueError
            args = []
        if marks or groups or stack or args:
            raise ValueError

    def possible(self, data, resources, depth=0):
        if b"BDC" in data:
            if b"ActualText" in data or b"#" in data:
                return True
            # 结构标签和图层也用 BDC。属性表里确实有替代文本才值得逐条解析。
            props = resources.pdf_dict_gets("Properties")
            for i in range(props.pdf_dict_len()):
                self.budget.visit()
                if not props.pdf_dict_get_val(i).pdf_dict_gets("ActualText").pdf_is_null():
                    return True
        if b"Do" not in data:
            return False
        objects = resources.pdf_dict_gets("XObject")
        for i in range(objects.pdf_dict_len()):
            self.budget.visit()
            obj = objects.pdf_dict_get_val(i)
            if obj.pdf_dict_gets("Subtype").pdf_to_name() != "Form":
                continue
            if depth >= _DEPTH:
                raise ValueError
            local = obj.pdf_dict_gets("Resources")
            if self.possible(
                self.budget.read(obj), local if local.pdf_is_dict() else resources, depth + 1
            ):
                return True
        return False

    def collect(self, pages):
        for i in range(pages):
            page = mu.pdf_lookup_page_obj(self.pdf, i)
            contents = page.pdf_dict_gets("Contents")
            if contents.pdf_is_null():
                continue
            resources = page.pdf_dict_gets_inheritable("Resources")
            if contents.pdf_is_array():
                data = b"".join(
                    self.budget.read(contents.pdf_array_get(j)) for j in range(contents.pdf_array_len())
                )
            else:
                data = self.budget.read(contents)
            if self.possible(data, resources):
                self.parse(data, resources)


def _hex(raw):
    return b"<" + raw.hex().upper().encode() + b">"


def _target(raw, text):
    # 部首和兼容字常与标注规整成同一个字，保留原映射，避免改变上游的分类依据。
    old = raw.decode("utf-16-be")
    if len(old) != 1 or unicodedata.normalize("NFKC", old) == unicodedata.normalize("NFKC", text):
        return None
    return _hex(text.encode("utf-16-be"))


def _cmap(data, votes, budget):
    """按原表的位置改写。不能在末尾追加重叠的映射，不同阅读器选的优先级不同。"""
    tokens = iter(_tokens(data, budget))
    edits = []
    seen = set()
    for op, _, _ in tokens:
        if op == b"usecmap":
            raise ValueError
        if op not in (b"beginbfchar", b"beginbfrange"):
            continue
        for token, _, _ in tokens:
            if token == op.replace(b"begin", b"end"):
                break
            first = _string(token)
            if len(first) not in (1, 2):
                raise ValueError
            last = first if op == b"beginbfchar" else _string(next(tokens)[0])
            start, end = int.from_bytes(first), int.from_bytes(last)
            if len(first) != len(last) or end < start or end - start >= 256:
                raise ValueError
            target, a, b = next(tokens)
            array = target == b"["
            if not array:
                base = _string(target)
                if not 0 < len(base) <= 32:
                    raise ValueError
            # 连续范围中只要一项变化，就换成显式数组，保留邻居的映射和条目总数。
            values = []
            changed = False
            for offset in range(end - start + 1):
                budget.tokens -= 1
                if budget.tokens < 0:
                    raise ValueError
                code = (start + offset).to_bytes(len(first))
                if array:
                    target, a, b = next(tokens)
                    raw = _string(target)
                else:
                    raw = (int.from_bytes(base) + offset).to_bytes(len(base))
                    values.append(_hex(raw))
                if code not in votes:
                    continue
                if code in seen:
                    raise ValueError
                seen.add(code)
                if new := _target(raw, votes[code]):
                    if array or end == start:
                        edits.append((a, b, new))
                    else:
                        values[-1] = new
                        changed = True
            if array and next(tokens)[0] != b"]":
                raise ValueError
            if changed:
                edits.append((a, b, b"[" + b" ".join(values) + b"]"))
        else:
            raise ValueError
    if not edits:
        return None
    out = bytearray()
    pos = 0
    for a, b, new in edits:
        out.extend(data[pos:a])
        out.extend(new)
        pos = b
    out.extend(data[pos:])
    return bytes(out)


def prepare(doc: pymupdf.Document) -> dict[int, bytes]:
    """每次作业在原文档上收集一次。两遍、选页回填、跨块共享字体都用整份的结论。"""
    try:
        if doc.needs_pass or doc.metadata.get("encryption") or doc.is_repaired:
            return {}
        scan = _Scan(doc)
        scan.collect(doc.page_count)
        changes = {}
        for ref, candidates in scan.votes.items():
            votes = {code: text for code, text in candidates.items() if text}
            if not votes:
                continue
            cmap = mu.pdf_load_object(scan.pdf, ref).pdf_dict_gets("ToUnicode")
            # 缺表时不能只补少数字，否则读取器可能不再为其余字走字体原有的回退。
            if cmap.pdf_is_stream() and cmap.pdf_dict_gets("UseCMap").pdf_is_null():
                if data := _cmap(scan.budget.read(cmap), votes, scan.budget):
                    changes[ref] = data
        return changes
    except Exception:
        # 这是可选的纠错。解析不完整时退回原路径，也不把异常里的文档内容写进日志。
        return {}


def apply(doc, changes):
    for font, data in changes.items():
        # 不同字体可能共用一张表。给有证据的字体单独挂一份，不能原地改共享流。
        ref = doc.get_new_xref()
        doc.update_object(ref, "<<>>")
        doc.update_stream(ref, data)
        doc.xref_set_key(font, "ToUnicode", f"{ref} 0 R")
