"""Read normalized 3D CUBE files and prepare Q3 photo Look assets offline."""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import StringIO
from itertools import product

from look_icon import make_icon
from looks_text import Text


MAX_CUBE_BYTES = 32 * 1024 * 1024
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_DOMAINS = {"DOMAIN_MIN": (0, 0, 0), "DOMAIN_MAX": (1, 1, 1), "LUT_3D_INPUT_RANGE": (0, 1)}
RGB = tuple[float, float, float]


@dataclass(frozen=True)
class Cube:
    title: str
    look_id: int | None
    size: int
    base: str
    points: tuple[RGB, ...]


def _values(fields: list[str], count: int, line: int) -> tuple[Decimal, ...]:
    if len(fields) != count or not all(_NUMBER.fullmatch(s) for s in fields):
        raise ValueError(Text(f"CUBE 第 {line} 行应为 {count} 个有限数值",
                              f"CUBE line {line}: expected {count} finite numbers."))
    try:
        values = tuple(Decimal(s) for s in fields)
    except InvalidOperation as exc:
        raise ValueError(Text(f"CUBE 第 {line} 行数值无效", f"CUBE line {line}: invalid number.")) from exc
    if not all(0 <= v <= 1 for v in values):
        raise ValueError(Text(f"CUBE 第 {line} 行数值超出 0–1 范围，不能直接导入",
                              f"CUBE line {line}: values must be in the 0–1 range for direct import."))
    return values


def parse_cube(data: bytes) -> Cube:
    if len(data) > MAX_CUBE_BYTES:
        raise ValueError("CUBE 文件超过 32 MiB")
    try:
        lines = StringIO(data.decode("utf-8-sig"), newline=None)
    except UnicodeDecodeError as exc:
        raise ValueError("CUBE 文件必须是 UTF-8 或 ASCII 文本") from exc

    title = base = ""
    look_id = None
    size = 0
    seen = set()
    points = []
    for line, raw in enumerate(lines, 1):
        text = raw.strip()
        if not text:
            continue
        if text.startswith("#"):
            key, sep, value = text[1:].partition(":")
            key, value = key.strip(), value.strip()
            if key == "Unique Leica Look ID":
                if look_id is not None or not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > 0xFFFFFFFF:
                    raise ValueError(Text(f"CUBE 第 {line} 行的 Look ID 无效或重复",
                                          f"CUBE line {line}: invalid or duplicate Look ID."))
                look_id = int(value)
            elif key == "Based Filmstyle Mode":
                if base or not sep or not value:
                    raise ValueError(Text(f"CUBE 第 {line} 行的基础风格为空或重复",
                                          f"CUBE line {line}: missing or duplicate base style."))
                base = value
            continue

        fields = text.partition("#")[0].split()
        key = fields[0]
        if key.startswith("LUT_1D_"):
            raise ValueError("不支持一维或混合 LUT，请导出纯三维 CUBE")
        if key in _DOMAINS or key in ("TITLE", "LUT_3D_SIZE"):
            if points or key in seen:
                raise ValueError(Text(f"CUBE 第 {line} 行的 {key} 重复或出现在数据之后",
                                      f"CUBE line {line}: {key} is repeated or appears after the data."))
            seen.add(key)
            args = fields[1:]
            if key == "TITLE":
                match = re.fullmatch(r'TITLE\s+"([^"\x00]*)"\s*(?:#.*)?', text)
                if not match:
                    raise ValueError(Text(f"CUBE 第 {line} 行的标题必须用双引号括起",
                                          f"CUBE line {line}: enclose the title in double quotes."))
                title = match[1]
            elif key == "LUT_3D_SIZE":
                if len(args) != 1 or not re.fullmatch(r"[0-9]{1,2}", args[0]) or not 2 <= int(args[0]) <= 65:
                    raise ValueError("CUBE 的 LUT_3D_SIZE 必须是 2–65 的整数")
                size = int(args[0])
            else:
                if "LUT_3D_INPUT_RANGE" in seen and ("DOMAIN_MIN" in seen or "DOMAIN_MAX" in seen):
                    raise ValueError("不能混用 LUT_3D_INPUT_RANGE 和 DOMAIN_MIN/MAX")
                expected = _DOMAINS[key]
                if _values(args, len(expected), line) != expected:
                    raise ValueError(Text(f"CUBE 第 {line} 行的 {key} 非标准，仅支持 0–1 输入域",
                                          f"CUBE line {line}: {key} must specify the standard 0–1 input range."))
            continue

        if not size:
            raise ValueError(Text(f"CUBE 第 {line} 行无法识别，数据前需要 LUT_3D_SIZE",
                                  f"Unrecognized CUBE line {line}. Specify LUT_3D_SIZE before the data."))
        if len(points) >= size ** 3:
            raise ValueError(Text(f"CUBE 第 {line} 行超出声明的 {size ** 3} 个节点",
                                  f"CUBE line {line}: more than the declared {size ** 3} points."))
        r, g, b = _values(fields, 3, line)
        points.append((float(r), float(g), float(b)))

    if not size:
        raise ValueError("CUBE 缺少 LUT_3D_SIZE")
    if len(points) != size ** 3:
        raise ValueError(Text(f"CUBE 需要 {size ** 3} 个 RGB 节点，实际只有 {len(points)} 个",
                              f"The CUBE file requires {size ** 3} RGB points but contains only {len(points)}."))
    return Cube(title, look_id, size, base, tuple(points))


def _mix(a: RGB, b: RGB, t: float) -> RGB:
    if t == 0:
        return a
    if t == 1:
        return b
    return tuple((1 - t) * x + t * y for x, y in zip(a, b))


def _resample(cube: Cube):
    # CUBE stores red fastest. At the upper endpoint use the final cell with t=1.
    n, points = cube.size, cube.points
    axis = []
    for i in range(17):
        pos = i * (n - 1) / 16
        left = min(int(pos), n - 2)
        axis.append((left, pos - left))

    def plane(i, tr, tg):
        lo = _mix(points[i], points[i + 1], tr)
        hi = _mix(points[i + n], points[i + n + 1], tr)
        return _mix(lo, hi, tg)

    for (b, tb), (g, tg), (r, tr) in product(axis, repeat=3):
        start = (b * n + g) * n + r
        yield _mix(plane(start, tr, tg), plane(start + n * n, tr, tg), tb)


def render_cube(cube: Cube, name: str, look_id: int) -> bytes:
    if not re.fullmatch(r"[\w -]{1,64}", name) or not name.strip():
        raise ValueError("滤镜名称须为 1–64 个字母、数字、下划线、短横线或空格，不能全为空格")
    if type(look_id) is not int or not 0 <= look_id <= 0xFFFFFFFF:
        raise ValueError("Look ID 必须为 32 位无符号整数")
    base = (cube.base or 'Standard').capitalize()
    if base not in ('Standard', 'Monochrome'):
        raise ValueError('无法识别 CUBE 声明的基础风格。')
    header = (
        "#Created by: leica-q3-looks\n"
        f"#Unique Leica Look ID: {look_id}\n"
        f"#Based Filmstyle Mode: {base}\n\n"
        f'TITLE "{name}"\n\n'
        "#LUT size\nLUT_3D_SIZE 17\n\n"
        "#data domain\nDOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1.0 1.0 1.0\n\n"
        "#LUT data points\n"
    )
    points = cube.points if cube.size == 17 else _resample(cube)
    body = "".join(f"{r:.6f} {g:.6f} {b:.6f}\n" for r, g, b in points)
    return (header + body).encode("utf-8")
