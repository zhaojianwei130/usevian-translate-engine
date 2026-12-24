"""解析再回填，走完整作业。要加载版面模型，用 pytest -m model 单独运行。"""

import sys
from collections import Counter
from pathlib import Path

import pymupdf
import pytest
from jobs import fake, load, run_job

from translate_engine import contract
from translate_engine.model import EngineError
from translate_engine.pdf import page_box

pytestmark = pytest.mark.model
PARSE = {"chunk_pages": 2}
SAME = "Read the manual before you start the pump."


@pytest.fixture(scope="module")
def parsed(tmp_path_factory):
    from conftest import BODY, add_text

    d = tmp_path_factory.mktemp("doc")
    doc = pymupdf.open()
    for n in (1, 2, 3):
        page = doc.new_page()
        y = 72 + add_text(page, 72, f"Section {n}. Maintenance", 16, "hebo") + 90
        y += add_text(page, y, f"Item {n}. " + BODY * 2) + 24
        add_text(page, y, SAME)
    doc.set_toc([[1, f"Section {n}", n] for n in (1, 2, 3)])
    doc.save(d / "a.pdf")
    _, out = run_job(d, d / "a.pdf", "extract", PARSE)
    return d / "a.pdf", load(out / "segments.json")


@pytest.fixture(scope="module")
def items(parsed):
    return {s["id"]: fake(s, n) for n, s in enumerate(parsed[1]["segments"]) if not s["skip"]}


def refill(parsed, tmp_path, items, segments=None, **render):
    pdf, data = parsed
    _, out = run_job(tmp_path, pdf, "render", PARSE, segments or data, items, **render)
    return out, load(out / "layout.json")


def flat(page):
    return "".join(page.get_text().split())


def test_段清单(parsed):
    data = parsed[1]
    assert [(c["first_page"], c["last_page"]) for c in data["chunks"]] == [(1, 2), (3, 3)]
    # 读得回来就说明编号、次序、摘要、外框都合规
    contract.read_segments(data, data["extraction_digest"])
    assert [s["page"] for s in data["segments"] if s["source"] == SAME] == [1, 2, 3]
    for s in data["segments"]:
        x, y, x2, y2 = s["bbox"]
        assert 0 <= x < x2 <= 612 and 0 <= y < y2 <= 792


def test_每段放进自己的译文_相同原文也能不同_目录跟着页码(parsed, items, tmp_path):
    out, layout = refill(parsed, tmp_path, items, outputs=["mono", "dual"])
    assert [i["id"] for i in layout["items"]] == [s["id"] for s in parsed[1]["segments"]]
    placed = {i["id"]: i["placed_sha256"] for i in layout["items"] if i["status"] == "translated"}
    assert placed == {i: contract.sha256(t) for i, t in items.items()}
    with pymupdf.open(out / "mono.pdf") as d, pymupdf.open(out / "dual.pdf") as dual:
        assert d.page_count == dual.page_count == 3
        assert dual[0].rect.width > d[0].rect.width * 1.9
        assert [t[2] for t in d.get_toc()] == [1, 2, 3]
        text = [flat(p) for p in d]
        for s in parsed[1]["segments"]:
            if s["source"] == SAME:
                mark = items[s["id"]].split("译")[0]
                assert [mark in t for t in text] == [s["page"] == n for n in (1, 2, 3)]


def test_只输出一页_只有这一页的译文(parsed, items, tmp_path):
    out, layout = refill(parsed, tmp_path, items, pages=[2])
    mine = [s["id"] for s in parsed[1]["segments"] if s["page"] == 2]
    assert [i["id"] for i in layout["items"]] == mine
    assert sorted(p.name for p in out.iterdir()) == ["layout.json", "mono.pdf"]
    assert [p["page"] for p in layout["pages"]] == [2]
    with pymupdf.open(out / "mono.pdf") as d:
        assert d.page_count == 1
        for i, t in items.items():
            assert (t.split("译")[0] in flat(d[0])) == (i in mine)


def test_交替页_原文和译文各占一页_目录指向每组第一页(parsed, items, tmp_path):
    out, _ = refill(parsed, tmp_path, items, outputs=["dual"], dual_mode="alternating")
    with pymupdf.open(out / "dual.pdf") as d:
        assert d.page_count == 6
        assert [t[2] for t in d.get_toc()] == [1, 3, 5]
        assert [SAME.replace(" ", "") in flat(p) for p in d] == [True, False] * 3


def test_没给译文的保留原文_占位符不符的退回原文(parsed, tmp_path):
    a, b, c = (s["id"] for s in parsed[1]["segments"] if s["source"] == SAME)
    out, layout = refill(
        parsed, tmp_path, {a: "启动水泵前请先阅读说明书内容。", b: "多了一个 {v9} 占位符"}
    )
    status = {i["id"]: i["status"] for i in layout["items"]}
    assert (status[a], status[b], status[c]) == ("translated", "rejected", "untranslated")
    assert Counter(status.values())["translated"] == 1
    with pymupdf.open(out / "mono.pdf") as d:
        assert [SAME in p.get_text() for p in d] == [False, True, True]


