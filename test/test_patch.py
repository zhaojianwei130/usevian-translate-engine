"""上游补丁（patches/）修的四处。没装打过补丁的 BabelDOC 时整个文件跳过，不冒充通过。"""

import re
from importlib.metadata import version

import pymupdf
import pytest
from jobs import load, run_job

pytestmark = [
    pytest.mark.model,
    pytest.mark.skipif("usevian" not in version("babeldoc"), reason="装的是上游原版 BabelDOC"),
]
STEPS = [
    "Check the seal ring every 500 hours.",
    "Replace the ring when the clearance exceeds the limit that is given in the table\n"
    "of the maintenance manual for this model.",
    "Tighten the four casing bolts in a crosswise order.",
    "Record the results in the form.",
]
MARKS = {
    "数字": ["1.", "2.", "3.", "4."],
    "字母": ["a)", "b)", "c)", "d)"],
    "括号罗马数字": ["(i)", "(ii)", "(iii)", "(iv)"],
    "短横线": ["-"] * 4,
}
WRAPPED = [
    "The leakage flow grows with the clearance, and the measured values are given in table",
    "3. The next section explains how the wear rate was estimated from the running hours and",
    "- as far as the records allow - how the pressure changes the result. A low pressure makes",
    "the pump less efficient, so the operator should check the gauge before every start.",
]


def write(page, x, y, lines, size=11, font="tiro"):
    for line in lines:
        page.insert_text((x, y), line, fontsize=size, fontname=font)
        y += size * 1.27
    return y


def centered(page, y, lines, size, font="tibo"):
    for line in lines:
        width = pymupdf.get_text_length(line, fontname=font, fontsize=size)
        page.insert_text(((612 - width) / 2, y), line, fontsize=size, fontname=font)
        y += size * 1.27
    return y


@pytest.fixture(scope="module")
def parsed(tmp_path_factory):
    d = tmp_path_factory.mktemp("patch")
    doc = pymupdf.open()
    page = doc.new_page()
    y = write(page, 72, 72, ["Follow every step in the order given below."]) + 14
    for marks in MARKS.values():
        for mark, step in zip(marks, STEPS, strict=True):
            page.insert_text((72, y), mark, fontsize=11, fontname="tiro")
            y = write(page, 92, y, step.split("\n"))
        y += 18
    page = doc.new_page()
    y = centered(page, 90, ["Seal Wear in Small Centrifugal Pumps:", "A Layout Test Document"], 18)
    y = centered(page, y + 14, ["Example Author and Second Author"], 11, "tiro")
    y = write(page, 72, y + 24, WRAPPED) + 16
    y = write(page, 72, y, ["2. Model"], 13, "tibo") + 6
    # 蓝色书名跨行，译文里原样保留。只换斜体的话，上游不当作样式
    book = {"fontsize": 11, "fontname": "tiit", "color": (0, 0, 1)}
    page.insert_text((72, y), "The method follows the book ", fontsize=11, fontname="tiro")
    x = 72 + pymupdf.get_text_length("The method follows the book ", "tiro", 11)
    page.insert_text((x, y), "Handbook of Small Water Pumps and Their", **book)
    page.insert_text((72, y + 14), "Maintenance", **book)
    x = 72 + pymupdf.get_text_length("Maintenance", "tiit", 11)
    page.insert_text((x, y + 14), ", which was printed for this test only.", fontsize=11, fontname="tiro")
    doc.save(d / "a.pdf")
    _, out = run_job(d, d / "a.pdf", "extract")
    return d / "a.pdf", load(out / "segments.json")


def find(parsed, start):
    found = [s for s in parsed[1]["segments"] if s["source"].startswith(start)]
    assert len(found) == 1, (start, [s["source"] for s in parsed[1]["segments"]])
    return found[0]


@pytest.mark.parametrize("kind", MARKS)
def test_列表项各自成段(parsed, kind):
    sources = [re.sub(r"\s+", " ", s["source"]) for s in parsed[1]["segments"] if s["page"] == 1]
    wanted = [f"{m} {s}".replace("\n", " ") for m, s in zip(MARKS[kind], STEPS, strict=True)]
    assert [s for s in sources if s in wanted] == wanted


def test_换行后恰好以编号或短横线开头的正文不拆开(parsed):
    assert find(parsed, WRAPPED[0])["source"] == " ".join(WRAPPED)


@pytest.fixture(scope="module")
def page(parsed, tmp_path_factory):
    segments = parsed[1]["segments"]
    [book] = [s for s in segments if "The method follows" in s["source"]]
    assert "Their Maintenance</style>" in book["source"]
    # 只译两侧，样式占位符和书名不动
    kept = book["source"].replace("The method follows the book ", "方法依据")
    kept = kept.replace(", which was printed for this test only.", "一书，该书只为本次测试印制。")
    items = {
        find(parsed, "Seal Wear")["id"]: "小型离心泵的密封磨损：版面测试文档",
        find(parsed, "Example Author")["id"]: "示例作者与第二作者",
        find(parsed, "2. Model")["id"]: "2. 模型",
        find(parsed, WRAPPED[0])["id"]: "泄漏量随间隙 clearance 增大，实测值见表，"
        + "其中 including the maintenance interval 与 efficiency 一并列出，" * 5,
        book["id"]: kept,
    }
    assert set(items) <= {s["id"] for s in segments}
    _, out = run_job(
        tmp_path_factory.mktemp("render"), parsed[0], "render", None, parsed[1], items, pages=[2]
    )
    status = {i["id"]: i["status"] for i in load(out / "layout.json")["items"]}
    assert {status[i] for i in items} == {"translated"}
    with pymupdf.open(out / "mono.pdf") as d:
        yield d[0]


def lines(page):
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            yield "".join(s["text"] for s in line["spans"]), pymupdf.Rect(line["bbox"])


def test_居中的标题和作者行译后仍居中_左对齐的小标题不动(page):
    for words in ("小型离心泵", "示例作者"):
        boxes = [b for t, b in lines(page) if words in t]
        assert boxes and all(abs((b.x0 + b.x1) / 2 - 306) < 3 for b in boxes)
    assert [round(b.x0) for t, b in lines(page) if "模型" in t] == [72]


def test_行尾不拆开英文单词(page):
    allowed = set("clearance including the maintenance interval efficiency".split())
    text = " ".join(t for t, _ in lines(page) if re.search("[一-龥]", t) or t.split()[0] in allowed)
    text = text.split("泄漏量", 1)[1].split("2. 模型", 1)[0]
    assert set(re.findall(r"[A-Za-z]+", text)) == allowed


def test_原样保留的词组跨行处仍有空格(page):
    text = re.sub(r"\s+", " ", page.get_text())
    assert "Their Maintenance" in text
