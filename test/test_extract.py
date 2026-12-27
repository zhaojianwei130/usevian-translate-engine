"""第一遍的流程控制。上游换成桩，不加载版面模型。"""

import pytest

from translate_engine import extract as ex
from translate_engine.model import EngineError, Segment

PARSE = {"chunk_pages": 1, "ocr_mode": "off", "lang_in": "en", "min_text_length": 1}


def test_段数超过上限就停_不再解析后面的块(make_pdf, tmp_path, monkeypatch):
    runs = []
    monkeypatch.setattr(ex, "MAX_SEGMENTS", 5)
    monkeypatch.setattr(ex.upstream, "run_chunk", lambda part, *a, **k: runs.append(part))

    def chunk(result, n, first):
        box = (0, 0, 1, 1)
        return [Segment(f"p{first}-{k}", first, k, n, "text", box, "x") for k in range(4)], []

    monkeypatch.setattr(ex, "read_chunk", chunk)
    with pytest.raises(EngineError, match="too_large"):
        ex.extract(make_pdf(4), tmp_path / "work", PARSE)
    # 第二块收完就超了，第三、四块不再交给上游
    assert len(runs) == 2


@pytest.mark.parametrize("kind", ["对象", "文字", "段数"])
def test_累计数据已超过清单容量就不再解析后面的块(kind, make_pdf, tmp_path, monkeypatch):
    runs = []
    monkeypatch.setattr(ex.upstream, "run_chunk", lambda part, *a, **k: runs.append(part))

    def chunk(result, n, first):
        box = (0, 0, 1, 1)
        if kind == "段数":
            return [Segment(f"p{first}-{k}", first, k, n, "text", box, "x") for k in range(25_001)], []
        if kind == "对象":
            return [], [ex.Region(first, "formula", box)] * 25_001
        # 两块的文字按字符数还不到 16 MiB，按清单里的 UTF-8 字节数已经超了
        text = "字" * 3000
        return [
            Segment(f"p{first}-{k}", first, k, n, "text", box, text) for k in range(1000)
        ], []

    monkeypatch.setattr(ex, "read_chunk", chunk)
    with pytest.raises(EngineError, match="too_large") as error:
        ex.extract(make_pdf(3), tmp_path / "work", PARSE)
    assert not error.value.retryable
    assert len(runs) == 2
