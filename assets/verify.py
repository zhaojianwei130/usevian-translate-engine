"""核对资源目录与清单完全一致：python assets/verify.py <目录>。构建镜像时运行，不符就停。"""

import hashlib
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
want = json.loads(Path(__file__).with_name("manifest.json").read_text("utf-8"))["files"]
have = {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}
bad = [n for n in want if n not in have] + [n for n in have if n not in want]
bad += [
    n for n in want
    if n in have and hashlib.sha256(have[n].read_bytes()).hexdigest() != want[n]["sha256"]
]
if bad:
    sys.exit(f"资源与清单不符，共 {len(bad)} 个：{bad[:5]}")
print("资源核对通过，共", len(want), "个文件")
