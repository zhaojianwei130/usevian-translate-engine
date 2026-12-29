"""现场造缺少文字映射和逐字转曲的 PDF，核对探测结果和完成回调。"""

import math
from types import SimpleNamespace

import pymupdf
import pytest

from translate_engine import ENGINE_VERSION, contract, pdf


def _probe(doc, tmp_path):
    path = tmp_path / "probe.pdf"
    doc.save(path)
    result = pdf.probe(path)
    contract.check("done", {
        "contract": 1, "kind": "probe", "job_id": "job_probe",
        "engine_version": ENGINE_VERSION, "duration_ms": 1, "probe": result,
    })
    return result


def _unmapped(page, count=10, **kwargs):
    # 嵌入字体保留可画的字形，只去掉字形到文字的映射。直接写替换字符测不到默认取字的回退。
    ref = page.insert_font(fontname="missing", fontbuffer=pymupdf.Font("helv").buffer)
    page.insert_text((50, 80), "A" * count, fontname="missing", **kwargs)
    page.parent.xref_set_key(ref, "ToUnicode", "null")


def _outlines(page, count=20, *, rotation=0, variants=10, step=17, offset=0, color=None, **kwargs):
    # 一字一条填充路径，依次变宽。先在显示方向排成一行，再写到旋转前的页面坐标。
    page.set_rotation(rotation)
    back = page.derotation_matrix
    page.set_rotation(0)
    for i in range(count):
        x, y, w = 40 + i * step, 150 + (i % 2) * offset, 5 + i % variants
        points = [(0, 0), (w, 0), (w, 3), (2, 3), (2, 11), (w, 11), (w, 14), (0, 14)]
        page.draw_polyline([pymupdf.Point(x + a, y + b) * back for a, b in points],
                           color=color, fill=(0,), **kwargs)
    page.set_rotation(rotation)


def test_整页缺映射仍按默认取字计数(tmp_path):
    with pymupdf.open() as doc:
        _unmapped(doc.new_page())
        result = _probe(doc, tmp_path)
    assert result["unreadable_pages"] == [1]
    assert result["char_count"] == 10


def test_私用区有映射的图标不算缺字(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        font = pymupdf.Font("helv")
        ref = page.insert_font(fontname="icons", fontbuffer=font.buffer)
        page.insert_text((50, 80), "A" * 20, fontname="icons")
        # 保留可画的字形，让它指向私用区，避免依赖系统是否安装符号字体。
        cmap = int(doc.xref_get_key(ref, "ToUnicode")[1].split()[0])
        glyph = font.has_glyph(ord("A"))
        doc.update_stream(cmap, (
            "begincmap\n1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            f"1 beginbfchar\n<{glyph:04x}> <E001>\nendbfchar\nendcmap"
        ).encode())
        result = _probe(doc, tmp_path)
    with pymupdf.open(tmp_path / "probe.pdf") as saved:
        assert saved[0].get_text().count("\ue001") == 20
    assert result["unreadable_pages"] == []


def test_普通中英文和零星符号不必逐字或逐路径核对(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("没到初筛门槛，不应取明细")

    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), "正常中文", fontname="china-s")
        page.insert_text((50, 80), "Ordinary English text on the page.")
        page = doc.new_page()
        _unmapped(page, 9)
        _outlines(page, 19)
        for name in ("get_texttrace", "get_drawings", "get_cdrawings"):
            monkeypatch.setattr(pymupdf.Page, name, unexpected)
        assert _probe(doc, tmp_path)["unreadable_pages"] == []


def test_不可见和全透明的字不能凑够十个(tmp_path):
    with pymupdf.open() as doc:
        for opts in ({"render_mode": 3}, {"fill_opacity": 0}):
            page = doc.new_page()
            _unmapped(page, 12, **opts)
            page.insert_text((50, 120), "A" * 9, fontname="missing")
        assert _probe(doc, tmp_path)["unreadable_pages"] == []


def test_裁剪框外的文字和转曲都看不见(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        _unmapped(page, 24)
        _outlines(page)
        page.set_cropbox(pymupdf.Rect(0, 200, 500, 800))
        page.set_rotation(90)
        assert _probe(doc, tmp_path)["unreadable_pages"] == []


@pytest.mark.parametrize("name", ["ABCDEF+CMEX10", "CMSY8", "CMMI12", "MSAM10", "MSBM7"])
def test_数学字体的括号和符号不算缺映射(name):
    assert pdf._is_math_font(name)
    assert not pdf._is_math_font("ABCDEF+Arial")


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_整页转曲按显示方向判断成行_没有文字层也要报(tmp_path, rotation):
    with pymupdf.open() as doc:
        _outlines(doc.new_page(), rotation=rotation)
        result = _probe(doc, tmp_path)
    assert result["char_count"] == 0
    assert result["unreadable_pages"] == [1]


def test_相同星形标记和少量地图块不算字(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        star = [(r * math.cos(i * math.pi / 5), r * math.sin(i * math.pi / 5))
                for i, r in enumerate([6, 3] * 5)]
        for i in range(35):
            page.draw_polyline([(35 + 15 * i + x, 60 + y) for x, y in star], color=None, fill=(0,))
        page = doc.new_page()
        for i in range(7):
            points = [(0, 2), (i, 0), (10, 3), (8, 6), (12, 9), (6, 13 + i), (1, 8)]
            page.draw_polyline([(50 + i * 14 + x, 120 + y) for x, y in points], color=None, fill=(0,))
        assert _probe(doc, tmp_path)["unreadable_pages"] == []


def test_透明路径或形状不足十种或间隔太大都不能算转曲(tmp_path):
    with pymupdf.open() as doc:
        _outlines(doc.new_page(), fill_opacity=0)
        _outlines(doc.new_page(), variants=9)
        _outlines(doc.new_page(width=900), step=32)
        assert _probe(doc, tmp_path)["unreadable_pages"] == []


def test_填充兼描边也算字_上下重叠必须超过一半(tmp_path):
    with pymupdf.open() as doc:
        # 字高 14，相邻两字错开 7 点恰好重叠一半，隔一个字又太远。
        for offset in (7, 6):
            _outlines(doc.new_page(), color=(0,), offset=offset)
        assert _probe(doc, tmp_path)["unreadable_pages"] == [2]


def test_扫描页和隐藏层即使有成行轮廓也不报(tmp_path):
    with pymupdf.open() as doc:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80), False)
        pix.clear_with(240)
        for hidden in (False, True):
            page = doc.new_page()
            page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
            _outlines(page)
            if hidden:
                _unmapped(page, 30, render_mode=3)
        result = _probe(doc, tmp_path)
    assert (result["scanned_pages"], result["layered_pages"]) == (1, 1)
    assert result["unreadable_pages"] == []


