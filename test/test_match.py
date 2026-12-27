"""把上游交来翻译的段对到页面位置。不加载版面模型。"""

import time
from types import SimpleNamespace

from translate_engine.extract import read_chunk
from translate_engine.upstream import _Lookup, match_tracked, plan_batches, shorten_leaders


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


def test_接续的另一半没有文字时_剩下那段不算接续():
    def page(*texts):
        return [
            SimpleNamespace(
                id=str(k), text=t, role="plain text", bbox=(0, 0, 1, 1), vertical=False
            )
            for k, t in enumerate(texts)
        ]

    result = SimpleNamespace(
        pages=lambda _: [page("上半句", "另一段"), page("甲", "乙")],
        tracked=lambda: tracked(
            [["另一段"], []], cross_page=[["上半句"]], cross_column=[["甲", "乙"]]
        ),
        regions=lambda: [],
    )
    flows = {s.source: s.flow for s in read_chunk(result, 0, 1)[0]}
    assert flows["上半句"] is flows["另一段"] is None
    assert flows["甲"] == flows["乙"] is not None


def test_查译文时可以跳过上游单独来问的段():
    groups = [[("1", "a"), ("2", "单独"), ("3", "b")]]
    lookup = _Lookup("en", "zh-CN", groups, {"1": "甲", "2": "独", "3": "乙"})
    assert lookup.batch(["a", "b"]) == ["甲", "乙"]
    assert lookup.batch(["单独"]) == ["独"]
    assert lookup.unknown == 0
    assert lookup.batch(["b", "a"]) == ["b", "a"]
    assert lookup.unknown == 2


def test_长点线缩短_短的和正文里的点不动():
    dots = " ." * 15
    assert shorten_leaders(f"摘要{dots} 1 引言{dots} 2") == "摘要 ...... 1 引言 ...... 2"
    assert shorten_leaders("附录" + "." * 40) == "附录 ......"
    assert shorten_leaders("甲" + " " * 30 + "乙") == "甲 乙"
    for kept in ("等等…… 完", "甲 ...... 乙", " 前后空格 "):
        assert shorten_leaders(kept) == kept


def test_没有译文的点线段不答复_单独来问再给原文():
    source = "Summary" + " ." * 15 + " 1"
    lookup = _Lookup("en", "zh-CN", [[("1", source), ("2", source + "0")]], {"2": source})
    assert lookup.batch([source, source + "0"]) == [None, "Summary ...... 1"]
    assert lookup.single(source) == source
    assert lookup.unknown == 0


SAME = "Check the seal ring every week and replace it when it is worn."


def test_同文两段只有后一段被拒收_单独来问时还给后一段的译文():
    # 后一段的译文长得多，上游按长度拒收它、单独再问；前一段已经收下了，不能把它的译文交出去
    short, long = "每周检查密封圈，磨损了就更换。", "每周检查密封圈，磨损了就更换。" * 6
    lookup = _Lookup("en", "zh-CN", [[("1", SAME), ("2", SAME)]], {"1": short, "2": long})
    assert lookup.batch([SAME, SAME]) == [short, long]
    assert lookup.single(SAME) == long
    assert lookup.unknown == 0


def test_同文在不同页_前一页收下_后一页被拒收():
    short, same = "每周检查密封圈，磨损了就更换。", SAME
    groups = [[("p1-1", SAME)], [("p2-1", SAME)]]
    lookup = _Lookup("en", "zh-CN", groups, {"p1-1": short, "p2-1": same})
    assert lookup.batch([SAME]) == [short]
    # 后一页保留原文：上游当成没译、单独再问，答复原文
    assert lookup.batch([SAME]) == [SAME]
    assert lookup.single(SAME) == SAME
    assert lookup.unknown == 0


def test_编辑距离只算对角线附近_长段也很快():
    from translate_engine.upstream import _distance

    def naive(a, b):
        row = list(range(len(b) + 1))
        for i, x in enumerate(a, 1):
            prev, row[0] = row[0], i
            for j, y in enumerate(b, 1):
                prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
        return min(row[-1], 5)

    for a, b in [("", ""), ("abc", ""), ("kitten", "sitting"), ("abcdef", "badcfe"), ("甲乙", "乙甲丙")]:
        assert _distance(a, b) == naive(a, b), (a, b)
    long = "x" * 4000
    assert _distance(long, long[:-1] + "y") == 1
    assert _distance(long, "y" + long) == 1


