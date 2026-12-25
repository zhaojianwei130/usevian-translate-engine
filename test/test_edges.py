"""把切在单词中间的识别框扩到整个单词。前两组坐标取自一份政府宣传册的识别结果。"""

from types import SimpleNamespace

import pymupdf
import pytest
from translate_engine.edges import whole_words

TITLE = (127.1, 38.4, 497.9, 58.9)
FIRST = (108.3, 36.0, 212.0, 61.0)  # Examinations,
LAST = (430.0, 36.0, 503.7, 61.0)  # Refunds


def widen(box, words, *others, text=None):
    boxes = [box, *others]
    return whole_words(boxes, text or [True] * len(boxes), words)[0]


def test_首字母和末字母落在框外时_框扩到整个单词():
    assert widen(TITLE, [FIRST, (220, 36, 300, 61), LAST]) == (108.3, 38.4, 503.7, 58.9)


def test_单词都在框里时_框不变():
    assert widen(TITLE, [(130, 36, 212, 61)]) == TITLE


@pytest.mark.parametrize(
    "word",
    [
        (60.0, 36.0, 212.0, 61.0),  # 伸出去的比一个半字高还多
        (108.3, 36.0, 130.0, 61.0),  # 大半在框外，是旁边的词
        (108.3, 70.0, 212.0, 95.0),  # 在下一行
    ],
)
def test_不是被切开的单词_框不变(word):
    assert widen(TITLE, [word]) == TITLE


def test_伸出去的地方有别的框_不去占():
    assert widen(TITLE, [FIRST], (40, 30, 115, 70)) == TITLE


def test_表格和图的框不动():
    assert widen(TITLE, [FIRST], text=[False]) == TITLE


def _snapped(rotation):
    upstream = pytest.importorskip("translate_engine.upstream")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((108, 56), "Examinations and Refunds", fontsize=18, fontname="helv")
    page.set_rotation(rotation)
    x0, _, x1, _ = page.search_for("Examinations and Refunds")[0]
    box = SimpleNamespace(xyxy=[x0 + 14, 40.0, x1 - 6, 60.0], cls=0.0)
    upstream._snap(page, SimpleNamespace(boxes=[box], names={0: "title"}))
    return box.xyxy, x0, x1


def test_按页面上的文字补齐():
    xyxy, x0, x1 = _snapped(0)
    assert xyxy[0] == pytest.approx(x0, abs=0.1)
    assert xyxy[2] == pytest.approx(x1, abs=0.1)
    assert xyxy[1::2] == [40.0, 60.0]


def test_转过的页不动():
    xyxy, x0, _ = _snapped(90)
    assert xyxy[0] == x0 + 14
