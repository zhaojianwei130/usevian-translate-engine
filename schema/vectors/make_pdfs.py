"""生成 pdf/ 下的自造 PDF。只用 Python 标准库，结果逐字节固定。

用法：python3 make_pdfs.py [输出目录]，默认写到本文件旁的 pdf/。
文字全部自编。字体只引用 PDF 标准字体（Helvetica、Times、Symbol），不嵌入。
"""

import hashlib
import pathlib
import sys

FONTS = {
    "F1": "Helvetica",
    "F2": "Helvetica-Bold",
    "F3": "Times-Italic",
    "F4": "Symbol",
}
LETTER = (0, 0, 612, 792)
FILE_ID = hashlib.md5(b"usevian-translate test vectors").digest()
PADDING = bytes.fromhex(
    "28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A"
)

SAME = "Record the reading before you close the valve."


def lit(text):
    """PDF 文字串。只用 ASCII。"""
    raw = text.encode("ascii")
    return b"(" + raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def runs(x, y, *parts):
    """一行文字，由几段不同字体组成：(字体, 字号, 文字[, 上移])。阅读器会自动接着排，不用算字宽。"""
    out = b"BT 1 0 0 1 %g %g Tm " % (x, y)
    for font, size, text, *rise in parts:
        out += b"/%s %g Tf %g Ts " % (font.encode(), size, rise[0] if rise else 0) + lit(text) + b" Tj "
    return out + b"ET\n"


def para(x, y, lines, font="F1", size=10, leading=14):
    return b"".join(runs(x, y - i * leading, (font, size, line)) for i, line in enumerate(lines))


def rule(x0, y0, x1, y1, width=0.6):
    return b"%g w %g %g m %g %g l S\n" % (width, x0, y0, x1, y1)


def rc4(key, data):
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    out = bytearray()
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + state[i]) % 256
        state[i], state[j] = state[j], state[i]
        out.append(byte ^ state[(state[i] + state[j]) % 256])
    return bytes(out)


def security(user, owner, permissions):
    """标准加密，第 3 版，128 位 RC4。返回加密字典和文件密钥。"""
    pad = lambda password: (password + PADDING)[:32]
    digest = hashlib.md5(pad(owner)).digest()
    for _ in range(50):
        digest = hashlib.md5(digest).digest()
    o = pad(user)
    for i in range(20):
        o = rc4(bytes(b ^ i for b in digest), o)
    key = hashlib.md5(pad(user) + o + (permissions & 0xFFFFFFFF).to_bytes(4, "little") + FILE_ID).digest()
    for _ in range(50):
        key = hashlib.md5(key).digest()
    u = hashlib.md5(PADDING + FILE_ID).digest()
    for i in range(20):
        u = rc4(bytes(b ^ i for b in key), u)
    u = u.ljust(32, b"\0")
    entry = b"<< /Filter /Standard /V 2 /R 3 /Length 128 /P %d /O <%s> /U <%s> >>" % (
        permissions,
        o.hex().encode(),
        u.hex().encode(),
    )
    return entry, key


def build(pages, box=LETTER, page_extra=b"", image=None, encrypt=None):
    """pages 是每页的内容流。image 为 (宽, 高, 1 位灰度数据)。encrypt 为 (打开密码, 权限密码, 权限位)。"""
    entry, key = security(*encrypt) if encrypt else (None, None)
    objects = []

    def add(body, stream=None):
        number = len(objects) + 1
        if stream is not None:
            if key:
                salt = number.to_bytes(3, "little") + b"\0\0"
                stream = rc4(hashlib.md5(key + salt).digest(), stream)
            body = body[:-2] + b"/Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        objects.append(body)
        return number

    count = len(pages)
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = b" ".join(b"%d 0 R" % (3 + i) for i in range(count))
    add(b"<< /Type /Pages /Count %d /Kids [%s] >>" % (count, kids))
    resources = 3 + 2 * count
    for i in range(count):
        add(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [%d %d %d %d] /Resources %d 0 R /Contents %d 0 R %s>>"
            % (*box, resources, 3 + count + i, page_extra)
        )
    for content in pages:
        add(b"<< >>", content)
    fonts = b" ".join(
        b"/%s << /Type /Font /Subtype /Type1 /BaseFont /%s %s>>"
        % (name.encode(), base.encode(), b"" if base == "Symbol" else b"/Encoding /WinAnsiEncoding ")
        for name, base in FONTS.items()
    )
    xobject = b"/XObject << /Im1 %d 0 R >> " % (resources + 1) if image else b""
    add(b"<< /Font << %s >> %s>>" % (fonts, xobject))
    if image:
        width, height, data = image
        add(
            b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 1 >>"
            % (width, height),
            data,
        )
    trailer = b"/Root 1 0 R /ID [<%s> <%s>]" % ((FILE_ID.hex().encode(),) * 2)
    if entry:
        # 加密字典自身的内容不加密
        trailer += b" /Encrypt %d 0 R" % add(entry)

    out = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer\n<< /Size %d %s >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, trailer, start)


