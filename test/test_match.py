"""把上游交来翻译的段对到页面位置。不加载版面模型。"""

from types import SimpleNamespace

from translate_engine.upstream import match_tracked


def pages(*texts):
    return [[SimpleNamespace(text=t) for t in page] for page in texts]


def item(text):
    return {"pdf_unicode": text, "input": text}


def tracked(page, cross_page=(), cross_column=()):
    groups = {"page": page, "cross_page": cross_page, "cross_column": cross_column}
    return {k: [[item(t) for t in g] for g in v] for k, v in groups.items()}


def test_同页相同的文字按次序分别对上():
    found, orders, missed = match_tracked(pages(["甲", "乙", "甲"]), tracked([["甲", "乙", "甲"]]))
    assert (missed, orders, sorted(found)) == (0, [[0, 1, 2]], [(0, 0), (0, 1), (0, 2)])


def test_跨页组只认相邻页_不占走页内要用的同文段():
    # 每页都有的「日期」既在接续组里，也在各页自己的清单里
    p = pages(["日期", "上半句"], ["日期", "下半句", "日期"])
    found, _, missed = match_tracked(
        p, tracked([["日期"], ["日期", "日期"]], cross_page=[["上半句", "下半句"]])
    )
    assert missed == 0
    assert found[0, 1][1] == found[1, 1][1] == 1
    assert found[0, 0][1] is None


def test_阅读次序跟随上游的记录():
    _, orders, missed = match_tracked(pages(["图", "a", "7", "b"]), tracked([["a", "b", "图"]]))
    assert missed == 0
    assert orders == [[1, 3, 2, 0]]


def test_字符相同只是先后不同_唯一时认_有歧义不认():
    assert match_tracked(pages(["Llama 27B 1 34B"]), tracked([["Llama 27 1 34 B B"]]))[2] == 0
    assert match_tracked(pages(["ab c", "ba c"]), tracked([["c ab"]]))[2] == 1
    assert match_tracked(pages(["abc"]), tracked([["abd"]]))[2] == 1