def test_目录的长点线_译了的放得回去_没译的一个点不少(tmp_path):
    from conftest import add_text

    doc = pymupdf.open()
    page = doc.new_page()
    titles = ["Summary of the inspection", "Pump maintenance", "Valve replacement"]
    for n, title in enumerate(titles):
        add_text(page, 90 + n * 60, title + " ." * 35 + f" {n + 1}")
    doc.save(tmp_path / "toc.pdf")
    parsed = tmp_path / "toc.pdf", load(
        run_job(tmp_path, tmp_path / "toc.pdf", "extract", PARSE)[1] / "segments.json"
    )
    segments = [s for s in parsed[1]["segments"] if not s["skip"]]
    assert len(segments) == 3
    assert all(" ." * 30 in s["source"] for s in segments)
    # 译文照抄点线，模型多半这样译；最后一条不给译文
    items = {
        s["id"]: f"第{n}条目录" + " ." * 35 + f" {n + 1}" for n, s in enumerate(segments[:2])
    }
    out, layout = refill(parsed, tmp_path, items)
    status = {i["id"]: i["status"] for i in layout["items"]}
    assert [status[s["id"]] for s in segments] == ["translated", "translated", "untranslated"]
    placed = {i["id"]: i["placed_sha256"] for i in layout["items"]}
    assert all(placed[i] == contract.sha256(t) for i, t in items.items())
    with pymupdf.open(out / "mono.pdf") as d:
        text = flat(d[0])
    assert "第0条目录......1" in text
    assert "Valvereplacement" + "." * 35 + "3" in text


def test_清单与文件对不上时整个失败(parsed, tmp_path):
    data = parsed[1]
    changed = [
        s | {"source": SAME + "x", "source_sha256": contract.sha256(SAME + "x")}
        if s["source"] == SAME else s
        for s in data["segments"]
    ]
    with pytest.raises(EngineError, match="segmentation_drift"):
        refill(parsed, tmp_path, {}, data | {"segments": changed})


def test_清单的分块不对或译文编号不存在_不开始排版(parsed, tmp_path):
    one = [{"index": 0, "first_page": 1, "last_page": 3}]
    for segments, items in ((parsed[1] | {"chunks": one}, {}), (None, {"p9-1": "译文"})):
        with pytest.raises(EngineError, match="invalid_job"):
            refill(parsed, tmp_path, items, segments)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("upright", [True, False])
def test_旋转页给出输出页的框_外框能从原文换算过去(tmp_path, rotation, upright):
    sys.path.insert(0, str(Path(__file__).parents[1] / "schema" / "vectors"))
    from verify import turned

    # 文字按显示方向正着写，或者固定横着写（旋转后反而侧着，引擎不摆正）
    turn = rotation if upright else 0
    src = tmp_path / "r.pdf"
    with pymupdf.open() as d:
        page = d.new_page()
        for n, size in enumerate((16, 10, 10)):
            at = {0: (150, 250 + 90 * n), 90: (250 + 90 * n, 600),
                  180: (450, 500 - 90 * n), 270: (450 - 90 * n, 200)}[turn]
            page.insert_text(at, f"Paragraph {n} starts here.", fontsize=size, rotate=turn)
        # 裁剪框四边留的宽度都不同：绕可见范围转和绕 MediaBox 转，结果不一样
        d.xref_set_key(page.xref, "MediaBox", "[-20 -30 640 842]")
        d.xref_set_key(page.xref, "CropBox", "[10 20 600 790]")
        d.xref_set_key(page.xref, "Rotate", str(rotation))
        d.save(src)
    _, out = run_job(tmp_path, src, "extract")
    data = load(out / "segments.json")
    # 译文与原文相同，排版后的外框就该在原处
    same = {s["id"]: s["source"] for s in data["segments"] if not s["skip"]}
    assert len(same) == 3
    _, out = run_job(tmp_path, src, "render", None, data, same, lang_out="en")
    layout = load(out / "layout.json")
    (shown,) = layout["pages"]
    assert (shown["page"], shown["rotation"]) == (1, 0 if upright else rotation)
    with pymupdf.open(out / "mono.pdf") as d:
        assert shown["box"] == pytest.approx(page_box(d[0]), abs=0.01)
        assert shown["rotation"] == d[0].rotation
    placed = {i["id"]: i["bbox"] for i in layout["items"]}
    for s in data["segments"]:
        assert turned(s["bbox"], data["pages"][0], shown) == pytest.approx(placed[s["id"]], abs=0.05)
