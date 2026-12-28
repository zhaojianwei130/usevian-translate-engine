"""上游补丁（patches/）的回归测试。没装打过补丁的 BabelDOC 时整个文件跳过，不冒充通过。"""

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


# 浏览器打印的列表，圆点是画的，文字里没有符号。各项另写，免得和第一页的列表同文
DRAWN = [
    "Close the inlet valve before the pump is moved.",
    "Drain the casing and keep the water that is collected there, because the\n"
    "laboratory needs it for the wear test.",
    "Lift the motor with two people.",
    "Store the parts in a dry room.",
]
# 只有一行旁边有图形，不是列表
MARKED = [
    "The pressure rises slowly at first and then stays at the same level for most of the day,",
    "which is why the operator reads the gauge only twice in each shift and writes down both",
    "values in the log book that is kept next to the control panel.",
]


def drawn(page):
    y = write(page, 72, 72, ["Prepare the pump for transport in the following order."])
    for item in DRAWN:
        page.draw_circle((80, y - 3.5), 1.6, color=None, fill=(0, 0, 0))
        y = write(page, 92, y, item.split("\n"))
    y += 24
    page.draw_circle((64, y + 14 - 3.5), 1.6, color=None, fill=(0, 0, 0))
    y = write(page, 72, y, MARKED) + 24
    # 蓝色书名恰好在行尾结束，下一行接正文
    first = "The full procedure is described in the printed copy of the "
    page.insert_text((72, y), first, fontsize=11, fontname="tiro")
    x = 72 + pymupdf.get_text_length(first, "tiro", 11)
    page.insert_text((x, y), "Pump Transport Guide", fontsize=11, fontname="tiit", color=(0, 0, 1))
    write(page, 72, y + 14, ["which every operator receives on the first day of the training course."])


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
    drawn(doc.new_page())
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


def test_圆点是画出来的列表也逐项成段(parsed):
    sources = [re.sub(r"\s+", " ", s["source"]) for s in parsed[1]["segments"] if s["page"] == 3]
    wanted = [s.replace("\n", " ") for s in DRAWN]
    assert [s for s in sources if s in wanted] == wanted


def test_只有一行旁边有图形的段不拆开(parsed):
    assert find(parsed, MARKED[0])["source"] == " ".join(MARKED)


def test_样式在行尾结束时_与下一行之间有空格(parsed):
    [found] = [s["source"] for s in parsed[1]["segments"] if "Pump Transport Guide" in s["source"]]
    assert "Pump Transport Guide</style>" in found
    assert "Transport Guide which every operator" in re.sub(r"</?style[^>]*>", "", found)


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


def test_扫描件里认出来的符号当文字_不当公式原样保留(tmp_path):
    # 文字层看不见，用的是没有字形的占位字体；当公式保留的话，译文页上会印出黑块
    texts = [
        "The ring has the density ρ and the clearance doubles when the value of k = 0.04 is",
        "reached, so the operator notes the coefficient ζ in the log book after every shift and",
        "compares it with the value that was measured on the first day.",
        "• Check the gauge before the start of every shift.",
        "• Close the valve when the shift is over.",
    ]
    doc = pymupdf.open()
    page = doc.new_page()
    font = pymupdf.Font("cjk")
    writer = pymupdf.TextWriter(page.rect)
    for i, text in enumerate(texts):
        writer.append((72, 100 + 16 * i + 20 * (i > 2)), text, font=font, fontsize=11)
    writer.write_text(page, render_mode=3)
    doc.save(tmp_path / "scan.pdf")
    _, out = run_job(tmp_path, tmp_path / "scan.pdf", "extract", {"ocr_mode": "on"})
    sources = [re.sub(r"\s+", " ", s["source"]) for s in load(out / "segments.json")["segments"]]
    assert not [s for s in sources if re.search(r"\{v\d+\}", s)]
    assert {"ρ", "=", "ζ"} <= set("".join(sources))
    assert [s for s in sources if s.startswith("•")] == texts[3:]


