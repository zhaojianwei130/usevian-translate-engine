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
