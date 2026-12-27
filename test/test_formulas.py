"""排版后核对独立公式还在不在。不加载版面模型，PDF 现场生成。"""

import pymupdf
import pytest

from translate_engine.model import Region
from translate_engine.render import _formulas

# PDF 坐标（y 向上），页高 200
BOX = (40, 80, 160, 120)


def _page(
    path, *, drawn=False, text=None, rotation=0, color=(0, 0, 0), ground=None, crop=None
):
    with pymupdf.open() as d:
        page = d.new_page(width=200, height=200)
        if ground:
            page.draw_rect(page.rect, color=ground, fill=ground)
        if drawn:
            # 用线条画的公式：分数线和根号，没有一个字符
            shape = page.new_shape()
            shape.draw_line((50, 100), (150, 100))
            shape.draw_polyline([(50, 110), (60, 118), (70, 85), (150, 85)])
            shape.finish(color=color, width=1.5)
            shape.commit()
        if text:
            page.insert_text((50, 105), text, fontsize=14)
        if crop:
            page.set_cropbox(pymupdf.Rect(crop))
        # 内容按未旋转的坐标画好，再设旋转属性：和原文件里转过的页一样
        page.set_rotation(rotation)
        d.save(path)
    return path


def test_画出来的公式_还在才算保留(tmp_path):
    source = _page(tmp_path / "source.pdf", drawn=True)
    kept = _page(tmp_path / "kept.pdf", drawn=True)
    gone = _page(tmp_path / "gone.pdf")
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, kept, 1, formula) == formula
    # 取不到字符时空集合减什么都是空，以前会把消失的公式也算成保留
    assert _formulas(source, gone, 1, formula) == []


def test_旋转页上画出来的公式_不会因为坐标转向而算成丢了(tmp_path):
    source = _page(tmp_path / "source.pdf", drawn=True, rotation=90)
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula


@pytest.mark.parametrize(
    "color,ground", [((0.7, 0.7, 0.7), None), ((1, 1, 1), (0.1, 0.1, 0.3))], ids=["浅色线", "深色底"]
)
def test_浅色笔画和深色底上的公式也认得(tmp_path, color, ground):
    source = _page(tmp_path / "source.pdf", drawn=True, color=color, ground=ground)
    gone = _page(tmp_path / "gone.pdf", ground=ground)
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula
    assert _formulas(source, gone, 1, formula) == []


def test_很大的公式框降低分辨率核对(tmp_path, monkeypatch):
    import translate_engine.render as render

    monkeypatch.setattr(render, "INK_PIXELS", 10_000)
    source = _page(tmp_path / "source.pdf", drawn=True)
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula


def test_旋转又裁剪过的页上的公式_坐标对得上(tmp_path):
    # 裁剪框的左下角不在原点：PDF 坐标里留下 x 20～200、y 0～180
    source = _page(tmp_path / "source.pdf", drawn=True, rotation=90, crop=(20, 20, 200, 200))
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula
    gone = _page(tmp_path / "gone.pdf", rotation=90, crop=(20, 20, 200, 200))
    assert _formulas(source, gone, 1, formula) == []


def test_原来什么都没有的位置_不算保留(tmp_path):
    empty = _page(tmp_path / "empty.pdf")
    assert _formulas(empty, empty, 1, [Region(1, "formula", BOX)]) == []


def test_有字符的公式照旧按字符核对(tmp_path):
    source = _page(tmp_path / "source.pdf", text="x = a + b")
    moved = _page(tmp_path / "moved.pdf", text="x = a")
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula
    assert _formulas(source, moved, 1, formula) == []


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("drawn", [False, True], ids=["文字", "线条"])
def test_用户单位缩放后仍在正确位置核对公式(tmp_path, rotation, drawn):
    def make(name, present):
        path = tmp_path / name
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=200)
            if present:
                if drawn:
                    page.draw_line((50, 100), (150, 100))
                else:
                    page.insert_text((50, 105), "x = a + b")
            if rotation:
                page.set_cropbox(pymupdf.Rect(20, 20, 190, 180))
            page.set_rotation(rotation)
            doc.xref_set_key(page.xref, "UserUnit", "2")
            doc.save(path)
        return path

    source = make("source.pdf", True)
    gone = make("gone.pdf", False)
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula
    assert _formulas(source, gone, 1, formula) == []


@pytest.mark.parametrize("offset", [0, 0.25])
def test_低于一像素每英寸仍要在分配前限制公式像素数(monkeypatch, offset):
    from translate_engine.render import INK_PIXELS, _ink

    with pymupdf.open() as doc:
        page = doc.new_page(width=14400, height=14400)
        doc.xref_set_key(page.xref, "UserUnit", "10")
        page = doc.reload_page(page)
        box = pymupdf.Rect(offset, offset, 144000, 144000)
        original = page.get_pixmap

        def bounded(**kwargs):
            scale = kwargs.get("dpi", 72) / 72
            matrix = kwargs.get("matrix", pymupdf.Matrix(scale, scale))
            bounds = (kwargs["clip"] * matrix).irect
            assert bounds.width * bounds.height <= INK_PIXELS
            return original(**kwargs)

        monkeypatch.setattr(page, "get_pixmap", bounded)
        assert 0 < _ink(page, box).size <= INK_PIXELS