def test_译文字体跟随原文_无衬线的排成黑体_衬线的仍是宋体(tmp_path):
    # 上游只认得带 OS/2 表的无衬线字体，Helvetica 这类 Type 1 字体一律当衬线，译文就成了宋体
    fonts = {
        "helv": ("The pump must be inspected before every start.", "Sans"),
        "hebo": ("Close the inlet valve when the shift is over.", "Sans"),
        "sans": ("The operator records the pressure in the log book.", "Sans"),
        "tiro": ("The laboratory keeps the worn rings for one year.", "Serif"),
        "roman": ("The spare parts are stored in a dry and clean room.", "Serif"),
    }
    doc = pymupdf.open()
    page = doc.new_page()
    # 嵌进文件的字体走另一条路，与不嵌入的标准字体分开试
    page.insert_font(fontname="sans", fontbuffer=pymupdf.Font("helv").buffer)
    page.insert_font(fontname="roman", fontbuffer=pymupdf.Font("tiro").buffer)
    for i, (font, (text, _)) in enumerate(fonts.items()):
        page.insert_text((72, 100 + 60 * i), text, fontsize=11, fontname=font)
    doc.save(tmp_path / "fonts.pdf")
    _, out = run_job(tmp_path, tmp_path / "fonts.pdf", "extract")
    segments = load(out / "segments.json")
    ids = {s["source"]: s["id"] for s in segments["segments"]}
    names = dict(zip(fonts, "甲乙丙丁戊", strict=True))
    items = {ids[text]: f"译文{names[font]}" for font, (text, _) in fonts.items()}
    _, out = run_job(tmp_path, tmp_path / "fonts.pdf", "render", None, segments, items)
    with pymupdf.open(out / "mono.pdf") as d:
        spans = [
            s
            for b in d[0].get_text("dict")["blocks"]
            for line in b.get("lines", [])
            for s in line["spans"]
        ]
    used = {f: next(s["font"] for s in spans if names[f] in s["text"]) for f in fonts}
    assert {f: "Serif" if "Serif" in n else "Sans" for f, n in used.items()} == {
        f: kind for f, (_, kind) in fonts.items()
    }, used


@pytest.fixture(scope="module")
def 数值样本(tmp_path_factory):
    from translate_engine import upstream

    d = tmp_path_factory.mktemp("numbers")
    path = d / "numbers.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        # 嵌入字形轮廓，让低矮的标点和数字在回退行里得到不同高度的可见框。
        for name, font in (("body", "helv"), ("mark", "tiro")):
            page.insert_font(fontname=name, fontbuffer=pymupdf.Font(font).buffer)

        def write_parts(x, y, *parts):
            for i, part in enumerate(parts):
                font = "mark" if i % 2 else "body"
                page.insert_text((x, y), part, fontname=font, fontsize=12)
                x += pymupdf.get_text_length(part, "tiro" if i % 2 else "helv", 12)

        write_parts(60, 70, "Total 400", ",", "000 USD")
        write_parts(60, 115, "Call 800", "-", "772", "-", "1213")
        write_parts(60, 160, "Depth 36", ".", "75 mm")
        write_parts(60, 205, "Rate 12", ".", "5", "%")
        write_parts(60, 250, "Price ", "$", "37", ",", "500")
        write_parts(60, 295, "Fee 120", "£")
        write_parts(60, 350, "531")
        write_parts(190, 350, "246")
        page.draw_line((150, 325), (150, 365))
        write_parts(60, 400, "7.")
        write_parts(125, 400, "Inspect the valve")
        write_parts(60, 450, "915")
        write_parts(125, 450, ".................")
        write_parts(300, 450, "81")
        write_parts(60, 500, "Read x")
        page.insert_text((97, 504), "2", fontsize=7, fontname="body")
        write_parts(102, 500, " before testing.")
        doc.save(path)

    # 只测没有正文识别框覆盖的区域，避免模型把整行罩住而掩盖回退分段错误。
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upstream, "_snap", lambda page, result: setattr(result, "boxes", []))
        _, out = run_job(d, path, "extract")
        yield d, path, load(out / "segments.json")


