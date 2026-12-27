import pymupdf
import pytest

from translate_engine.covers import _rows, tighten

# 页高 200：上面一段原文，右边是填写横线；下面一段深色底
WIDE, TEXT = (20, 100, 180, 190), (20, 160, 60, 175)
DARK, WHITE = (20, 20, 180, 60), (20, 40, 90, 52)


def _rect(box):
    x0, y0, x1, y1 = box
    return f"{x0} {y0} {x1 - x0} {y1 - y0} re f\n"


@pytest.fixture
def scan(tmp_path):
    """和上游的写法一样：底图、同色底色块、译文，都在同一个内容流里。"""
    out = tmp_path / "mono.pdf"
    with pymupdf.open() as d:
        page = d.new_page(width=200, height=200)
        page.insert_text((22, 36), "Buyer", fontsize=12)  # y=164，在原文的框里
        page.insert_text((22, 60), "second line", fontsize=12)  # y=140，超出原文的框
        xref = page.get_contents()[0]
        text = d.xref_stream(xref)
        body = f"0 0 1 rg {_rect((100, 150, 170, 151))}"
        body += f"q 1 g 1 G\n{_rect(WIDE)}Q\nq 0.2 0.2 0.2 rg 0.2 0.2 0.2 RG\n{_rect(DARK)}Q\n"
        d.update_stream(xref, body.encode() + text)
        d.save(out)
    return out


@pytest.fixture
def source(tmp_path):
    """排版前的文件。字比段的框大，底边超出去。"""
    out = tmp_path / "source.pdf"
    with pymupdf.open() as d:
        page = d.new_page(width=200, height=200)
        page.insert_text((22, 39), "Kj", fontsize=20)  # 基线 y=161，下沿到 156
        d.save(out)
    return out


def _dark(path, x, y):
    """PDF 坐标处是不是还看得见那条蓝线。"""
    with pymupdf.open(path) as d:
        pix = d[0].get_pixmap(dpi=72)
        return pix.pixel(x, 199 - y)[:2] != (255, 255)


def test_只盖原文和译文占的行_横线留着(scan, source):
    assert not _dark(scan, 150, 150)
    assert tighten(scan, source, [[TEXT, WHITE]]) == 2
    assert _dark(scan, 150, 150)
    with pymupdf.open(scan) as d:
        covers = [g["rect"] for g in d[0].get_drawings()]
        cover = lambda x, y: any(pymupdf.Point(x, 200 - y) in r for r in covers[1:])
        # 原文的四角、超出原文的第二行都要盖住
        assert all(cover(x, y) for x in (20, 60) for y in (160, 175))
        assert cover(30, 142)
        # 大字超出段框的底边
        assert cover(30, 157)
        assert not cover(150, 120)
        assert {tuple(round(c, 1) for c in g["fill"]) for g in d[0].get_drawings()} == {
            (0.0, 0.0, 1.0),
            (1.0, 1.0, 1.0),
            (0.2, 0.2, 0.2),
        }
        assert "second line" in d[0].get_text()


def test_里面没有原文的色块不动(scan, source):
    before = scan.read_bytes()
    assert tighten(scan, source, [[(0, 0, 50, 50)]]) == 0
    assert scan.read_bytes() == before


def test_同一行隔得远的两段字不合成一块_中间的印章留着():
    left, right = pymupdf.Rect(20, 100, 60, 112), pymupdf.Rect(140, 100, 180, 112)
    assert _rows([left, right]) == [left, right]
    # 右边那段稍高一点会先排到前面，左右颠倒了也不能合
    higher = pymupdf.Rect(140, 100.25, 180, 112.25)
    assert _rows([left, higher]) == [higher, left]
    # 逐字排的相邻字照样合成一行
    a, b = pymupdf.Rect(20, 100, 32, 112), pymupdf.Rect(33, 100, 45, 112)
    assert _rows([a, b]) == [a | b]
