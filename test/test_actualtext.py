"""现场造一个字形画成口、字体映射却落在部首又的 PDF。"""

import unicodedata
from functools import cache

import pymupdf
import pytest

from translate_engine import pdf


def _标注(value=b"<FEFF53E3>", show=b"<0C61> Tj"):
    return b"/Span<</ActualText " + value + b">> BDC " + show + b" EMC"


def _流(doc, data):
    ref = doc.get_new_xref()
    doc.update_object(ref, "<<>>")
    doc.update_stream(ref, data)
    return ref


@cache
def _模板():
    # 用内置字体的实际字形编号，确保屏幕上画的确实是口。
    with pymupdf.open() as doc:
        page = doc.new_page()
        font = page.insert_font(fontname="body", fontbuffer=pymupdf.Font("cjk").buffer)
        doc.xref_set_key(font, "ToUnicode", "null")
        return doc.tobytes(garbage=1, deflate=True)


def _生成(path, *pages, mapping=True):
    with pymupdf.open(stream=_模板(), filetype="pdf") as doc:
        font = doc[0].get_fonts()[0][0]
        for i, body in enumerate(pages or [_标注()]):
            if i:
                doc.fullcopy_page(0)
            page = doc[i]
            stream = b"BT /body 12 Tf 72 720 Td <48590A78> Tj " + body + b" <26A71724> Tj ET"
            page.set_contents(_流(doc, stream))
        if mapping:
            cmap = _流(
                doc,
                b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def /CMapType 2 def
1 begincodespacerange <0000> <FFFF> endcodespacerange
5 beginbfchar
<4859> <8FDB>
<0A78> <51FA>
<0C61> <2F1C>
<26A7> <6E29>
<1724> <5EA6>
endbfchar
endcmap CMapName currentdict /CMap defineresource pop end end""",
            )
            doc.xref_set_key(font, "ToUnicode", f"{cmap} 0 R")
        doc.save(path)
    return path


def _读字(path):
    # get_text 自己会读标注。看字形跟踪结果才知道上游拿到的映射有没有修正。
    with pymupdf.open(path) as doc:
        return [
            unicodedata.normalize(
                "NFKC", "".join(chr(c[0]) for span in p.get_texttrace() for c in span["chars"])
            )
            for p in doc
        ]


def test_口不能按部首读成又(tmp_path):
    source = _生成(tmp_path / "source.pdf")
    part = tmp_path / "part.pdf"
    assert _读字(source) == ["进出又温度"]
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == ["进出口温度"]


@pytest.mark.model
def test_两遍读到同一个口且未翻译的页不移位(tmp_path):
    from jobs import load, run_job

    source = _生成(tmp_path / "source.pdf", _标注(), _标注())
    parse = {"lang_in": "zh-CN", "chunk_pages": 1}
    _, out = run_job(tmp_path, source, "extract", parse)
    data = load(out / "segments.json")
    first, second = data["segments"]
    assert first["source"] == second["source"] == "进出口温度"
    assert first["bbox"] == second["bbox"]
    _, out = run_job(
        tmp_path,
        source,
        "render",
        parse,
        data,
        {first["id"]: "Inlet temperature"},
        lang_out="en",
        outputs=["mono", "dual"],
        dual_mode="alternating",
    )
    items = load(out / "layout.json")["items"]
    assert [i["status"] for i in items] == ["translated", "untranslated"]
    with pymupdf.open(source) as doc, pymupdf.open(out / "dual.pdf") as dual:
        assert doc[1].get_pixmap().samples == dual[2].get_pixmap().samples


@pytest.mark.parametrize(
    ("value", "show", "expected"),
    [
        pytest.param(b"<58>", b"<0C61> Tj", "X", id="单字节十六进制"),
        pytest.param(b"(X)", b"<0C61> Tj", "X", id="字面串"),
        pytest.param(rb"(\376\377\123\343)", rb"(\014a) Tj", "口", id="字面串八进制转义"),
        pytest.param(b"<FEFF53E3>", b"[20 <0C61> -20] TJ", "口", id="数组里的位移不算字形"),
        pytest.param(b"<FEFFD840DC00>", b"<0C61> Tj", "𠀀", id="代理对只算一个字"),
        pytest.param(b"<80>", b"<0C61> Tj", "•", id="无字节序标记按文档编码读"),
    ],
)
def test_只换映射不换画法(tmp_path, value, show, expected):
    source = _生成(tmp_path / "source.pdf", _标注(value, show))
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == [f"进出{expected}温度"]
    with pymupdf.open(source) as a, pymupdf.open(part) as b:
        assert a[0].read_contents() == b[0].read_contents()
        assert a[0].get_pixmap().samples == b[0].get_pixmap().samples
        assert _坐标(a[0]) == _坐标(b[0])


def _坐标(page):
    return [c[1:] for span in page.get_texttrace() for c in span["chars"]]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_标注(show=b"<0C610A78> Tj"), id="一个字符串两个字形"),
        pytest.param(_标注(show=b"<0C61> Tj <0A78> Tj"), id="两个显示指令"),
        pytest.param(_标注(show=b"[<0C61> 2 <0A78>] TJ"), id="数组两个字形"),
        pytest.param(_标注(b"<FEFF200B>"), id="零宽空格"),
        pytest.param(_标注(b"<FEFF200D>"), id="零宽连接符"),
        pytest.param(_标注(b"<FEFF00AD>"), id="软连字符"),
        pytest.param(_标注(b"<FEFF53E3200B>"), id="夹着零宽字符"),
        pytest.param(_标注(b"()"), id="空标注"),
        pytest.param(_标注(b"(fi)"), id="连字"),
        pytest.param(_标注(b"<FEFFD800>"), id="落单代理项"),
        pytest.param(_标注(b"<FEFF53C8>"), id="规整后本来就是又"),
        pytest.param(_标注() + b" " + _标注(b"()"), id="空标注否决同码"),
        pytest.param(_标注() + b" " + _标注(show=b"<0C610A78> Tj"), id="多字标注否决同码"),
        pytest.param(b"% " + _标注() + b"\n<0C61> Tj", id="注释里的假标注"),
        pytest.param(_标注() + b" /Span BMC", id="嵌套没有闭合"),
    ],
)
def test_不能确定就整字保留原读法(tmp_path, body):
    from translate_engine import actualtext

    source = _生成(tmp_path / "source.pdf", body)
    with pymupdf.open(source) as doc:
        assert actualtext.prepare(doc) == {}


def test_命名属性取自当前资源字典(tmp_path):
    source = _生成(tmp_path / "source.pdf", b"/Span /P BDC <0C61> Tj EMC")
    with pymupdf.open(source) as doc:
        ref = doc.get_new_xref()
        doc.update_object(ref, "<< /ActualText <FEFF53E3> >>")
        resources = int(doc.xref_get_key(doc[0].xref, "Resources")[1].split()[0])
        doc.xref_set_key(resources, "Properties", f"<< /P {ref} 0 R >>")
        doc.saveIncr()
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == ["进出口温度"]


def test_表单里也要按它自己的字体读字(tmp_path):
    source = _生成(tmp_path / "source.pdf")
    form, part = tmp_path / "form.pdf", tmp_path / "part.pdf"
    with pymupdf.open(source) as doc, pymupdf.open() as outer:
        page = outer.new_page()
        page.show_pdf_page(page.rect, doc, 0)
        outer.save(form)
    pdf.write_chunk(form, 1, 1, part)
    assert _读字(part) == ["进出口温度"]


@pytest.mark.parametrize(
    ("other", "word"),
    [
        pytest.param(_标注(), "口", id="跨页一致"),
        pytest.param(b"<0C61> Tj", "口", id="只有另一页提供证据"),
        pytest.param(_标注(b"<FEFF53C8>"), "又", id="另一页标注相反"),
    ],
)
def test_同一字体跨块也只做一次决定(tmp_path, other, word):
    source = _生成(tmp_path / "source.pdf", _标注(), other)
    with pymupdf.open(source) as doc:
        assert doc[0].get_fonts()[0][0] == doc[1].get_fonts()[0][0]
    for n in (1, 2):
        part = tmp_path / f"{n}.pdf"
        pdf.write_chunk(source, n, n, part)
        assert _读字(part) == [f"进出{word}温度"]


def test_没有映射不补残表以免截断字体回退(tmp_path):
    from translate_engine import actualtext

    source = _生成(tmp_path / "source.pdf", mapping=False)
    part = tmp_path / "part.pdf"
    before = _读字(source)
    with pymupdf.open(source) as doc:
        assert actualtext.prepare(doc) == {}
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == before
    with pymupdf.open(part) as doc:
        assert doc.xref_get_key(doc[0].get_fonts()[0][0], "ToUnicode")[0] == "null"


def test_逐字定位的单页预算能覆盖五百页且不跳过标注(tmp_path):
    from translate_engine import actualtext

    # 只解析一页，按实耗外推。每组 19 个普通字和一个带标注的字，定位与显示共五个词元。
    plain = b"10.666667 0 Td <4859> Tj\n"
    marked = _标注(show=b"10.666667 0 Td <0C61> Tj") + b"\n"
    source = _生成(tmp_path / "source.pdf", (plain * 19 + marked) * 75)
    with pymupdf.open(source) as doc:
        scan = actualtext._Scan(doc)
        limit = scan.budget.tokens
        scan.collect(1)
        used = limit - scan.budget.tokens
        assert used >= 1500 * 5 + 75 * 7
        assert scan.count == 75
        assert actualtext.prepare(doc)
        assert used * pdf.MAX_PAGES < limit
        assert scan.count * pdf.MAX_PAGES <= actualtext._MAX_CODES
        size = len(doc[0].read_contents())
        assert size <= actualtext._STREAM and size * pdf.MAX_PAGES < actualtext._TOTAL


def test_没有标注不解析内容指令(make_pdf, tmp_path, monkeypatch):
    from translate_engine import actualtext

    def unexpected(*args):
        pytest.fail("没有标注不应逐页解析指令")

    monkeypatch.setattr(actualtext._Scan, "parse", unexpected)
    source = make_pdf()
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 2, part)
    assert _读字(part) == _读字(source)


def test_探查仍按原文件统计文字和扫描页(tmp_path):
    source = _生成(tmp_path / "source.pdf", b" ".join([_标注()] * 5))
    before = pdf.probe(source)
    assert before["unreadable_pages"] == []
    assert before["char_count"] == 9
    assert before["scanned_pages"] == before["layered_pages"] == 0
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert pdf.probe(source) == pdf.probe(part) == before


def test_解压超限不采信之前的部分标注(tmp_path, monkeypatch):
    from translate_engine import actualtext

    source = _生成(tmp_path / "source.pdf", _标注(), b" " * 10000 + _标注(b"(X)"))
    monkeypatch.setattr(actualtext, "_STREAM", 1000)
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == ["进出又温度"]


def test_写入失败要丢弃部分修改(tmp_path, monkeypatch):
    from translate_engine import actualtext

    source = _生成(tmp_path / "source.pdf")
    apply = actualtext.apply

    def fail(doc, changes):
        apply(doc, changes)
        raise ValueError

    monkeypatch.setattr(actualtext, "apply", fail)
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == ["进出又温度"]


@pytest.mark.parametrize("target", [b"<2F1B>", b"[<2F1B><2F1C><2F1D>]"], ids=["连续范围", "显式数组"])
def test_只改范围中间的一个字(tmp_path, target):
    source = _生成(tmp_path / "source.pdf")
    with pymupdf.open(source) as doc:
        font = doc[0].get_fonts()[0][0]
        cmap = int(doc.xref_get_key(font, "ToUnicode")[1].split()[0])
        data = doc.xref_stream(cmap).replace(b"5 beginbfchar", b"4 beginbfchar")
        data = data.replace(b"<0C61> <2F1C>", b"").replace(
            b"endbfchar", b"endbfchar\n1 beginbfrange\n<0C60> <0C62> " + target + b"\nendbfrange"
        )
        doc.update_stream(cmap, data)
        doc.saveIncr()
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == ["进出口温度"]
    with pymupdf.open(part) as doc:
        font = doc[0].get_fonts()[0][0]
        cmap = int(doc.xref_get_key(font, "ToUnicode")[1].split()[0])
        assert b"[<2F1B><53E3><2F1D>]" in doc.xref_stream(cmap).replace(b" ", b"")


def test_同名字体共用映射表也不能互相改字(tmp_path):
    source = _生成(tmp_path / "source.pdf", b"q /copy 12 Tf <0C61> Tj Q " + _标注())
    with pymupdf.open(source) as doc:
        font = doc[0].get_fonts()[0][0]
        clone = doc.get_new_xref()
        doc.update_object(clone, doc.xref_object(font))
        resources = int(doc.xref_get_key(doc[0].xref, "Resources")[1].split()[0])
        doc.xref_set_key(resources, "Font/copy", f"{clone} 0 R")
        doc.saveIncr()
    part = tmp_path / "part.pdf"
    pdf.write_chunk(source, 1, 1, part)
    assert _读字(part) == ["进出又口温度"]


def test_加密就保留原来的拒绝结果(tmp_path):
    source = _生成(tmp_path / "source.pdf")
    locked = tmp_path / "locked.pdf"
    with pymupdf.open(source) as doc:
        doc.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test", owner_pw="owner")
    with pytest.raises(pdf.EngineError, match="encrypted"):
        pdf.write_chunk(locked, 1, 1, tmp_path / "part.pdf")


def test_表单循环引用时丢弃此前所有标注(tmp_path):
    from translate_engine import actualtext

    source = _生成(tmp_path / "source.pdf", _标注() + b" /Loop Do")
    with pymupdf.open(source) as doc:
        loop = _流(doc, b"/Loop Do")
        doc.xref_set_key(loop, "Subtype", "/Form")
        resources = int(doc.xref_get_key(doc[0].xref, "Resources")[1].split()[0])
        doc.xref_set_key(resources, "XObject", f"<< /Loop {loop} 0 R >>")
        assert actualtext.prepare(doc) == {}
