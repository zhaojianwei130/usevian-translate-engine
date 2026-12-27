"""与 BabelDOC 的唯一接触面。上游不承诺接口稳定，升级时只需要改这个文件。

上游的批量回调交来一组连续的段，但不说是哪一页哪一段，而且各组到达的先后不固定。
这里用「组内连续的原文」定位到段的位置，排版后再按上游的段编号逐个核对。
"""

from __future__ import annotations

import json
import re
import threading
from collections import Counter, defaultdict, deque
from collections.abc import Sequence
from pathlib import Path

import babeldoc.assets.embedding_assets_metadata as assets_metadata
import babeldoc.format.pdf.high_level as high_level
import zstandard
from babeldoc.docvision.doclayout import DocLayoutModel
from babeldoc.format.pdf.translation_config import (
    TranslationConfig,
    WatermarkOutputMode,
)
from babeldoc.translator.translator import BaseTranslator, set_translate_rate_limiter

from .edges import whole_words
from .model import Box, EngineError

set_translate_rate_limiter(100_000)

# 上游批量请求里，待译内容从这个标记之后开始，是一段 JSON 数组。
_INPUT_MARK = "## Here is the input:\n\n"

# 上游的版面类别 → 契约的类别。表格和图里的零散行、页眉页脚脚注在上游各是一类，照实标出，由闭源侧再分。
_KIND = {
    "title": "title",
    "plain text": "text",
    "figure_caption": "figure_caption",
    "table_caption": "table_caption",
    "table_footnote": "table_footnote",
    "abandon": "marginal",
    "fallback_line": "loose_line",
}
_REGION = {"table": "table", "figure": "figure", "isolate_formula": "formula"}
# 装文字的版面类别，框边切到单词时可以扩
_TEXT = {
    "title",
    "plain text",
    "abandon",
    "figure_caption",
    "table_caption",
    "table_footnote",
    "formula_caption",
}


def _drop_font(name: str, instead: str) -> None:
    """上游启动时会加载全部字体，缺一个就要联网。许可不清的字体换成别的，不改上游源码。"""
    if name not in assets_metadata.EMBEDDING_FONT_METADATA:
        raise EngineError("internal", "上游字体清单变了")
    del assets_metadata.EMBEDDING_FONT_METADATA[name]
    for key, family in vars(assets_metadata).items():
        if key.endswith("_FONT_FAMILY") and isinstance(family, dict):
            for group, fonts in family.items():
                if isinstance(fonts, list) and name in fonts:
                    family[group] = [instead if f == name else f for f in fonts]


# 没有找到 MaruBuri 的官方许可全文（引擎验证报告 E6）
_drop_font("MaruBuri-Regular.ttf", "SourceHanSerifKR-Regular.ttf")


# 上游把译文里 20 个以上连着的点和空格压成一个点。目录的点线会因此消失，读回来也对不上译文
_LEADER = re.compile(r"[. 。…，]{20,}")


def shorten_leaders(text: str) -> str:
    """把长点线缩到上游不会再动的长度。原来的长度是按原文排的，照抄会挤小译文。"""
    if not _LEADER.search(text):
        return text
    return _LEADER.sub(lambda m: " ...... " if m.group().strip() else " ", text).strip()


class _Collector(BaseTranslator):
    """第一遍：原样返回。上游要求翻译器声明支持大模型，才会带行内样式和版面类别。"""

    name = "collect"
    model = "none"

    def __init__(self, lang_in: str, lang_out: str):
        super().__init__(lang_in, lang_out, True)
        self.lock = threading.Lock()

    def do_translate(self, text, rate_limit_params=None):
        raise NotImplementedError

    def do_llm_translate(self, text, rate_limit_params=None):
        if text is None:  # 上游用 None 探测是否支持
            return None
        with self.lock:
            if _INPUT_MARK not in text:
                return self.single(text.rsplit("\n", 1)[-1])
            items = json.loads(text.split(_INPUT_MARK)[-1])
            out = self.batch([i["input"] for i in items])
            return json.dumps(
                [{"id": i["id"], "output": o} for i, o in zip(items, out, strict=True)],
                ensure_ascii=False,
            )

    def batch(self, sources: list[str]) -> list[str]:
        return sources

    def single(self, source: str) -> str:
        return source

    def get_formular_placeholder(self, placeholder_id):
        return "{v" + str(placeholder_id) + "}"

    def get_rich_text_left_placeholder(self, placeholder_id):
        return f"<style id='{placeholder_id}'>"

    def get_rich_text_right_placeholder(self, placeholder_id):
        return "</style>"


