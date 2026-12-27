"""排版后核对独立公式还在不在。不加载版面模型，PDF 现场生成。"""

import pymupdf

from translate_engine.model import Region
from translate_engine.render import _formulas

# PDF 坐标（y 向上），页高 200
BOX = (40, 80, 160, 120)


def _page(path, *, drawn=False, text=None, rotation=0):
    with pymupdf.open() as d:
        page = d.new_page(width=200, height=200)
        if drawn:
            # 用线条画的公式：分数线和根号，没有一个字符
            shape = page.new_shape()
            shape.draw_line((50, 100), (150, 100))
            shape.draw_polyline([(50, 110), (60, 118), (70, 85), (150, 85)])
            shape.finish(color=(0, 0, 0), width=1.5)
            shape.commit()
        if text:
            page.insert_text((50, 105), text, fontsize=14)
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


def test_原来什么都没有的位置_不算保留(tmp_path):
    empty = _page(tmp_path / "empty.pdf")
    assert _formulas(empty, empty, 1, [Region(1, "formula", BOX)]) == []


def test_有字符的公式照旧按字符核对(tmp_path):
    source = _page(tmp_path / "source.pdf", text="x = a + b")
    moved = _page(tmp_path / "moved.pdf", text="x = a")
    formula = [Region(1, "formula", BOX)]
    assert _formulas(source, source, 1, formula) == formula
    assert _formulas(source, moved, 1, formula) == []