@pytest.mark.parametrize("number", ["400,000", "800-772-1213", "36.75", "12.5%", "$37,500", "120£"])
def test_数值的标点和单位不能另起一段(数值样本, number):
    segments = 数值样本[2]["segments"]
    assert sum(number in s["source"] for s in segments) == 1


def test_数值不能跨格跨编号或吞掉点线和下标(数值样本):
    sources = [s["source"] for s in 数值样本[2]["segments"]]
    assert {"531", "246", "Inspect the valve", "915", "81"} <= set(sources)
    assert any(s.startswith("7") and "Inspect" not in s for s in sources)
    assert any(re.fullmatch(r"[. ]{3,}", s) for s in sources)
    assert any("Read" in s and re.search(r"\{v\d+\}", s) for s in sources)


def test_数值两遍切段相同且两条译文各回原位(数值样本):
    d, path, data = 数值样本
    items = {}
    for number, text in [("400,000", "金额 400,000"), ("800-772-1213", "电话 800-772-1213")]:
        [segment] = [s for s in data["segments"] if number in s["source"]]
        items[segment["id"]] = text
    _, out = run_job(d, path, "render", None, data, items)
    status = {i["id"]: i["status"] for i in load(out / "layout.json")["items"]}
    assert all(status[i] == "translated" for i in items)
    with pymupdf.open(out / "mono.pdf") as doc:
        for y, number in [(70, "400,000"), (115, "800-772-1213")]:
            assert number in doc[0].get_text(clip=(50, y - 20, 250, y + 10))


def test_数值紧随圆点时千分位前的数字也要交给翻译(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np
    from translate_engine import upstream

    # 强制在同一正文框里，单独验证公式识别，避免回退行分错掩盖原因。
    def text_boxes(page, result):
        result.names = ["plain text"]
        result.boxes = [
            SimpleNamespace(xyxy=[40, y - 25, 400, y + 10], conf=np.float32(1), cls=0)
            for y in (70, 120)
        ]

    path = tmp_path / "bullet.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_font(fontname="body", fontbuffer=pymupdf.Font("helv").buffer)
        page.insert_text((60, 70), "•  768,700 USD for joint returns", fontname="body", fontsize=12)
        # 方括号里的逗号属于表达式，不能随圆点后的金额一起解开。
        page.insert_text((60, 120), "Check x+[32,200] first", fontname="body", fontsize=12)
        doc.save(path)
    monkeypatch.setattr(upstream, "_snap", text_boxes)
    _, out = run_job(tmp_path, path, "extract")
    segments = load(out / "segments.json")["segments"]
    [item] = [s for s in segments if "joint" in s["source"]]
    assert item["skip"] is None
    assert "768,700 USD" in item["source"]
    assert re.search(r"\{v\d+\}", item["source"])  # 圆点本身仍按原字形保留
    [formula] = [s["source"] for s in segments if "Check" in s["source"]]
    assert re.search(r"\{v\d+\}", formula)
    assert "32,200" not in formula


def test_数值间的竖线即使很近也要挡住合并(tmp_path, monkeypatch):
    from translate_engine import upstream

    path = tmp_path / "cells.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_font(fontname="body", fontbuffer=pymupdf.Font("helv").buffer)
        page.insert_text((60, 70), "Row 42.", fontname="body", fontsize=12)
        x = 60 + pymupdf.get_text_length("Row 42.", "helv", 12)
        page.draw_line((x + 0.3, 52), (x + 0.3, 76), width=0.2)
        page.insert_text((x + 0.6, 70), "85", fontname="body", fontsize=12)
        doc.save(path)
    monkeypatch.setattr(upstream, "_snap", lambda page, result: setattr(result, "boxes", []))
    _, out = run_job(tmp_path, path, "extract")
    sources = [s["source"] for s in load(out / "segments.json")["segments"]]
    assert any("42" in s for s in sources)
    assert any("85" in s for s in sources)
    assert all("42" not in s or "85" not in s for s in sources)