_Given = tuple[str, str, str | None]


class _Retries:
    """同文的重试只给原文。按交付顺序优先取被拒收的段，找不到时回退到最早的一段。"""

    def __init__(self, items: list[_Given]):
        self.pending = deque(items)
        self.accepted: deque[_Given] = deque()
        self.counts = Counter(answer for _, _, answer in items)

    def __bool__(self):
        return bool(self.counts)

    def append(self, item: _Given):
        self.pending.append(item)
        self.counts[item[2]] += 1

    def take(self) -> str:
        # 答复相同不必分词。不同才向前查，每段最多判断一次，已收下的仍保留给回退用。
        if len(self.counts) > 1:
            while self.pending:
                item = self.pending.popleft()
                if _refused(item[1], item[2]):
                    break
                self.accepted.append(item)
            else:
                item = self.accepted.popleft()
        else:
            item = (self.accepted or self.pending).popleft()
        i, _, answer = item
        self.counts[answer] -= 1
        if not self.counts[answer]:
            del self.counts[answer]
        return i


Part = list[tuple[str, str]]
Plan = dict[tuple[str, ...], list[Part]]
# 正常的表格几千步就能排完；有歧义到这个程度就放弃，照旧报对不上
PLAN_STEPS = 200_000


def plan_batches(groups: Sequence[Sequence[tuple[str, str]]], batches: list[list[str]]) -> Plan | None:
    """知道全部批次之后，算出每一批在哪几段。排不出来返回 None。

    上游把一组段依次切成几批，却不按次序来问。密集表格里满是相同的小格，只看眼前这一批会认错位置，
    占掉别的批次的段。各批首尾相接、互不重叠，从头排一遍就只剩对的那种。
    """
    left = Counter(tuple(b) for b in batches)
    keys = defaultdict(list)
    for key in sorted(left, key=len, reverse=True):
        keys[key[0]].append(key)
    waiting = len(batches)
    texts = [[s for _, s in group] for group in groups]

    def options(g: int, at: int) -> list[tuple[str, ...] | None]:
        fits = [k for k in keys[texts[g][at]] if left[k] and tuple(texts[g][at : at + len(k)]) == k]
        # 最后才试跳过：接续组只剩一段时，本页那一批里没有它
        return [*fits, None]

    def start(g: int, at: int) -> tuple[int, int]:
        while g < len(texts) and at >= len(texts[g]):
            g, at = g + 1, 0
        return g, at

    g, at = start(0, 0)
    # 每层记：位置、还没试的选法、正在用的批次。层数可以上千，不用递归
    stack = [[g, at, None, None]]
    for _ in range(PLAN_STEPS):
        if not waiting:
            plan: Plan = defaultdict(list)
            for g, at, _, key in stack:
                if key:
                    plan[key].append(list(groups[g][at : at + len(key)]))
            return plan
        top = stack[-1]
        g, at, rest, key = top
        if key:  # 从更深处退回来，这种选法不行
            left[key] += 1
            waiting += 1
            top[3] = None
        if rest is None:
            rest = top[2] = options(g, at) if g < len(texts) else []
        if not rest:
            stack.pop()
            if not stack:
                return None
            continue
        key = top[3] = rest.pop(0)
        if key:
            left[key] -= 1
            waiting -= 1
        stack.append([*start(g, at + (len(key) if key else 1)), None, None])
    return None


