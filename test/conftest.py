"""测试用的 PDF 都现场生成，内容自编，不依赖闭源仓库的样本。"""

import pymupdf
import pytest

BODY = (
    "The pump moves water from the lower tank to the upper tank. "
    "Check the seal ring every week and replace it when it is worn. "
)


def add_text(page, y, text, size=11, font="helv", x=72, width=450):
    box = pymupdf.Rect(x, y, x + width, y + 200)
    left = page.insert_textbox(box, text, fontsize=size, fontname=font)
    assert left >= 0, "测试文字放不下"
    return 200 - left


@pytest.fixture
def make_pdf(tmp_path):
    def make(pages=2, name="a.pdf", toc=True):
        doc = pymupdf.open()
        for n in range(1, pages + 1):
            page = doc.new_page()
            y = 72
            y += add_text(page, y, f"Section {n}. Maintenance", 16, "hebo") + 12
            for k in range(3):
                y += add_text(page, y, f"Item {n}-{k}. " + BODY * 2) + 10
            # 每页都有一段完全相同的话，用来检查相同原文能放不同译文
            add_text(page, y, "Read the manual before you start the pump.")
        if toc:
            doc.set_toc([[1, f"Section {n}", n] for n in range(1, pages + 1)])
        path = tmp_path / name
        doc.save(path)
        return path

    return make
