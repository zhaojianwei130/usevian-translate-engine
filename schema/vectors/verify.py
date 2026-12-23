"""只用 Python 标准库重算测试向量，证明 CONTRACT.md 的写法在 Python 里能得到同样的结果。

用法：python3 verify.py    全部一致时退出码为 0。
同时可以当作引擎一侧的参考写法。
"""

import hashlib
import hmac
import json
import pathlib
import re
import sys

sys.dont_write_bytecode = True  # 不在向量目录里留下缓存文件

import make_pdfs  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
MAX_CLOCK_SKEW_MS = 300_000
TOKEN = re.compile(r"\{v(0|[1-9][0-9]{0,4})\}|<style id='(0|[1-9][0-9]{0,4})'>|</style>")


def sha256_hex(text):
    # 落单的代理项会在 encode 时抛错，这正是契约要的：不允许出现
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extraction_text(input_sha256, parse):
    lines = ["usevian-translate/extraction/v1", f"input_sha256={input_sha256}"]
    for key in ("engine_version", "lang_in", "ocr_mode"):
        lines.append(f"{key}={parse[key]}")
    for key in ("chunk_pages", "min_text_length"):
        lines.append(f"{key}={int(parse[key])}")
    return "".join(line + "\n" for line in lines)


def placeholder_signature(text):
    """样式没有配对时返回 None。"""
    signature, opened = [], []
    for match in TOKEN.finditer(text):
        if match[1] is not None:
            signature.append(f"v{match[1]}")
        elif match[2] is not None:
            signature.append(f"s{match[2]}<{opened[-1] if opened else 'root'}")
            opened.append(match[2])
        elif opened:
            opened.pop()
        else:
            return None
    return None if opened else sorted(signature)


def compare_placeholders(source, text):
    actual = placeholder_signature(text)
    if actual is None:
        return "malformed"
    return "ok" if actual == placeholder_signature(source) else "mismatch"


def turned(box, source, output):
    """原 PDF 里的外框在仅译文 PDF 里的位置，见第 7.3 节。"""
    x0, y0, x1, y1 = source["box"]
    left, bottom = output["box"][:2]
    turn = (source["rotation"] - output["rotation"]) % 360

    def at(x, y):
        dx, dy = {
            0: (x - x0, y - y0),
            90: (y - y0, x1 - x),
            180: (x1 - x, y1 - y),
            270: (y1 - y, x - x0),
        }[turn]
        return left + dx, bottom + dy

    (ax, ay), (bx, by) = at(*box[:2]), at(*box[2:])
    return [min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)]


def hmac_hex(key, message):
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def callback_token(secret, tenant_id, job_id):
    return hmac_hex(secret, f"cb.{tenant_id}.{job_id}".encode())


def callback_signature(token, timestamp, path, body):
    return hmac_hex(token, f"{timestamp}.{path}.".encode() + body)


def verify_callback(token, timestamp, path, body, signature, now_ms):
    if not re.fullmatch(r"[0-9]{13}", timestamp):
        return "bad_timestamp"
    if abs(now_ms - int(timestamp)) > MAX_CLOCK_SKEW_MS:
        return "expired"
    expected = callback_signature(token, timestamp, path, body)
    return "ok" if hmac.compare_digest(expected, signature) else "bad_signature"