def test_混合页按原页号升序_两个原因只报一次(tmp_path):
    with pymupdf.open() as doc:
        doc.new_page()
        page = doc.new_page()
        page.insert_text((50, 50), "Readable text remains on this page.")
        _unmapped(page)
        _outlines(page)
        doc.new_page()
        _outlines(doc.new_page())
        _unmapped(doc.new_page())
        assert _probe(doc, tmp_path)["unreadable_pages"] == [2, 4, 5]


@pytest.mark.parametrize("name", ["get_texttrace", "get_cdrawings", "derotation", "get_bboxlog"])
def test_提示检查出错后丢弃已命中页号并继续原有探查(tmp_path, monkeypatch, name):
    owner = pdf if name == "derotation" else pymupdf.Page
    original = getattr(owner, name)

    def fail_second(page, *args, **kwargs):
        if page.number == 1:
            raise ValueError
        if page.number == 2:
            pytest.fail("提示已经不完整，后续页不应再查")
        return original(page, *args, **kwargs)

    with pymupdf.open() as doc:
        for _ in range(3):
            page = doc.new_page()
            if name == "get_texttrace":
                _unmapped(page)
            else:
                _outlines(page)
        # 提示失败后仍要统计后面的扫描页、隐藏层和字数。
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80), False)
        pix.clear_with(240)
        for hidden in (False, True):
            page = doc.new_page()
            page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
            if hidden:
                page.insert_text((50, 80), "A" * 30, render_mode=3)
        expected = _probe(doc, tmp_path)
        assert expected.pop("unreadable_pages") == [1, 2, 3]
        monkeypatch.setattr(owner, name, fail_second)
        assert _probe(doc, tmp_path) == expected


@pytest.mark.parametrize("name", ["get_text", "get_image_info", "get_bboxlog"])
def test_默认取字或扫描页和隐藏层检查失败仍报损坏(tmp_path, monkeypatch, name):
    def fail(*args, **kwargs):
        raise ValueError

    with pymupdf.open() as doc:
        page = doc.new_page()
        if name == "get_bboxlog":
            # 字数够多时，隐藏层检查本身就需要外框。
            page.insert_text((50, 80), "A" * 30)
        monkeypatch.setattr(pymupdf.Page, name, fail)
        with pytest.raises(pdf.EngineError) as exc:
            _probe(doc, tmp_path)
    assert (exc.value.code, exc.value.message) == ("corrupted", "ValueError")


def test_只累计提示耗时且跨页超时后继续取字(tmp_path, monkeypatch):
    now = 0
    checked = []
    get_text = pymupdf.Page.get_text
    get_drawings = pymupdf.Page.get_cdrawings

    def slow_text(page, *args, **kwargs):
        nonlocal now
        if not kwargs:
            now += 100
        return get_text(page, *args, **kwargs)

    def slow_drawings(page, *args, **kwargs):
        nonlocal now
        checked.append(page.number)
        now += 31
        return get_drawings(page, *args, **kwargs)

    monkeypatch.setattr(pdf, "time", SimpleNamespace(monotonic=lambda: now), raising=False)
    monkeypatch.setattr(pymupdf.Page, "get_text", slow_text)
    monkeypatch.setattr(pymupdf.Page, "get_cdrawings", slow_drawings)
    with pymupdf.open() as doc:
        for _ in range(3):
            page = doc.new_page()
            page.insert_text((50, 80), "ABC")
            _outlines(page)
        result = _probe(doc, tmp_path)
    assert checked == [0, 1]
    assert "unreadable_pages" not in result
    assert result["char_count"] == 9


def test_填充和描边合计超限才放弃整份提示且不取路径明细(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("超限后不能把整页路径建成对象")

    with pymupdf.open() as doc:
        _unmapped(doc.new_page())
        _outlines(doc.new_page(), color=(0,))
        _outlines(doc.new_page())
        # 每个字各有一条填充和描边，不能数够 20 条填充就提前取明细。
        monkeypatch.setattr(pdf, "_MAX_PATHS", 40, raising=False)
        assert _probe(doc, tmp_path)["unreadable_pages"] == [1, 2, 3]
        monkeypatch.setattr(pdf, "_MAX_PATHS", 39)
        monkeypatch.setattr(pymupdf.Page, "get_cdrawings", unexpected)
        assert "unreadable_pages" not in _probe(doc, tmp_path)
