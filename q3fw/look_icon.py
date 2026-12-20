"""Monochrome camera menu labels, drawn off-screen with Windows fonts."""
import ctypes as c
from functools import lru_cache
import re
import struct


WIDTH, HEIGHT, STRIDE = 180, 90, 24


def suggest_label(name: str) -> str:
    # Do not let the common camera prefix, export version or cube size win.
    words = re.findall('[A-Z0-9]+', name.upper())
    useful = [word for word in words if word not in {'Q3', 'Q343', 'TO', 'X2DII', 'SDR', 'STYLE', 'LUT', 'CUBE'}]
    while len(useful) > 1 and re.fullmatch(r'V\d+|17|33|65', useful[-1]):
        useful.pop()
    if not useful:
        return words[0][:4] if words else 'LOOK'
    if len(useful) == 1:
        return {'NATURAL': 'NAT'}.get(useful[0], useful[0][:4])
    suffix = useful.pop()[-3:] if useful[-1].isdigit() else ''
    initials = ''.join(word[0] for word in useful)
    return initials[:4 - len(suffix)] + suffix


def _lettering(text):
    # Monochrome device bitmap: top-down, WORD-aligned rows. No Tk window,
    # screen capture or dependency on the user's desktop scaling is needed.
    gdi = c.WinDLL('gdi32')
    handle = c.c_void_p
    for func in (gdi.CreateCompatibleDC, gdi.CreateBitmap, gdi.CreateFontW, gdi.SelectObject):
        func.restype = handle
    gdi.SelectObject.argtypes = (handle, handle)
    width, height = 512, 160
    bits = c.create_string_buffer(width * height // 8)
    dc = handle(gdi.CreateCompatibleDC(None))
    bitmap = handle(gdi.CreateBitmap(width, height, 1, 1, bits))
    # NONANTIALIASED_QUALITY keeps strokes solid on the camera's 1-bit display.
    font = handle(gdi.CreateFontW(-108, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 3, 0, 'Arial'))
    try:
        if not (dc and bitmap and font and gdi.SelectObject(dc, bitmap) and gdi.SelectObject(dc, font)):
            raise ValueError('Windows 无法创建图标画布。')
        gdi.SetBkColor(dc, 0)
        gdi.SetTextColor(dc, 0xffffff)
        if not gdi.TextOutW(dc, 8, 4, text, len(text)) or gdi.GetBitmapBits(bitmap, len(bits), bits) != len(bits):
            raise ValueError('Windows 无法绘制图标。')
    finally:
        gdi.DeleteDC(dc)
        gdi.DeleteObject(font)
        gdi.DeleteObject(bitmap)
    rows = [int.from_bytes(bits[i:i + width // 8], 'big') for i in range(0, len(bits), width // 8)]
    ink = 0
    for row in rows:
        ink |= row
    if not ink:
        raise ValueError('图标没有可见文字。')
    first = next(i for i, row in enumerate(rows) if row)
    last = next(i for i, row in enumerate(reversed(rows)) if row)
    right = (ink & -ink).bit_length() - 1
    return [row >> right for row in rows[first:height - last]], ink.bit_length() - right


def make_icon(name: str, label: str | None = None) -> bytes:
    if label is None:
        label = suggest_label(name)
    if not re.fullmatch('[A-Za-z0-9]{1,4}', label):
        raise ValueError('图标请输入 1–4 位英文字母或数字。')
    return _render(label.upper())


@lru_cache(maxsize=32)
def _render(text):
    rows, width = _lettering(text)
    # Center the actual ink, not the font's advance box. Keep a clear margin
    # and slightly condense longer labels instead of shrinking all four letters.
    scale = min(62 / len(rows), 156 / width / .78)
    w, h = min(156, round(width * scale)), round(len(rows) * scale)
    left, top = (WIDTH - w) // 2, (HEIGHT - h) // 2
    masks = [1 << (width - 1 - int((x + .5) * width / w)) for x in range(w)]
    pixels = bytearray((b'\xff' * 22 + b'\xf0\x00') * HEIGHT)
    for y in range(h):
        row = rows[int((y + .5) * len(rows) / h)]
        offset = (HEIGHT - 1 - top - y) * STRIDE
        for x, mask in enumerate(masks, left):
            if row & mask:
                pixels[offset + x // 8] &= ~(0x80 >> (x % 8))

    # Preserve the camera's 4-byte scanline and file alignment.
    header = struct.pack('<2sIHHI', b'BM', 62 + len(pixels) + 2, 0, 0, 62)
    info = struct.pack('<IiiHHIIiiII', 40, WIDTH, HEIGHT, 1, 1, 0, len(pixels), 3780, 3780, 2, 2)
    palette = b'\x00\x00\x00\x00\xff\xff\xff\x00'
    return header + info + palette + pixels + b'\x00\x00'


def preview_pgm(icon: bytes) -> bytes:
    """Decode the exact BMP being sent, including an imported package's palette."""
    shades = [sum(icon[i:i+3]) // 3 for i in (54, 58)]
    gray = bytearray(b'P5\n180 90\n255\n')
    for y in reversed(range(HEIGHT)):
        start = 62 + y * STRIDE
        gray.extend(shades[(icon[start + x // 8] >> (7 - x % 8)) & 1] for x in range(WIDTH))
    return bytes(gray)
