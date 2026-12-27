import random

import pymupdf
import pytest

from translate_engine.model import EngineError
from translate_engine.pdf import (
    chunk_ranges,
    is_from_word,
    make_dual,
    merge,
    open_pdf,
    page_box,
    probe,
    write_chunk,
)


def test_探测普通文件(make_pdf):
    r = probe(make_pdf(3))
    assert r["page_count"] == 3
    assert r["encrypted"] is False
    assert r["scanned_pages"] == 0
    assert r["char_count"] > 500
    assert r["permissions"] == {"modify": True, "copy": True}


def test_要口令才能打开的文件_探测和打开都报加密(make_pdf, tmp_path):
    out = tmp_path / "locked.pdf"
    with pymupdf.open(make_pdf(1)) as d:
        d.save(out, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="test", owner_pw="test")
    for f in (probe, open_pdf):
        with pytest.raises(EngineError, match="encrypted"):
            f(out)


@pytest.mark.parametrize("data", [b"", b"not a pdf", b"%PDF-1.7\n%%EOF"])
def test_损坏文件(tmp_path, data):
    f = tmp_path / "bad.pdf"
    f.write_bytes(data)
    with pytest.raises(EngineError, match="corrupted"):
        probe(f)


def test_整页图片算扫描页_有文字的不算(make_pdf, tmp_path):
    with pymupdf.open(make_pdf(2)) as d:
        pix = d[0].get_pixmap(dpi=40)
        page = d.new_page()
        page.insert_image(page.rect, pixmap=pix)
        d.save(tmp_path / "scan.pdf")
    r = probe(tmp_path / "scan.pdf")
    assert (r["scanned_pages"], r["layered_pages"]) == (1, 0)


def _picture(make_pdf):
    with pymupdf.open(make_pdf(1)) as d:
        return d[0].get_pixmap(dpi=40)


LINE = "Text recognised by another program"