def basic():
    page = runs(72, 700, ("F2", 18, "Water Station Handbook"))
    page += para(72, 664, [
        "Each station takes one sample in the morning and one in the evening. The",
        "operator writes the time, the temperature and the name of the site on the",
        "label, then stores the bottle in the cold box until the van arrives.",
    ])
    page += para(72, 600, [SAME])
    page += runs(
        72, 566,
        ("F1", 10, "Bottles must stay "), ("F2", 10, "below five degrees"), ("F1", 10, " during the whole trip to the laboratory."),
    )
    page += runs(72, 530, ("F2", 13, "Evening round"))
    page += para(72, 508, [
        "The evening round follows the same route in the opposite direction. Skip a",
        "site only when the road is closed, and say so in the daily report.",
    ])
    page += para(72, 458, [SAME])
    page += para(72, 424, ["1024"])
    return build([page])


def formula():
    page = runs(72, 700, ("F2", 16, "Flow Through a Pipe"))
    page += para(72, 668, [
        "The flow rate depends on the width of the pipe and on the speed of the water.",
        "For a round pipe we use the following relation.",
    ])
    page += runs(
        250, 616,
        ("F3", 14, "Q"), ("F1", 14, " = "), ("F4", 14, "p"), ("F3", 14, " r"), ("F3", 9, "2", 6), ("F3", 14, " v"),
    )
    page += runs(520, 616, ("F1", 10, "(1)"))
    page += runs(
        72, 572,
        ("F1", 10, "Here "), ("F3", 10, "r"), ("F1", 10, " is the radius of the pipe and "), ("F3", 10, "v"),
        ("F1", 10, " is the mean speed of the water."),
    )
    page += para(72, 538, ["Measure the radius twice and use the smaller value."])
    return build([page])


def table():
    rows = [
        ("Site", "Morning", "Evening", "Remark"),
        ("North gate", "7.2", "7.4", "Clear water"),
        ("Old bridge", "6.9", "7.0", "Slight smell"),
        ("Mill pond", "7.8", "7.7", "Green tint"),
    ]
    columns = (80, 210, 300, 390)
    page = runs(72, 700, ("F2", 16, "Weekly Readings"))
    page += para(72, 668, ["The table below lists the readings of the first week."])
    page += runs(72, 636, ("F1", 9, "Table 1. Acidity of the water at three sites"))
    for r, row in enumerate(rows):
        y = 606 - r * 24
        page += rule(72, y + 18, 520, y + 18)
        for x, cell in zip(columns, row):
            page += runs(x, y, ("F2" if r == 0 else "F1", 10, cell))
    page += rule(72, 516, 520, 516)
    for x in (72, 202, 292, 382, 520):
        page += rule(x, 516, x, 624)
    page += para(72, 484, ["Readings above eight must be repeated on the same day."])
    return build([page])


