import shutil

import pymupdf
import pytest

from translate_engine import level

HIDDEN = "3 Tr"


def _scan(path, text, *, size=(400, 300), image=True):
    """大图盖住整页，上面是识别软件写的隐藏文字。text 是内容流里的那一段。"""
    with pymupdf.open() as d:
        page = d.new_page(width=size[0], height=size[1])
        page.insert_text((0, 10), "x", fontname="helv")  # 只为了让页面带上字体
        if image:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 30))
            pix.clear_with(255)
            pix.set_rect(pymupdf.IRect(10, 10, 30, 12), (0, 0, 0))
            page.insert_image(page.rect, pixmap=pix)
        xref = page.get_contents()[0]
        d.update_stream(xref, b" ")
        last = page.get_contents()[-1]
        d.update_stream(last, d.xref_stream(last) + b"\n" + text.encode())
        d.save(path)
    return path


def _line(matrix, words="Agreement on the supply of goods"):
    return f"BT /helv 12 Tf {HIDDEN} {matrix} Tm ({words}) Tj ET\n"


def _angles(path):
    with pymupdf.open(path) as d:
        return [round(a, 4) for page in d for a, *_ in level._lines(page)]


# 顺时针斜 1 度、2 度时文字矩阵的前四项（PDF 坐标 y 向上）
ONE, TWO = "0.99985 -0.01745 0.01745 0.99985", "0.99939 -0.0349 0.0349 0.99939"


def test_个别行斜了只摆平那一行_中点不动_底图不动(tmp_path):
    f = _scan(
        tmp_path / "a.pdf",
        _line("1 0 0 1 50 250") + _line("1 0 0 1 50 200") + _line(ONE + " 50 150"),
    )
    with pymupdf.open(f) as d:
        image = d[0].get_image_info()[0]["bbox"]
        middles = [(b[1] + b[3]) / 2 for *b, _ in _boxes(d[0])]
    assert _angles(f) == [0, 0, pytest.approx(1, abs=0.01)]
    assert level.straighten(f) == {0: 0}
    assert _angles(f) == [0, 0, 0]
    with pymupdf.open(f) as d:
        assert d[0].get_image_info()[0]["bbox"] == image
        after = [(b[1] + b[3]) / 2 for *b, _ in _boxes(d[0])]
    assert after == pytest.approx(middles, abs=0.5)


def _boxes(page):
    return [
        (*line["bbox"], None)
        for block in page.get_text("dict")["blocks"]
        for line in block.get("lines", [])
    ]


@pytest.mark.parametrize("outer", ["", "0.5 0 0 0.5 0 0 cm\n"])
def test_整页歪了连底图一起转正(tmp_path, outer):
    scale = 2 if outer else 1
    lines = "".join(_line(f"{TWO} {50 * scale} {y * scale}") for y in (250, 200, 150))
    f = _scan(tmp_path / "a.pdf", "q " + outer + lines + "Q")
    with pymupdf.open(f) as d:
        image = pymupdf.Rect(d[0].get_image_info()[0]["bbox"])
    assert level.straighten(f) == {0: pytest.approx(2, abs=0.01)}
    assert _angles(f) == [0, 0, 0]
    with pymupdf.open(f) as d:
        # 转过的图外接框变大
        assert d[0].get_image_info()[0]["bbox"][0] < image.x0 - 1


def test_斜度写在外层变换里也认得(tmp_path):
    f = _scan(tmp_path / "a.pdf", f"q {TWO} 0 0 cm\n" + _line("1 0 0 1 50 200") + "Q")
    assert level.straighten(f) == {0: pytest.approx(2, abs=0.01)}
    assert _angles(f) == [0]


def test_字符串里像指令的字不动(tmp_path):
    words = "q 1 0.02 0 1 5 5 Tm Q and more words"
    f = _scan(tmp_path / "a.pdf", _line(ONE + " 50 150", words))
    level.straighten(f)
    with pymupdf.open(f) as d:
        assert d[0].get_text().strip() == words