def test_识别过的扫描页_文字不可见或压在图下面都认(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    out = tmp_path / "searchable.pdf"
    with pymupdf.open(make_pdf(1)) as d:
        invisible = d.new_page()
        invisible.insert_image(invisible.rect, pixmap=pix)
        invisible.insert_text((72, 100), LINE, render_mode=3)
        beneath = d.new_page()
        beneath.insert_text((72, 100), LINE)
        beneath.insert_image(beneath.rect, pixmap=pix, overlay=True)
        d.save(out)
    r = probe(out)
    assert (r["page_count"], r["scanned_pages"], r["layered_pages"]) == (3, 0, 2)


def test_底图上面有看得见的文字_是普通页(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    out = tmp_path / "poster.pdf"
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_image(page.rect, pixmap=pix)
        page.insert_text((72, 100), LINE)
        # 只有小图、文字不可见的页也不算
        small = d.new_page()
        small.insert_image(pymupdf.Rect(72, 200, 172, 300), pixmap=pix)
        small.insert_text((72, 100), LINE, render_mode=3)
        d.save(out)
    r = probe(out)
    assert (r["scanned_pages"], r["layered_pages"]) == (0, 0)


def test_图在另一半_先写的字没被盖住_是普通页(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    out = tmp_path / "side.pdf"
    with pymupdf.open() as d:
        for left in (0, 0.4):
            page = d.new_page()
            w, h = page.rect.width, page.rect.height
            picture = pymupdf.Rect(w * left, 0, w, h)
            # 左边一栏字先写，随后画一张占大半页的图
            for k in range(8):
                page.insert_text((20, 100 + 20 * k), "Left column text", fontsize=10)
            page.insert_image(picture, pixmap=pix, keep_proportion=False, overlay=True)
        d.save(out)
    r = probe(out)
    # 第一页的图盖住了字，第二页的图在右边
    assert r["layered_pages"] == 1


def test_几张图拼成的扫描页_压在下面的字也算看不见(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    out = tmp_path / "tiles.pdf"
    with pymupdf.open() as d:
        page = d.new_page()
        w, h = page.rect.width, page.rect.height
        page.insert_text((72, h * 0.8), LINE)  # 在下面那张图的位置
        page.insert_image(pymupdf.Rect(0, 0, w, h * 0.6), pixmap=pix, keep_proportion=False)
        page.insert_image(pymupdf.Rect(0, h * 0.6, w, h), pixmap=pix, keep_proportion=False)
        d.save(out)
    assert probe(out)["layered_pages"] == 1


def test_字上面叠了透明的标志_仍是普通页(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    logo = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 4), True)
    logo.clear_with(0)  # 全透明
    out = tmp_path / "logo.pdf"
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_image(page.rect, pixmap=pix)
        page.insert_text((72, 100), LINE)
        page.insert_image(pymupdf.Rect(60, 80, 400, 110), pixmap=logo, overlay=True)
        d.save(out)
    assert probe(out)["layered_pages"] == 0


def test_裁剪框外的字不算看得见(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    out = tmp_path / "cropped.pdf"
    with pymupdf.open() as d:
        page = d.new_page(width=1200, height=792)
        page.insert_text((50, 100), LINE)  # 裁掉的左半边
        page.insert_text((650, 100), LINE)  # 留下的右半边，随后被图盖住
        page.insert_image(pymupdf.Rect(600, 0, 1200, 792), pixmap=pix, overlay=True)
        page.set_cropbox(pymupdf.Rect(600, 0, 1200, 792))
        d.save(out)
    assert probe(out)["layered_pages"] == 1


@pytest.mark.parametrize(
    ("creator", "producer", "want"),
    [
        ("Microsoft® Word 2019", "Microsoft® Word 2019", True),
        ("Microsoft Office Word 2007", "", True),
        ("Microsoft Word", "macOS Version 14.1 Quartz PDFContext", True),
        ("Word", "macOS Version 14.1 Quartz PDFContext", True),
        ("Acrobat PDFMaker 11 for Word", "Adobe PDF Library 11.0", True),
        ("WPS 文字", "", True),
        ("Writer", "LibreOffice 7.4", True),
        ("LaTeX with hyperref", "pdfTeX-1.40.25", False),
        ("Microsoft® Excel® 2019", "Microsoft® Excel® 2019", False),
        ("Acrobat PDFMaker 11 for PowerPoint", "Adobe PDF Library 11.0", False),
        ("WordPress", "mPDF 8.0", False),
        ("Adobe InDesign 17.0", "Adobe PDF Library 16.0", False),
        ("", "", False),
        (None, None, False),
    ],
)
def test_由_Word_导出(creator, producer, want):
    # 标题里写着 Word 不算
    meta = {"creator": creator, "producer": producer, "title": "Microsoft Word 使用手册"}
    assert is_from_word(meta) is want


def test_探测带出由_Word_导出(make_pdf, tmp_path):
    assert probe(make_pdf(1))["from_word"] is False
    with pymupdf.open(make_pdf(1)) as d:
        d.set_metadata({"creator": "Microsoft® Word 2019"})
        d.save(tmp_path / "word.pdf")
    assert probe(tmp_path / "word.pdf")["from_word"] is True


def test_切块边界():
    assert chunk_ranges(1, 20) == [(1, 1)]
    assert chunk_ranges(40, 20) == [(1, 20), (21, 40)]
    assert chunk_ranges(41, 20)[-1] == (41, 41)


def test_分块再合并_页数文字和目录不变(make_pdf, tmp_path):
    src = make_pdf(5)
    parts = []
    for n, (a, b) in enumerate(chunk_ranges(5, 2)):
        write_chunk(src, a, b, tmp_path / f"{n}.pdf")
        parts.append((tmp_path / f"{n}.pdf", list(range(b - a + 1))))
    out = tmp_path / "all.pdf"
    with pymupdf.open(src) as d:
        assert merge(parts, out, d.get_toc()) == 5
        with pymupdf.open(out) as m:
            assert [p.get_text() for p in m] == [p.get_text() for p in d]
            assert m.get_toc() == d.get_toc()


def test_合并时可以跳页(make_pdf, tmp_path):
    out = tmp_path / "some.pdf"
    assert merge([(make_pdf(5), [0, 2, 3])], out) == 3
    with pymupdf.open(out) as m:
        assert ["Section 1" in m[0].get_text(), "Section 3" in m[1].get_text()] == [True, True]


def test_各块重复的资源合并后只存一份(tmp_path):
    # 每块都各带一套相同的字体；不合并的话，长文件的译文会比原文大好几倍
    noise = pymupdf.Pixmap(pymupdf.csRGB, 200, 200, random.Random(1).randbytes(120_000), False)
    parts = []
    for n in range(4):
        with pymupdf.open() as d:
            d.new_page().insert_image((0, 0, 200, 200), pixmap=noise)
            d.save(tmp_path / f"{n}.pdf")
        parts.append((tmp_path / f"{n}.pdf", [0]))
    out = tmp_path / "all.pdf"
    assert merge(parts, out) == 4
    assert out.stat().st_size < 1.2 * parts[0][0].stat().st_size


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_靠旋转才正的页先摆正_外观不变_外框能换算回去(tmp_path, rotation):
    src, out = tmp_path / "r.pdf", tmp_path / "part.pdf"
    text = "Read the manual before you start."
    with pymupdf.open() as d:
        page = d.new_page()
        at = {90: (300, 600), 180: (400, 300), 270: (300, 200)}[rotation]
        page.insert_text(at, text, rotate=rotation)
        # 原点不在零，再加裁剪框：两者都曾让换算出错
        d.xref_set_key(page.xref, "MediaBox", "[-20 -30 640 842]")
        d.xref_set_key(page.xref, "CropBox", "[10 20 600 800]")
        d.xref_set_key(page.xref, "Rotate", str(rotation))
        d.save(src)
    turned = write_chunk(src, 1, 1, out)

    def place(page):
        box = page.search_for(text)[0]  # PyMuPDF 的文字坐标不随旋转属性变
        left, _, _, top = page_box(page)
        return (left + box.x0, top - box.y1, left + box.x1, top - box.y0)

    with pymupdf.open(src) as a, pymupdf.open(out) as b:
        assert b[0].rotation == 0
        assert b[0].get_text("dict")["blocks"][0]["lines"][0]["dir"] == (1, 0)
        assert b[0].rect == a[0].rect
        x, y = (p[0].get_pixmap(dpi=72).samples for p in (a, b))
        assert sum(abs(i - j) > 64 for i, j in zip(x, y, strict=True)) < len(x) / 1000
        assert turned[1].back(place(b[0])) == pytest.approx(place(a[0]), abs=0.6)


def test_旋转后显示成侧放的页不动它(tmp_path):
    src = tmp_path / "s.pdf"
    with pymupdf.open() as d:
        page = d.new_page()
        page.insert_text((72, 72), "Read the manual before you start.")
        page.set_rotation(90)
        d.save(src)
    assert write_chunk(src, 1, 1, tmp_path / "p.pdf") == {}


@pytest.mark.parametrize("first", [False, True])
def test_双语拼页_左右等高对齐_裁掉的内容不露出来(tmp_path, first):
    for name, word in (("a", "Original"), ("b", "Changed")):
        with pymupdf.open() as d:
            page = d.new_page()
            page.insert_text((100, 200), word)
            page.insert_text((100, 20), "CROPMARK")
            page.set_cropbox(pymupdf.Rect(50, 50, 550, 750))
            d.new_page()  # 空白页也要能拼
            d.save(tmp_path / f"{name}.pdf")
    out = tmp_path / "dual.pdf"
    make_dual(
        tmp_path / "a.pdf", tmp_path / "b.pdf", out, alternating=False, translated_first=first
    )
    with pymupdf.open(out) as d:
        assert d.page_count == 2
        assert (d[0].rect.width, d[0].rect.height) == (1000, 700)
        a, b = d[0].search_for("Original")[0], d[0].search_for("Changed")[0]
        assert (a.x0, b.x0) == pytest.approx((550, 50) if first else (50, 550), abs=0.1)
        assert a.y0 == pytest.approx(b.y0, abs=0.1)
        assert max(d[0].get_pixmap(clip=(0, 0, 1000, 60)).samples) == 255
        assert min(d[0].get_pixmap(clip=(0, 0, 1000, 60)).samples) == 255


def test_横长页面旋转后仍按未旋转的图片坐标判断遮挡(make_pdf, tmp_path):
    pix = _picture(make_pdf)
    out = tmp_path / "rotated.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=900, height=300)
        page.insert_text((450, 100), LINE)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        page.set_rotation(90)
        doc.save(out)
    assert probe(out)["layered_pages"] == 1


def test_不相交的小图只按文字行筛选一次():
    from types import SimpleNamespace
    from translate_engine.pdf import has_hidden_layer

    comparisons = 0

    class Edge(float):
        def __le__(self, x):
            nonlocal comparisons
            comparisons += 1
            return super().__le__(x)

    # 一大块文字压在最后的底图下，旁边的小图不该和每个字分别比较。
    rect = pymupdf.Rect(0, 0, 600, 800)
    images = [("fill-image", (Edge(500), 0, 510, 10))] * 100 + [("fill-image", tuple(rect))]
    span = {
        "seqno": 0,
        "type": 0,
        "bbox": (0, 0, 400, 10),
        "chars": [(65, 0, 0, (x, 0, x + 4, 10)) for x in range(0, 400, 4)],
    }
    page = SimpleNamespace(
        rect=rect,
        derotation_matrix=pymupdf.Identity,
        get_bboxlog=lambda: [("fill-text", span["bbox"]), *images],
        get_image_info=lambda: [{} for _ in images],
        get_texttrace=lambda: [span],
    )
    assert has_hidden_layer(page, 100)
    assert comparisons < 500


@pytest.mark.parametrize(
    "clip,hidden",
    [
        (b"320 0 60 200 re W n", False),
        (b"0 0 300 200 re W n", True),
        (b"0 0 400 200 re 0 70 300 60 re W* n", False),
    ],
)
def test_底图上方的小图只有裁剪后仍盖住正文才算遮挡(make_pdf, tmp_path, clip, hidden):
    pix = _picture(make_pdf)
    out = tmp_path / "clip.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=200)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        page.insert_text((50, 100), LINE)
        page.insert_image((20, 70, 380, 130), pixmap=pix, keep_proportion=False)
        ref = page.get_contents()[-1]
        doc.update_stream(ref, b"q " + clip + b" " + doc.xref_stream(ref) + b" Q")
        doc.save(out)
    assert probe(out)["layered_pages"] == int(hidden)


@pytest.mark.parametrize("rotation", [90, 180, 270])
@pytest.mark.parametrize("left,hidden", [(380, False), (180, True)])
def test_旋转且缩放的页面按实际裁剪范围判断遮挡(make_pdf, tmp_path, rotation, left, hidden):
    pix = _picture(make_pdf)
    out = tmp_path / "scaled.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=200)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        page.insert_text((200, 150), LINE)
        page.insert_image((180, 120, 400, 180), pixmap=pix, keep_proportion=False)
        ref = page.get_contents()[-1]
        clip = b"q %d 0 %d 200 re W n " % (left, 400 - left)
        doc.update_stream(ref, clip + doc.xref_stream(ref) + b" Q")
        page.set_rotation(rotation)
        doc.xref_set_key(page.xref, "UserUnit", "2")
        doc.save(out)
    assert probe(out)["layered_pages"] == int(hidden)


@pytest.mark.parametrize("hole", [False, True])
def test_整页图自己的不透明蒙版不影响遮挡判断但外层裁剪仍生效(tmp_path, hole):
    pix = pymupdf.Pixmap(pymupdf.csRGB, 8, 8, bytes([255]) * 8 * 8 * 4, True)
    path = tmp_path / "mask.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.insert_text((50, 100), LINE)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        if hole:
            ref = page.get_contents()[-1]
            clip = b"q 0 0 400 300 re 0 170 300 60 re W* n "
            doc.update_stream(ref, clip + doc.xref_stream(ref) + b" Q")
        doc.save(path)
    with pymupdf.open(path) as doc:
        assert doc[0].get_image_info()[0]["has-mask"]
        assert (min(doc[0].get_pixmap().samples) < 255) == hole
    assert probe(path)["layered_pages"] == int(not hole)


@pytest.mark.parametrize("matrix,hidden", [
    (b"240 240 -10 10 30 20", False),
    (b"240 0 25 30 20 220", True),
])
def test_斜图只在真正绘制的区域遮挡正文(tmp_path, matrix, hidden):
    path = tmp_path / "diagonal.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, 8, 8, bytes([255]) * 8 * 8 * 3, False)
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        page.insert_text((50, 60), LINE, fontsize=9)
        before = page.get_pixmap().samples
        page.insert_image(page.rect, pixmap=pix)
        ref = page.get_contents()[-1]
        name = page.get_images()[-1][7].encode()
        doc.update_stream(ref, b"q " + matrix + b" cm /" + name + b" Do Q")
        assert (before != page.get_pixmap().samples) == hidden
        doc.save(path)
    assert probe(path)["layered_pages"] == int(hidden)


@pytest.mark.parametrize("clip,hidden", [
    (b"1 .02 -.02 1 0 0 cm 0 0 400 300 re W n", True),
    # 窄斜条的外接框包含正文，但斜条本身在正文下方。恢复坐标后整页图仍受斜条裁剪。
    (b"1 1 -1 1 0 0 cm 0 0 260 10 re W n .5 -.5 .5 .5 0 0 cm", False),
])
def test_旋转后的矩形裁剪按实际区域判断遮挡(tmp_path, clip, hidden):
    path = tmp_path / "clip-rotated.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, 8, 8, bytes([255]) * 8 * 8 * 3, False)
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.insert_text((50, 60), LINE, fontsize=9)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        ref = page.get_contents()[-1]
        doc.update_stream(ref, b"q " + clip + doc.xref_stream(ref) + b" Q")
        doc.save(path)
    with pymupdf.open(path) as doc:
        assert (min(doc[0].get_pixmap().samples) == 255) == hidden
    assert probe(path)["layered_pages"] == int(hidden)


@pytest.mark.parametrize("state,form,hidden", [
    ("/BM /Multiply", False, False),
    ("/ca 0.5", True, False),
    ("/BM /Normal", True, True),
])
def test_小图遮挡要看混合模式和外层透明组(tmp_path, state, form, hidden):
    path = tmp_path / "group.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, 8, 8, bytes([255]) * 8 * 8 * 3, False)
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
        page.insert_text((50, 100), LINE)
        before = page.get_pixmap().samples
        page.insert_image((20, 70, 380, 130), pixmap=pix, keep_proportion=False)
        ref = page.get_contents()[-1]
        contents = doc.xref_stream(ref)
        resources = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
        doc.xref_set_key(resources, "ExtGState", f"<< /Overlay << {state} >> >>")
        if form:
            # 只有外层透明组带透明度，组内白图本身完全不透明。
            group = doc.get_new_xref()
            doc.update_object(group, "<< /Type /XObject /Subtype /Form /BBox [0 0 400 300] "
                              "/Group << /S /Transparency /I true >> >>")
            doc.update_stream(group, contents)
            doc.xref_set_key(resources, "XObject/Group", f"{group} 0 R")
            contents = b"/Group Do"
        doc.update_stream(ref, b"q /Overlay gs " + contents + b" Q")
        doc.save(path)
    with pymupdf.open(path) as doc:
        after = doc[0].get_pixmap().samples
        assert (min(after) == 255) == hidden
        if state == "/BM /Multiply":
            assert after == before
    assert probe(path)["layered_pages"] == int(hidden)
