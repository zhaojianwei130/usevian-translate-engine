"""把切在单词中间的识别框扩到整个单词。不加载版面模型。

版面模型看的是缩小后的页面图，框边常差几个点。标题的首字母落在框外时，上游把它当成
另一段：「Examinations」拆成「E」和「xaminations」，译文前面就多出一个字母。
"""

from __future__ import annotations

from collections.abc import Sequence

# 只补窄窄的一条：超过字高这么多倍，多半是框本来就不该包住这个词
MAX_REACH = 1.5

Edges = tuple[float, float, float, float]


def _overlaps(a: Edges, b: Edges) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def whole_words(boxes: Sequence[Edges], text: Sequence[bool], words: Sequence[Edges]) -> list[Edges]:
    """boxes、words 同一套坐标，y 向下。text 标出哪些框是文字；别的框（表格、图）不动，也不许占。"""
    out = list(boxes)
    for n, (x0, y0, x1, y1) in enumerate(boxes):
        if not text[n]:
            continue
        others = [b for m, b in enumerate(boxes) if m != n]
        left, right = x0, x1
        for wx0, wy0, wx1, wy1 in words:
            if not y0 < (wy0 + wy1) / 2 < y1:
                continue
            reach = (wy1 - wy0) * MAX_REACH
            # 单词大半在框里才算是这个框的
            inside = min(wx1, x1) - max(wx0, x0)
            if inside * 2 <= wx1 - wx0:
                continue
            for cut in ((wx0, wy0, x0, wy1), (x1, wy0, wx1, wy1)):
                if 0 < cut[2] - cut[0] <= reach and not any(_overlaps(cut, b) for b in others):
                    left, right = min(left, cut[0]), max(right, cut[2])
        out[n] = (left, y0, right, y1)
    return out