class _Lookup(_Collector):
    """第二遍：按位置取译文。groups 是第一遍得到的各组段（编号、原文），组内次序不变。

    plan 是上一次对不上之后算出的各批位置，给了就先按它取。
    """

    def __init__(self, lang_in, lang_out, groups, translations: dict[str, str], plan: Plan | None = None):
        super().__init__(lang_in, lang_out)
        self.groups = groups
        self.plan = {key: deque(parts) for key, parts in (plan or {}).items()}
        self.batches: list[list[str]] = []
        self.translations = translations
        self.used: set[str] = set()
        # 上游拒收一条译文后会单独再问一次，只给原文。记下交过的段和答复，重试时还给同一条译文。
        self.given: dict[str, list[_Given] | _Retries] = defaultdict(list)
        self.unknown = 0

    def batch(self, sources):
        n = len(sources)
        self.batches.append(sources)
        if waiting := self.plan.get(tuple(sources)):
            return self._take(waiting.popleft())
        for group in self.groups:
            for j in range(len(group) - n + 1):
                part = group[j : j + n]
                if [s for _, s in part] == sources and not any(
                    i in self.used for i, _ in part
                ):
                    return self._take(part)
        # 接续组只剩一段时，它在段清单里归到本页，上游却另外单独来问，本页那一批就跳过了它
        for group in self.groups:
            rest = iter([(i, s) for i, s in group if i not in self.used])
            part = [next((x for x in rest if x[1] == want), None) for want in sources]
            if None not in part:
                return self._take(part)
        self.unknown += n
        return sources

    def _take(self, part: list[tuple[str, str]]) -> list[str | None]:
        self.used.update(i for i, _ in part)
        answers = [self._answer(i, s) for i, s in part]
        for (i, s), answer in zip(part, answers, strict=True):
            self.given[s.strip()].append((i, s, answer))
        return answers

    def _answer(self, i: str, source: str) -> str | None:
        text = self.translations.get(i, source)
        if text != source:
            return shorten_leaders(text)
        # 原样返回带长点线的原文，上游会当成译文收下并压掉点线；不答复，它单独再问时才认出没有变化
        return None if _LEADER.search(source) else source

    def single(self, source):
        key = source.strip()
        waiting = self.given.get(key)
        if not waiting:
            self.unknown += 1
            return source
        # 多数段没有重试，第一次单独来问才建队列。
        if isinstance(waiting, list):
            waiting = self.given[key] = _Retries(waiting)
        text = self.translations.get(waiting.take(), source)
        return source if text == source else shorten_leaders(text)


_tokens = None


def _refused(source: str, answer: str | None) -> bool:
    """上游会不会拒收这条答复、改为单独再问。照上游 interpret_response 的判断，它不受同文回退开关影响。"""
    global _tokens
    if answer is None:
        return True
    if _tokens is None:
        import tiktoken  # 上游的依赖，编码表随资源一起打进镜像

        _tokens = tiktoken.encoding_for_model("gpt-4o")
    out, src = _collapse(answer), _collapse(source)
    n_in, n_out = len(_tokens.encode_ordinary(src)), len(_tokens.encode_ordinary(out))
    if src == out and n_in > 10:
        return True
    if n_in == 0 or not 0.3 < n_out / n_in < 3:
        return True
    return n_in > 20 and _distance(source, out) <= 4


def _collapse(text: str) -> str:
    """上游比较前把 20 个以上连着的点和空格换成一个点。"""
    return _LEADER.sub(".", text)


def _distance(a: str, b: str, limit: int = 4) -> int:
    """按字符算的编辑距离，超过 limit 就返回 limit + 1。

    相同的头尾先去掉；只算对角线两侧 limit 格以内，长段也只要线性的时间。
    """
    big = limit + 1
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    a, b = a[n:], b[n:]
    n = 0
    while n < min(len(a), len(b)) and a[-1 - n] == b[-1 - n]:
        n += 1
    a, b = a[: len(a) - n], b[: len(b) - n]
    if abs(len(a) - len(b)) > limit:
        return big
    prev = {j: j for j in range(min(len(b), limit) + 1)}
    for i in range(1, len(a) + 1):
        cur = {0: i} if i <= limit else {}
        for j in range(max(1, i - limit), min(len(b), i + limit) + 1):
            cur[j] = min(
                prev.get(j, big) + 1,
                cur.get(j - 1, big) + 1,
                prev.get(j - 1, big) + (a[i - 1] != b[j - 1]),
            )
        if min(cur.values(), default=big) > limit:
            return big
        prev = cur
    return min(prev.get(len(b), big), big)


