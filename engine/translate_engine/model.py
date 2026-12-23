"""引擎内部的数据结构。与作业契约的 JSON 字段一一转换，转换写在 contract.py。"""

from __future__ import annotations

from dataclasses import dataclass

Box = tuple[float, float, float, float]


class EngineError(Exception):
    """带错误码的失败。message 只写数量和编号，不得包含原文或译文。"""

    def __init__(self, code: str, message: str = "", retryable: bool = False):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass
class Segment:
    id: str  # p{页}-{页内编号}，页从 1 开始，整份文件内唯一
    page: int
    order: int  # 整份文件内的阅读次序，从 1 起
    chunk: int
    kind: str
    bbox: Box
    source: str
    flow: int | None = None  # 同一段话被分页或分栏切开时，各部分带相同的值
    skip: str | None = None  # 引擎不接受译文的原因


@dataclass
class Region:
    page: int
    kind: str
    bbox: Box


@dataclass
class OutputPage:
    """仅译文 PDF 里的一页。摆正绕 MediaBox 转，系统那边没有这个框，要靠它换算坐标。"""

    page: int  # 原文件里的页号
    box: Box
    rotation: int


@dataclass
class Placed:
    """排版后一个段的实际情况。"""

    id: str
    page: int
    bbox: Box
    font_scale: float
    overflow: bool
    status: str  # translated | untranslated | rejected
    text: str  # 从排版结果读回的文字；只用来核对和算摘要，不写日志
