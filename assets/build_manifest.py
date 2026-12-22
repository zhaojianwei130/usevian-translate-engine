"""由本机已下载的资源目录生成清单：python assets/build_manifest.py ~/.cache/babeldoc

构建镜像时按清单核对。清单里没有的文件（如 MaruBuri）不进镜像。
"""

import hashlib
import json
import sys
from pathlib import Path

EXCLUDE = {"MaruBuri-Regular.ttf"}

root = Path(sys.argv[1]).expanduser()
files = {}
for path in sorted(p for p in root.rglob("*") if p.is_file()):
    if path.name in EXCLUDE or path.name.startswith("."):
        continue
    data = path.read_bytes()
    files[path.relative_to(root).as_posix()] = {
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
out = Path(__file__).with_name("manifest.json")
out.write_text(json.dumps({"files": files}, indent=1, ensure_ascii=False) + "\n", "utf-8")
print(len(files), "个文件，", sum(f["bytes"] for f in files.values()) >> 20, "MB")