def load(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def patterns(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern" and isinstance(value, str):
                yield value
            else:
                yield from patterns(value)
    elif isinstance(node, list):
        for value in node:
            yield from patterns(value)


def engine_problems(engine):
    """expected.json 里 engine 的形状。null 是还没填，不算错。"""
    if engine is None:
        return []
    if set(engine) != {"engine_version", "segments", "objects"}:
        return ["engine 的字段不对"]
    schema = json.loads((HERE.parent / "segments.schema.json").read_text(encoding="utf-8"))
    fields = schema["properties"]["segments"]["items"]["properties"]
    patterns_by_name = {name: schema["$defs"][name]["pattern"] for name in ("segment_id", "sha256")}
    version = json.loads((HERE.parent / "done.schema.json").read_text(encoding="utf-8"))
    problems = []

    def matches(pattern, value):
        return isinstance(value, str) and re.search(pattern, value) is not None

    if not matches(version["$defs"]["engine_version"]["pattern"], engine["engine_version"]):
        problems.append("engine_version 的写法不对")
    objects = engine["objects"]
    if set(objects) != {"table", "figure", "formula"}:
        problems.append("objects 的字段不对")
    if any(type(count) is not int or count < 0 for count in objects.values()):
        problems.append("objects 的数量要是非负整数")
    for segment in engine["segments"]:
        if set(segment) != {"id", "kind", "flow", "skip", "source_sha256"}:
            problems.append("segments 有一条的字段不对")
            continue
        flow = segment["flow"]
        ok = (
            matches(patterns_by_name["segment_id"], segment["id"])
            and matches(patterns_by_name["sha256"], segment["source_sha256"])
            and segment["kind"] in fields["kind"]["enum"]
            and segment["skip"] in fields["skip"]["enum"]
            and (flow is None or (type(flow) is int and flow >= 1))
        )
        if not ok:
            problems.append(f"段 {segment['id']} 的取值不对")
    ids = [segment.get("id") for segment in engine["segments"]]
    if len(set(ids)) != len(ids):
        problems.append("段编号重复")
    return problems


def checks():
    """逐条给出（名称, 算出的, 期望的）。"""
    digests = load("digests.json")
    for case in digests["text"]:
        yield f"文字摘要：{case['name']}", sha256_hex(case["text"]), case["sha256"]
    for case in digests["extraction"]:
        text = extraction_text(case["input_sha256"], case["parse"])
        yield "解析摘要的规范写法", text, case["canonical_text"]
        yield "解析摘要", sha256_hex(text), case["sha256"]

    placeholders = load("placeholders.json")
    for case in placeholders["signatures"]:
        yield f"占位符：{case['name']}", placeholder_signature(case["text"]), case["signature"]
    for case in placeholders["comparisons"]:
        verdict = compare_placeholders(case["source"], case["text"])
        yield f"占位符比较：{case['name']}", verdict, case["verdict"]

    signatures = load("signatures.json")
    secret = signatures["engine_callback_secret"]
    for case in signatures["tokens"]:
        token = callback_token(secret, case["tenant_id"], case["job_id"])
        yield f"令牌：{case['tenant_id']} {case['job_id']}", token, case["callback_token"]
    tenant = signatures["tokens"][0]["tenant_id"]
    for case in signatures["callbacks"]:
        token = callback_token(secret, tenant, case["job_id"])
        body = case["body"].encode("utf-8")
        args = (token, case["timestamp"], case["path"], body, case["signature"], case["now_ms"])
        yield f"签名：{case['name']}", verify_callback(*args), case["verdict"]

    for case in load("turns.json")["cases"]:
        for n, pair in enumerate(case["boxes"], 1):
            found = turned(pair["original"], case["from"], case["to"])
            near = all(abs(a - b) <= 0.02 for a, b in zip(found, pair["output"], strict=True))
            yield f"{case['name']}，第 {n} 个外框", near, True

    # 段清单样例里的原文摘要
    for example in load("documents/segments.json")["valid"]:
        for segment in example["data"]["segments"]:
            digest = sha256_hex(segment["source"])
            yield f"段 {segment['id']} 的原文摘要", segment["source_sha256"], digest

    # Schema 里的正则在 Python 里可用，且不放过末尾的换行（Python 的 $ 会匹配换行之前）
    for path in sorted(HERE.parent.glob("*.schema.json")):
        for pattern in set(patterns(json.loads(path.read_text(encoding="utf-8")))):
            yield f"{path.name} 的正则", re.search(pattern, "a\n"), None

    # 引擎填的实测值形状正确，PDF 能重新生成出同样的字节
    for entry in load("pdf/expected.json")["files"]:
        yield f"{entry['file']} 的 engine", engine_problems(entry.get("engine")), []
        data = make_pdfs.FILES[entry["file"]]()
        yield f"{entry['file']} 重新生成", hashlib.sha256(data).hexdigest(), entry["sha256"]
        yield f"{entry['file']} 字节数", len(data), entry["bytes"]
        yield f"{entry['file']} 与磁盘上的相同", data == (HERE / "pdf" / entry["file"]).read_bytes(), True


def main():
    total = failures = 0
    for name, actual, expected in checks():
        total += 1
        if actual != expected:
            failures += 1
            print(f"不一致  {name}\n  算出 {actual!r}\n  期望 {expected!r}")
    print(f"共 {total} 项，不一致 {failures} 项")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