def test_同文不同译反复重试只逐段判断一次并保留先后顺序(monkeypatch):
    from translate_engine import upstream

    calls = []

    def refused(source, answer):
        calls.append(answer)
        return answer.startswith("拒")

    monkeypatch.setattr(upstream, "_refused", refused)
    answers = ["收" + str(i) for i in range(30)] + ["拒" + str(i) for i in range(30)]
    group = [(str(i), SAME) for i in range(len(answers))]
    lookup = _Lookup("en", "zh-CN", [group], {str(i): a for i, a in enumerate(answers)})
    assert lookup.batch([SAME] * 50) == answers[:50]
    assert [lookup.single(SAME) for _ in range(20)] == answers[30:50]
    assert lookup.batch([SAME] * 10) == answers[50:]
    assert [lookup.single(SAME) for _ in range(10)] == answers[50:]
    assert [lookup.single(SAME) for _ in range(30)] == answers[:30]
    assert len(calls) <= len(answers)


def test_同样答复不分词且用尽后能接收新批次(monkeypatch):
    from translate_engine import upstream

    def unexpected(*args):
        raise AssertionError("相同答复不需要预测拒收")

    monkeypatch.setattr(upstream, "_refused", unexpected)
    group = [(str(i), SAME) for i in range(4)]
    lookup = _Lookup("en", "zh-CN", [group], {str(i): "同译" for i in range(4)})
    for _ in range(2):
        assert lookup.batch([SAME, SAME]) == ["同译", "同译"]
        assert [lookup.single(SAME), lookup.single(SAME)] == ["同译", "同译"]
    assert lookup.unknown == 0
    assert lookup.single(SAME) == SAME
    assert lookup.unknown == 1


def _table(rows):
    """一页密集的数字表：每行几个金额，中间夹着单独成段的逗号。"""
    texts = [t for n in range(rows) for t in (f"${n % 4},", ",", ",", f"{n % 3}", ",")]
    return [(str(i), t) for i, t in enumerate(texts)]


def _batches(group, size=6):
    return [group[i : i + size] for i in range(0, len(group), size)]


def test_密集表格的批次不按次序来问_算出位置后各取各的译文():
    # 三批是「丙甲」「乙丁」「甲乙」。先问「甲乙」时，跨着前两批也有一处「甲乙」
    group = [(str(i), t) for i, t in enumerate("丙甲乙丁甲乙")]
    asked = [group[4:6], group[0:2], group[2:4]]
    answers = {i: f"译{i}" for i, _ in group}

    first = _Lookup("en", "zh-CN", [group], answers)
    for part in asked:
        first.batch([s for _, s in part])
    assert first.unknown == 2  # 只看眼前这一批会占错位置，这正是要重排的情形

    second = _Lookup("en", "zh-CN", [group], answers, plan_batches([group], first.batches))
    for part in asked:
        assert second.batch([s for _, s in part]) == [answers[i] for i, _ in part]
    assert second.unknown == 0


def test_算位置时可以跨组_也可以跳过没人来问的段():
    groups = [[("1", "甲"), ("2", "独"), ("3", "乙")], [("4", "甲"), ("5", "乙")]]
    plan = plan_batches(groups, [["甲", "乙"], ["甲"], ["乙"]])
    assert plan[("甲", "乙")] == [[("4", "甲"), ("5", "乙")]]
    assert plan[("甲",)] == [[("1", "甲")]] and plan[("乙",)] == [[("3", "乙")]]


def test_批次里有清单上没有的段_算不出位置():
    assert plan_batches([[("1", "甲"), ("2", "乙")]], [["甲"], ["丙"]]) is None


def test_几千段的表格很快算完():
    group = _table(1200)
    started = time.perf_counter()
    plan = plan_batches([group], [[s for _, s in part] for part in reversed(_batches(group))])
    assert sum(len(parts) for parts in plan.values()) == len(_batches(group))
    assert time.perf_counter() - started < 5