class RawParagraph:
    """上游中间表示里的一个段，两遍用同一种读法。"""

    __slots__ = ("bbox", "id", "outcome", "overflow", "role", "scale", "text", "vertical")

    def __init__(self, p: dict):
        b = p["bounding_box"]
        self.id = p["id"]
        self.bbox: Box = (b["x"], b["y"], b["x2"], b["y2"])
        self.text: str = p["unicode"] or ""
        self.vertical = bool(p["vertical"])
        self.role = _role(p)
        self.scale = p.get("optimal_scale")
        self.outcome = _tag(p.get("translation_outcome"))
        self.overflow = "Overflow" in json.dumps(p.get("typesetting_outcome"))


def _tag(value) -> str | None:
    """上游把枚举写成字符串或单键对象，取名字。"""
    return next(iter(value)) if isinstance(value, dict) and value else value


def _role(p: dict) -> str:
    origin = p.get("origin")
    body = next(iter(origin.values())) if isinstance(origin, dict) and origin else {}
    role = body.get("layout_role") if isinstance(body, dict) else None
    if role == "Title":
        return "title"
    if role == "LlmBody":
        return "plain text"
    if isinstance(role, dict) and "OtherText" in role:
        return role["OtherText"].get("label") or ""
    return str(role or "")


def kind_of(role: str) -> str:
    return _KIND.get(role, "other")


class RunResult:
    def __init__(self, translator, result, work: Path):
        self.translator = translator
        self.mono = result.mono_pdf_path
        self._work = work

    def _one(self, pattern: str) -> Path:
        found = list(self._work.glob(pattern))
        if len(found) != 1:
            raise EngineError("internal", f"上游产物数量不对：{len(found)}")
        return found[0]

    def _stage(self, name: str) -> dict:
        with self._one(f"stage/**/{name}.json.zst").open("rb") as f:
            return json.loads(zstandard.ZstdDecompressor().stream_reader(f).read())

    def pages(self, stage: str) -> list[list[RawParagraph]]:
        return [
            [RawParagraph(p) for p in page["paragraphs"]]
            for page in self._stage(stage)["pages"]
        ]

    def regions(self) -> list[list[tuple[str, Box]]]:
        return [
            [
                (
                    _REGION[item["class_name"]],
                    tuple(item["bounding_box"][k] for k in ("x", "y", "x2", "y2")),
                )
                for item in page["layouts"]
                if item["class_name"] in _REGION
            ]
            for page in self._stage("styles")["pages"]
        ]

    def tracked(self) -> dict[str, list[list[dict]]]:
        """交给翻译的段。跨页、跨栏的段单独成组，其余按页。"""
        data = json.loads(self._one("work/**/translate_tracking.json").read_text("utf-8"))
        return {
            k: [[p for p in g["paragraph"] if p.get("input")] for g in data[k]]
            for k in ("cross_page", "cross_column", "page")
        }


def _snap(page, result) -> None:
    """识别框和文字坐标都以页面左上角为原点。转过的页两者方向不同，不动。"""
    if page.rotation:
        return
    boxes = [tuple(float(v) for v in b.xyxy) for b in result.boxes]
    text = [result.names[int(b.cls)] in _TEXT for b in result.boxes]
    words = [w[:4] for w in page.get_text("words")]
    for box, edges in zip(result.boxes, whole_words(boxes, text, words), strict=True):
        box.xyxy[0], box.xyxy[2] = edges[0], edges[2]


_model = None


def layout_model():
    """版面模型。交出识别结果之前先把切在单词中间的框边补齐。"""
    global _model
    if _model is None:
        _model = DocLayoutModel.load_onnx()
        detect = _model.handle_document

        def handle_document(pages, mupdf_doc, *rest):
            for page, result in detect(pages, mupdf_doc, *rest):
                _snap(mupdf_doc[page.page_number], result)
                yield page, result

        _model.handle_document = handle_document
    return _model


