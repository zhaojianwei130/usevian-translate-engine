"""用契约自带的 PDF 核对引擎：探测结果、页面框、文字位置、段清单。"""

import json
from collections import Counter

import pytest
from jobs import fake, load, run_job

from translate_engine import ENGINE_VERSION, contract
from translate_engine.model import EngineError

DIR = contract.SCHEMA_DIR / "vectors" / "pdf"
FILES = json.loads((DIR / "expected.json").read_text("utf-8"))["files"]
each = pytest.mark.parametrize("f", [pytest.param(f, id=f["file"]) for f in FILES])


def summary(segments: dict) -> dict:
    """expected.json 里 engine 字段的内容。"""
    count = Counter(o["kind"] for o in segments["objects"])
    return {
        "engine_version": ENGINE_VERSION,
        "segments": [
            {k: s[k] for k in ("id", "kind", "flow", "skip", "source_sha256")}
            for s in segments["segments"]
        ],
        "objects": {k: count[k] for k in ("table", "figure", "formula")},
    }


@each
def test_探测(f, tmp_path):
    want = f["probe"]
    if "failed" in want:
        with pytest.raises(EngineError, match=want["failed"]):
            run_job(tmp_path, DIR / f["file"], "probe")
    else:
        assert run_job(tmp_path, DIR / f["file"], "probe")[0]["probe"] == want["done"]


@pytest.mark.model
@each
def test_解析与回填(f, tmp_path):
    want = f["extract"]
    if "failed" in want:
        with pytest.raises(EngineError, match=want["failed"]):
            run_job(tmp_path, DIR / f["file"], "extract")
        return
    _, out = run_job(tmp_path, DIR / f["file"], "extract")
    data = load(out / "segments.json")
    assert data["pages"] == want["pages"]
    plain = {s["id"]: " ".join(contract._TOKEN.sub("", s["source"]).split()) for s in data["segments"]}
    for t in want["texts"]:
        found = [
            s for s in data["segments"] if s["page"] == t["page"] and t["text"] in plain[s["id"]]
        ]
        assert len(found) == t.get("segments", 1), t["text"]
        if "inside" in t:
            (x0, y0, x1, y1), (a, b, c, d) = found[0]["bbox"], t["inside"]
            assert a <= x0 and b <= y0 and x1 <= c and y1 <= d
    if f["engine"] and f["engine"]["engine_version"] == ENGINE_VERSION:
        assert summary(data) == f["engine"]
    items = {s["id"]: fake(s, n) for n, s in enumerate(data["segments"]) if not s["skip"]}
    _, out = run_job(tmp_path, DIR / f["file"], "render", segments=data, items=items)
    status = Counter(i["status"] for i in load(out / "layout.json")["items"])
    assert status["translated"] == len(items) > 0
