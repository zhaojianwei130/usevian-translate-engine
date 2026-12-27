"""拿契约自带的例子核对读写和检查。引擎版本在例子里是编的，这里换成例子里的。"""

import copy
import json

import pytest

from translate_engine import contract
from translate_engine.model import EngineError

V = contract.SCHEMA_DIR / "vectors"


def load(name):
    return json.loads((V / name).read_text("utf-8"))


def cases(name, key):
    return [pytest.param(c, id=c["name"]) for c in load(name)[key]]


@pytest.fixture(autouse=True)
def _version(monkeypatch):
    monkeypatch.setattr(contract, "ENGINE_VERSION", "1.0.0")


@pytest.mark.parametrize(
    "name", ["job", "segments", "translations", "layout", "done", "failed", "progress", "dispatch"]
)
def test_例子逐个符合或不符合_Schema(name):
    data = load(f"documents/{name}.json")
    for c in data["valid"]:
        contract.check(name, c["data"])
    for c in data["invalid"]:
        with pytest.raises(EngineError, match="invalid_job"):
            contract.check(name, c["data"])


@pytest.mark.parametrize("c", cases("placeholders.json", "signatures"))
def test_占位符记号(c):
    assert contract.signature(c["text"]) == c["signature"]


@pytest.mark.parametrize("c", cases("digests.json", "text"))
def test_文字摘要(c):
    assert contract.sha256(c["text"]) == c["sha256"]


def test_解析摘要():
    for c in load("digests.json")["extraction"]:
        assert contract.extraction_digest(c["input_sha256"], c["parse"]) == c["sha256"]


def patched(base, changes):
    data = copy.deepcopy(base)
    for c in changes:
        *path, last = [p.replace("~1", "/").replace("~0", "~") for p in c["path"].split("/")[1:]]
        at = data
        for p in path:
            at = at[int(p)] if isinstance(at, list) else at[p]
        if isinstance(at, list):
            at.append(c["value"]) if last == "-" else at.__setitem__(int(last), c["value"])
        else:
            at[last] = c["value"]
    return data


# 块的划分由 worker 用页数核对，见 test_roundtrip
@pytest.mark.parametrize(
    "c",
    [
        p for p in cases("rules.json", "cases")
        if p.values[0]["check"] != "layout" and p.values[0]["expect"] != ["chunks_invalid"]
    ],
)
def test_Schema_查不出的规则(c):
    data = patched(load("rules.json")["base"], c["set"])
    digest = contract.extraction_digest(data["job"]["input"]["sha256"], data["job"]["parse"])

    def run():
        if c["check"] == "job":
            return contract.check_job(data["job"])
        segments, _ = contract.read_segments(data["segments"], digest)
        if c["check"] == "translations":
            contract.read_translations(data["translations"], digest, segments)

    if c["expect"]:
        with pytest.raises(EngineError, match="invalid_job"):
            run()
    else:
        run()


def test_错误信息里没有原文():
    data = load("rules.json")["base"]["segments"]
    data["segments"][0]["kind"] = "机密内容"
    with pytest.raises(EngineError) as e:
        contract.check("segments", data)
    assert "机密内容" not in str(e.value)


def test_引擎版本不同要重新解析(monkeypatch):
    monkeypatch.setattr(contract, "ENGINE_VERSION", "2.0.0")
    with pytest.raises(EngineError, match="engine_mismatch"):
        contract.check_job(load("rules.json")["base"]["job"])


def test_只有转正过的页带角度():
    boxes = [((0, 0, 100, 100), 0), ((0, 0, 100, 100), 90)]
    data = contract.segments_json("a" * 64, [], [], [(1, 2)], boxes, {2: -1.234})
    contract.check("segments", data)
    assert [p.get("skew") for p in data["pages"]] == [None, -1.23]


@pytest.mark.parametrize(
    "indexes", [[0, 0], [1, 0], [0, 2]], ids=["重号", "倒序", "缺号"]
)
def test_块号必须按次序从_0_起(indexes):
    # 页范围都对，只有块号错：块号是契约的一部分，不能丢掉不看
    base = load("rules.json")["base"]
    data = copy.deepcopy(base["segments"])
    for c, i in zip(data["chunks"], indexes, strict=True):
        c["index"] = i
    digest = contract.extraction_digest(base["job"]["input"]["sha256"], base["job"]["parse"])
    contract.read_segments(base["segments"], digest)
    with pytest.raises(EngineError, match="invalid_job"):
        contract.read_segments(data, digest)


def test_摆正规则变更后拒绝旧版识别清单(monkeypatch):
    from translate_engine import ENGINE_VERSION

    # 这里需要真实版本，不能沿用契约样例的虚拟版本。
    monkeypatch.setattr(contract, "ENGINE_VERSION", ENGINE_VERSION)
    job = load("rules.json")["base"]["job"]
    job["parse"].update(ocr_mode="on", engine_version="0.4.3")
    digest = contract.extraction_digest(job["input"]["sha256"], job["parse"])
    with pytest.raises(EngineError, match="engine_mismatch"):
        contract.check_job(job)
    job["parse"]["engine_version"] = ENGINE_VERSION
    contract.check_job(job)
    assert contract.extraction_digest(job["input"]["sha256"], job["parse"]) != digest


def test_蒙版和内联图片会影响摆正结果不能重用旧清单(monkeypatch):
    from translate_engine import ENGINE_VERSION

    monkeypatch.setattr(contract, "ENGINE_VERSION", ENGINE_VERSION)
    job = load("rules.json")["base"]["job"]
    job["parse"].update(ocr_mode="on", engine_version="0.4.4")
    with pytest.raises(EngineError, match="engine_mismatch"):
        contract.check_job(job)


def test_跨流摆正和图片遮挡规则改变后不能复用旧清单(monkeypatch):
    from translate_engine import ENGINE_VERSION

    monkeypatch.setattr(contract, "ENGINE_VERSION", ENGINE_VERSION)
    job = load("rules.json")["base"]["job"]
    job["parse"].update(ocr_mode="on", engine_version="0.4.5")
    with pytest.raises(EngineError, match="engine_mismatch"):
        contract.check_job(job)