@pytest.mark.parametrize(
    "words",
    [
        "f(x) (see 1 0.02 0 1 5 5 Tm) and more",  # 套了一层括号，括号里像指令
        "a ((b) c) 1 0.02 0 1 5 5 Tm d",  # 套了两层，像指令的字在外层
    ],
)
def test_套了括号的字符串里像指令的字也不动(tmp_path, words):
    # 成对的括号在 PDF 字符串里不用转义
    # 最短的样本只有 19 个非空白字符，补足扫描页门槛才能真正走到矩阵改写。
    words = "Sample " + words
    f = _scan(tmp_path / "a.pdf", _line(ONE + " 50 150", words))
    level.straighten(f)
    with pymupdf.open(f) as d:
        assert d[0].get_text().strip() == words
        assert _angles(f) == [0]


SLANTED = b"BT " + ONE.encode() + b" 50 150 Tm ET\n"


def test_注释里像指令的字不动():
    streams = [b"% 1 0.02 0 1 5 5 Tm\n"]
    assert level._level(streams, 0.0, []) == streams


def test_内联图片的数据按长度跳过_里面碰巧有_EI_也不算结束():
    data = b"( EI 1 0.02 0 1 5 5 Tm )"  # 24 个像素的灰度图，字节恰好是这些
    image = b"BI /W %d /H 1 /BPC 8 /CS /G ID " % len(data) + data + b" EI\n"
    [out] = level._level([image + SLANTED], 0.0, [])
    assert out.startswith(image)
    # 图片后面真正的指令照样摆平
    assert out[len(image) :] != SLANTED


def test_内联图片的起止标记紧挨着名字也认得():
    data = b"( 1 0.02 0 1 5 5 Tm )"
    image = b"BI/W %d/H 1/BPC 8/CS/G ID " % len(data) + data + b" EI"
    [out] = level._level([image + b"/Span BMC " + SLANTED], 0.0, [])
    assert out.startswith(image + b"/Span BMC ")
    assert not out.endswith(SLANTED)


def test_内联图片的_ID_后面是_CRLF_也算对长度():
    image = b"BI /W 1 /H 1 /BPC 8 /CS /G ID\r\nx EI\n"
    [out] = level._level([image + SLANTED], 0.0, [])
    assert out.startswith(image)
    assert not out.endswith(SLANTED)


def test_压缩过的内联图片找第一个_EI_结束():
    # 压缩过的数据长度要解码才知道，只能像阅读器那样找 EI
    image = b"BI /W 24 /H 1 /BPC 8 /CS /G /F /AHx ID 28 45 49 20 31 20 30 2E 30 32> EI\n"
    [out] = level._level([image + SLANTED], 0.0, [])
    assert out.startswith(image)
    assert out[len(image) :] != SLANTED


@pytest.mark.parametrize(
    "text,image",
    [
        (_line("1 0 0 1 50 150"), True),  # 本来就是平的
        (_line(ONE + " 50 150").replace(HIDDEN, "0 Tr"), False),  # 看得见的字
        (_line("0.99255 -0.12187 0.12187 0.99255 50 150"), True),  # 7 度
        (_line("0 1 -1 0 50 50"), True),  # 竖排
    ],
)
def test_不该动的文件一个字节都不改(tmp_path, text, image):
    f = _scan(tmp_path / "a.pdf", text, image=image)
    before = f.read_bytes()
    assert level.straighten(f) == {}
    assert f.read_bytes() == before


def test_同样的输入两遍结果相同(tmp_path):
    f = _scan(tmp_path / "a.pdf", _line(TWO + " 50 200") + _line(ONE + " 50 150"))
    g = tmp_path / "b.pdf"
    shutil.copy(f, g)
    level.straighten(f)
    level.straighten(g)
    with pymupdf.open(f) as a, pymupdf.open(g) as b:
        assert [a.xref_stream(x) for x in a[0].get_contents()] == [
            b.xref_stream(x) for x in b[0].get_contents()
        ]


