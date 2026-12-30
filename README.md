# Usevian Translate Engine

把一份 PDF 拆成带位置的文本段，再按给定的译文重新排版成译文 PDF 和双语 PDF。本仓库不翻译：不含提示词，不调用任何模型接口。

基于 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 0.8.2，按 AGPL-3.0 发布，见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。

## 工作方式

| 作业 | 输入 | 输出 |
| --- | --- | --- |
| `probe` | PDF | 页数、是否加密、权限、扫描页数、字数 |
| `extract` | PDF、解析参数 | 段清单：编号、页、外框、类别、原文 |
| `render` | PDF、段清单、译文、排版参数 | 译文 PDF、双语 PDF、逐段的版面报告 |

`render` 会重新解析一遍，切段与段清单不同就整个失败；排版后逐段读回文字，确认每条译文都在自己的位置上。

从引擎 0.4.8 起，两遍都会在分块前核对 PDF 的 `ActualText`（14.9.4）。有些字体把「口」的字形映射成部首「⼜」，规整后会误读为「又」。当标注只显示一个字形、只给出一个可见字符，且整份文件里同一字体对象的同一编码没有反例时，引擎才在工作副本里纠正该编码。规整后相同的映射保持原样。探查仍读取原件，双语版的原文页也保留原映射。旧版段清单需要重新解析。

格式、校验和错误码的约定在 [schema/CONTRACT.md](schema/CONTRACT.md)（该目录按 MIT 许可发布）。

## 目录

| 目录 | 内容 |
| --- | --- |
| `engine/translate_engine/` | 引擎。`upstream.py` 是唯一接触 BabelDOC 的文件 |
| `host/` | Cloudflare 宿主 Worker：队列、文件搬运、回调。容器本身不联网 |
| `schema/` | 作业契约，由使用方仓库同步过来，不在这里改 |
| `patches/` | 对 BabelDOC 的修改，构建镜像时打上 |
| `assets/` | 模型与字体的清单和核对脚本，文件本身不进仓库 |
| `test/` | 测试，所用 PDF 都现场生成或来自 `schema/vectors/` |
| `verification/` | 2026-12-22 选型时用的验证脚本和结果，不参与构建 |

## 本地运行

需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/)。

```sh
uv venv --python 3.12 && uv pip install babeldoc==0.8.2 jsonschema==4.26.0 zstandard==0.26.0 pytest==9.2.0
.venv/bin/babeldoc --warmup                 # 首次下载模型和字体到 ~/.cache/babeldoc
.venv/bin/python -m pytest -m "not model"   # 单元测试，约 10 秒
.venv/bin/python -m pytest -m model         # 解析与回填，要加载版面模型
```

这样装的是上游原版，`test/test_patch.py` 会跳过。要在本机用打过补丁的版本，另装 Rust 1.100.1 和 maturin 1.15.0，在打过 `patches/` 的源码包里运行 `maturin build --release --locked`。全部测试也可以在镜像里跑：

```sh
COPYFILE_DISABLE=1 tar -cf - test engine schema pyproject.toml | docker run --rm -i --user root --entrypoint sh usevian-translate-engine \
  -c 'pip install -q --target /pt pytest==9.2.0 && mkdir /t && tar -C /t -xf - && cd /t && HOME=/home/engine PYTHONPATH=/t/engine:/pt python -m pytest -q'
```

`test_vectors.py` 拿 `schema/vectors/pdf/expected.json` 里的回归基线逐段比较。基线的版本不是当前 `ENGINE_VERSION` 时这项测试失败：在镜像里设 `ENGINE_BASELINE_DIR=<目录>` 跑一遍 `model` 测试，把写出的结果交契约维护方审阅后同步过来。

`requirements.lock` 只用于 Linux x86-64 镜像，不含 BabelDOC，它由构建镜像时编译的轮子提供。

## 构建镜像

```sh
mkdir -p assets/cache && cp -R ~/.cache/babeldoc/ assets/cache/
rm -f assets/cache/fonts/MaruBuri-Regular.ttf   # 许可不明，引擎启动时用思源宋体代替
docker build -t usevian-translate-engine .
```

第一次构建要编译 BabelDOC 的 Rust 模块，2 核约需几十分钟，之后走缓存。内存不足时加 `--build-arg CARGO_JOBS=1`。

构建时按 `assets/manifest.json` 逐个核对摘要，多一个、少一个或不相符都会停下。更换资源后运行 `python assets/build_manifest.py ~/.cache/babeldoc` 重新生成清单。

容器在 8080 端口提供作业服务，接口说明在 `engine/translate_engine/server.py` 开头。它不联网，也没有鉴权，只能由宿主 Worker 访问。

## 已知限制

- 多字标注、连字、零宽字符、软连字符、相互冲突的标注不用于纠错。只认能确定编码宽度的字体。字体缺少 ToUnicode 时保留原读法，不补局部映射表，以免其他字失去原有的编码回退。加密文件、损坏后修复的文件、无法完整解析或超过纠错预算的文件沿用原读法。纠错时每个解压流最多 8 MiB，整份最多 32 MiB、500 万词元、65,536 个标注字形，表单最多嵌套 32 层。
- 译文里 20 个以上连着的点和空格（目录的点线）缩成 `......`，页码不再靠右对齐。核对和版面报告仍按收到的译文算；没有译文的段原样保留。
- 竖排文字不翻译，保留原文。靠旋转属性显示成正的页会先摆正，可以翻译。
- 扫描件要由使用方明确开启 `ocr_mode`，否则返回 `scanned`。
- 列表项靠行首的圆点、编号或短横线识别。圆点是画出来的（不是文字）时，同一段里至少两行左边有同样的图形才拆开；圆点是图片时认不出来，相邻几项会并成一段，译文也连排。
- 只识别左对齐和居中。右对齐的段落译后按左对齐排版。
- 改动上游版本后，旧的段清单不能再用，必须重新解析。

## 源码提供

通过网络向他人提供本服务时，须按 AGPL-3.0 第 13 条提供所运行版本的完整源码。