def run_chunk(
    pdf: Path,
    work: Path,
    lang_in: str,
    lang_out: str,
    *,
    min_text_length: int = 1,
    ocr_mode: str = "off",
    groups: Sequence[Sequence[tuple[str, str]]] | None = None,
    translations: dict[str, str] | None = None,
    font_family: str | None = None,
    plan: Plan | None = None,
) -> RunResult:
    """跑一遍上游。不给 groups 就是第一遍。"""
    for name in ("out", "work", "stage"):
        (work / name).mkdir(parents=True, exist_ok=True)
    translator = (
        _Collector(lang_in, lang_out)
        if groups is None
        else _Lookup(lang_in, lang_out, groups, translations or {}, plan)
    )
    config = TranslationConfig(
        translator,
        str(pdf),
        lang_in,
        lang_out,
        layout_model(),
        output_dir=str(work / "out"),
        working_dir=str(work / "work"),
        # 双语页自己拼，见 pdf.make_dual
        no_dual=True,
        primary_font_family=font_family,
        min_text_length=min_text_length,
        ocr_mode=ocr_mode,
        qps=100_000,
        pool_max_workers=1,
        # 翻译不归引擎管：关掉自动术语、同文回退和水印。
        auto_extract_glossary=False,
        save_auto_extracted_glossary=False,
        disable_same_text_fallback=True,
        watermark_output_mode=WatermarkOutputMode.NoWatermark,
        use_rich_pbar=False,
        deterministic_output=True,
        capture_stages=True,
        capture_dir=str(work / "stage"),
    )
    result = high_level.translate(config)
    return RunResult(translator, result, work)


def _chars(text: str) -> list[str]:
    return sorted("".join(text.split()))


def match_tracked(
    pages: list[list[RawParagraph]], tracked: dict[str, list[list[dict]]]
) -> tuple[dict[tuple[int, int], tuple[dict, int | None]], list[list[int]], int]:
    """把交给翻译的段对到页内的段。

    返回 {(页, 序): (记录, 接续组号)}、每页的阅读次序、对不上的数量。
    先认跨页、跨栏的组：它们的成员必须在相邻的页或同一页上，否则「日期」这类每页都有的短句会认错页。
    """
    found: dict[tuple[int, int], tuple[dict, int | None]] = {}
    missed = 0

    def free(page: int, text: str) -> list[int]:
        if not 0 <= page < len(pages):
            return []
        left = [(k, p.text) for k, p in enumerate(pages[page]) if (page, k) not in found]
        same = [k for k, t in left if t == text]
        if same:
            return same
        # 基线不齐的小号字，上游两处记录的先后和空格可能不同。字符全同且只有一个候选才认
        chars = _chars(text)
        alike = [k for k, t in left if _chars(t) == chars]
        return alike if len(alike) == 1 else []

    # 页内还要用到的同文段不能被接续组占走，所以先数清每页各留几个。
    need = [Counter(i["pdf_unicode"] for i in g) for g in tracked["page"]]
    number = 0
    for name, step in (("cross_page", 1), ("cross_column", 0)):
        for group in tracked[name]:
            number += 1
            texts = [i["pdf_unicode"] for i in group]
            for start in range(len(pages)):
                spots: list[tuple[int, int]] = []
                for n, text in enumerate(texts):
                    page = start + n * step
                    options = [k for k in free(page, text) if (page, k) not in spots]
                    if not options or len(options) <= need[page][text]:
                        break
                    # 接到下一页的半句在页尾，接过来的半句在页首
                    spots.append((page, options[-1] if n == 0 else options[0]))
                else:
                    for spot, item in zip(spots, group, strict=True):
                        found[spot] = (item, number)
                    break
            else:
                missed += len(group)

    orders: list[list[int]] = []
    for i, group in enumerate(tracked["page"]):
        picked: list[int] = []
        at = -1
        for item in group:
            options = free(i, item["pdf_unicode"])
            if not options:
                missed += 1
                continue
            # 绝大多数情况次序一致；个别段（如图说明）的次序不同，再往前找
            k = next((k for k in options if k > at), options[0])
            at = max(at, k)
            found[i, k] = (item, None)
            picked.append(k)
        # 上游按记录的次序分批，回填时要靠这个次序定位，所以阅读次序以记录为准，其余段留在原位。
        slots = iter(picked)
        orders.append(
            [
                next(slots) if (i, k) in found and found[i, k][1] is None else k
                for k in range(len(pages[i]))
            ]
        )
    return found, orders, missed