def cross_page():
    filler = [
        "Walk around the station before you open the door. Look for wet ground, broken",
        "glass and loose cables. Write down anything that was not there the day before.",
    ]

    def page(number, body):
        head = runs(72, 756, ("F1", 8, "Water Station Handbook"))
        return head + body + runs(290, 36, ("F1", 8, "Page %d of 2" % number))

    first = runs(72, 712, ("F2", 16, "Safety Walk"))
    for i in range(12):
        first += para(72, 680 - i * 44, filler)
    first += para(72, 148, [
        "If a pump makes a strange noise, switch it off at the red handle and wait until",
        "the wheel has stopped. Then call the control room, give the number of the pump",
        "and describe the noise in your own words, because the engineer on duty will use",
    ], leading=22)
    second = para(72, 712, [
        "that description to decide which tools to bring. Do not start the pump again",
        "before the engineer has signed the report.",
    ], leading=22)
    second += runs(72, 640, ("F2", 13, "After the walk"))
    second += para(72, 616, ["Hang the key back on its hook and sign the list next to the door."])
    return build([page(1, first), page(2, second)])


def cross_column():
    left = [
        "The river team meets every",
        "Monday at eight. Bring your",
        "boots, a dry jacket and the",
        "small red notebook.",
    ]
    page = runs(72, 712, ("F2", 16, "Notes for New Members"))
    for i in range(8):
        page += para(72, 676 - i * 70, left, leading=14)
    page += para(72, 116, [
        "Nobody goes near the weir",
        "alone, because the stones are",
    ])
    page += para(330, 676, [
        "slippery and the water is",
        "deeper than it looks.",
    ])
    page += para(330, 630, [
        "Lunch is at noon in the boat",
        "house. Tell the cook if there is",
        "something you cannot eat.",
    ])
    return build([page])


def geometry():
    """页面原点不在 (0, 0)，带裁剪框，并且顺时针旋转 90 度显示。文字在显示时是正的。"""

    def line(x, y, font, size, text):
        return b"BT /%s %g Tf 0 1 -1 0 %g %g Tm " % (font.encode(), size, x, y) + lit(text) + b" Tj ET\n"

    page = line(190, 140, "F2", 16, "Wide Map Sheet")
    page += line(240, 140, "F1", 10, "This page is shown on its side, so its boxes must be turned back.")
    page += line(254, 140, "F1", 10, "The page origin is not at zero either.")
    extra = b"/CropBox [110 60 702 832] /Rotate 90 "
    return build([page], box=(100, 50, 712, 842), page_extra=extra)


def scanned():
    """整页只有一张图，没有任何文字。图里是一行行假装成字的小黑块。"""
    width, height = 306, 396
    stride = (width + 7) // 8
    rows = []
    for y in range(height):
        row = bytearray(b"\xff" * stride)
        if 36 <= y < 360 and y % 12 < 6:
            for x in range(36, 270):
                block = (x // 5 + y // 12 * 7) % 9
                if block != 0 and x % 5 != 4 and (x * 3 + y * 5 + block) % 4 != 0:
                    row[x // 8] &= ~(0x80 >> x % 8) & 0xFF
        rows.append(bytes(row))
    page = b"q 612 0 0 792 0 0 cm /Im1 Do Q\n"
    return build([page], image=(width, height, b"".join(rows)))


def locked(user, permissions):
    page = runs(72, 700, ("F2", 16, "Key Register"))
    page += para(72, 668, ["Every key has a number and a hook of its own."])
    return build([page], encrypt=(user, b"example-owner", permissions))


FILES = {
    "basic.pdf": basic,
    "formula.pdf": formula,
    "table.pdf": table,
    "cross-page.pdf": cross_page,
    "cross-column.pdf": cross_column,
    "geometry.pdf": geometry,
    "scanned.pdf": scanned,
    # 不知道密码打不开
    "encrypted-open.pdf": lambda: locked(b"example-open", -4),
    # 不用密码能打开，但禁止修改（第 4 位）和复制（第 5 位）
    "encrypted-permissions.pdf": lambda: locked(b"", -4 & ~0b11000),
    # 只剩文件头和半个对象，没有任何页面可以修复
    "corrupted.pdf": lambda: basic()[:60],
}


def main():
    target = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent / "pdf"
    target.mkdir(parents=True, exist_ok=True)
    for name, make in FILES.items():
        (target / name).write_bytes(make())


if __name__ == "__main__":
    main()