@pytest.mark.parametrize(
    "params",
    [
        b"/CS /G % ID elsewhere\r\n",
        b"/CS [/I /RGB 2 (a( ID )bc)] ",
        b"/CS /G % /F /AHx /W 1\n",
    ],
)
def test_图片参数里的注释和字符串不能冒充数据起点或改变长度(params):
    pixels = b"x EI 1 0.02 0 1 5 5 Tm x"
    image = b"BI /W %d /H 1 /BPC 8 " % len(pixels) + params + b"ID " + pixels + b" EI\n"
    [out] = level._level([image + SLANTED], 0.0, [])
    assert out.startswith(image)
    assert not out.endswith(SLANTED)


@pytest.mark.parametrize("filter_name", [b"/Fl", b"[/FlateDecode]"])
def test_压缩数据里的假结束符不能暴露图片字节且真结束符后仍摆正(filter_name):
    import zlib

    pixels = b"foo( EI 1 0.02 0 1 5 5 Tm )bar"
    payload = zlib.compress(pixels, level=0)
    head = b"BI /W %d /H 1 /BPC 8 /CS /G /F %s ID " % (len(pixels), filter_name)
    image = head + payload + b" EI\n"
    [out] = level._level([image + SLANTED], 0.0, [])
    assert out.startswith(image)
    assert not out.endswith(SLANTED)


@pytest.mark.parametrize("params", [b"/F /Fl", b"/Filter /Unknown", b"/CS /Custom"])
def test_无法确认图片终点时保留剩余字节(params):
    image = b"BI /W 1 /H 1 /BPC 8 " + params + b" ID foo EI 1 0.02 0 1 5 5 Tm bar EI\n"
    assert level._level([image], 0.0, []) == [image]


@pytest.mark.parametrize("compression", [0, 9])
def test_跨块解压后能继续摆正图片后面的文字(compression):
    import zlib

    data = zlib.compress(b"x" * (1024 * 1024), compression)
    image = b"BI /W 1024 /H 1024 /BPC 8 /CS /G /F /Fl ID\r\n" + data + b" EI\n"
    [out] = level._level([image + SLANTED], 0.0, [])
    assert out.startswith(image)
    assert not out.endswith(SLANTED)


def test_无法确认图片终点时不能沿用图片变换改写下一条流(tmp_path):
    path = _scan(tmp_path / "runlength.pdf", _line(ONE + " 50 250"))
    with pymupdf.open(path) as doc:
        page = doc[0]
        first = page.get_contents()[-1]
        # 行程编码的一颗灰色像素。跳过图片时也会漏看后面的 Q。
        image = b"q " + TWO.encode() + b" 0 0 cm BI /W 1 /H 1 /BPC 8 /CS /G /F /RL ID \x00x\x80 EI Q\n"
        doc.update_stream(first, doc.xref_stream(first) + image)
        second = doc.get_new_xref()
        doc.update_object(second, "<<>>")
        horizontal = (_line("1 0 0 1 50 200") + _line("1 0 0 1 50 150")).encode()
        doc.update_stream(second, horizontal)
        refs = " ".join(f"{x} 0 R" for x in [*page.get_contents(), second])
        doc.xref_set_key(page.xref, "Contents", f"[{refs}]")
        out = tmp_path / "streams.pdf"
        doc.save(out)
    assert _angles(out) == [pytest.approx(1, abs=0.01), 0, 0]
    assert level.straighten(out) == {0: 0}
    assert _angles(out) == [0, 0, 0]
    with pymupdf.open(out) as doc:
        assert doc.xref_stream(second) == horizontal


def test_已确认的图片恰好结束于流末时仍摆正下一条流():
    image = b"BI /W 1 /H 1 /BPC 8 /CS /G ID x EI"
    first, second = level._level([image, SLANTED], 0.0, [])
    assert first == image
    assert second != SLANTED
