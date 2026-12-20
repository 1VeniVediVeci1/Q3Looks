"""Local photo Look files. A .q3look contains one six-field asset, never a session."""
from dataclasses import dataclass
from pathlib import Path
import re
import struct
from tempfile import NamedTemporaryFile

from look_cube import MAX_CUBE_BYTES, make_icon, parse_cube, render_cube
from look_observer import properties
from looks_text import Text


CORE_IDS = {11, 12, 13, 15, 16}
PHOTO_FIELDS = {0xd861: 6, 0xdc44: 0xffff, 0xdc86: 0x4002,
                0xd860: 0x4002, 0xd864: 6, 0xd866: 6}
MAX_PACKAGE = 1024 * 1024



def valid_name(name):
    return bool(name and name == name.strip() and re.fullmatch(r'[A-Za-z0-9_ -]{1,64}', name))


def check_icon(data):
    if (len(data) != 2224 or data[:2] != b'BM' or struct.unpack_from('<I', data, 2)[0] != len(data)
            or struct.unpack_from('<IIiiHHI', data, 10) != (62, 40, 180, 90, 1, 1, 0)):
        raise ValueError('滤镜图标必须是 180 × 90 的单色 BMP。')


@dataclass(frozen=True, repr=False)
class Asset:
    look_id: int
    name: str
    kind: int
    base: int
    lut: bytes
    icon: bytes

    def pack(self, handle):
        # Replace all six object handles together; never replay a file's handle.
        fields = (self.look_id, self.name, self.icon, self.lut, self.kind, self.base)
        output = bytearray(struct.pack('<I', len(fields)))
        for (code, dtype), value in zip(PHOTO_FIELDS.items(), fields, strict=True):
            output.extend(struct.pack('<IHH', handle, code, dtype))
            if dtype == 6:
                output.extend(struct.pack('<I', value))
            elif dtype == 0xffff:
                encoded = (value + '\0').encode('utf-16le')
                output.extend(bytes([len(encoded) // 2]) + encoded)
            else:
                output.extend(struct.pack('<I', len(value)) + value)
        return bytes(output)

    def validate(self):
        if self.kind not in (2, 3) or self.base not in (0, 1):
            raise ValueError('只支持可下载的照片滤镜，不支持内置风格和视频 LUT。')
        if not 0 < self.look_id < 0xffffffff or self.look_id in CORE_IDS:
            raise ValueError('滤镜 ID 无效或属于内置风格。')
        if not valid_name(self.name):
            raise ValueError('滤镜名称须为 1–64 位英文字母、数字、空格、短横线或下划线。')
        check_icon(self.icon)
        cube = parse_cube(self.lut)
        if cube.size != 17:
            raise ValueError('滤镜包中的 LUT 必须为 17³。其他尺寸请用 .cube 文件导入。')
        if cube.look_id is not None and cube.look_id != self.look_id:
            raise ValueError('LUT 与滤镜包中的 ID 不一致。')
        if cube.title and cube.title != self.name:
            raise ValueError('LUT 与滤镜包中的名称不一致。')
        if cube.base and cube.base.lower() != ('standard', 'monochrome')[self.base]:
            raise ValueError('LUT 与滤镜包中的基础风格不一致。')


def unpack_asset(data):
    if len(data) > MAX_PACKAGE:
        raise ValueError('照片滤镜包超过 1 MiB。')
    try:
        records = properties(data, full=True)
    except (IndexError, ValueError, struct.error) as exc:
        raise ValueError('滤镜包不完整或格式不正确。') from exc
    if len(records) != 1:
        raise ValueError('请选择只包含一个滤镜的文件。')
    fields = next(iter(records.values()))
    if len(fields) != len(PHOTO_FIELDS) or {k: t for k, t, _, _ in fields} != PHOTO_FIELDS:
        raise ValueError('需要包含名称、LUT、图标和风格信息的完整照片滤镜包。')
    row = {code: value for code, _, _, value in fields}
    asset = Asset(row[0xd861], row[0xdc44], row[0xd864], row[0xd866], row[0xd860], row[0xdc86])
    asset.validate()
    return asset


def load_file(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in ('.cube', '.q3look', '.bin'):
        raise ValueError('请选择 .cube、.q3look 或照片滤镜 .bin 文件。')
    limit = MAX_CUBE_BYTES if suffix == '.cube' else MAX_PACKAGE
    with path.open('rb') as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError(Text(
            f'文件大于 {limit // 1024**2} MiB，请选择单个照片滤镜。',
            f'The file exceeds {limit // 1024**2} MiB. Choose a file containing a single photo Look.',
        ))
    if suffix != '.cube':
        return unpack_asset(data)
    return parse_cube(data)


def from_cube(cube, name, look_id, icon=None):
    if not valid_name(name):
        raise ValueError('名称限 1–64 位英文字母、数字、空格、短横线和下划线。')
    if not 0 < look_id < 0xffffffff or look_id in CORE_IDS:
        raise ValueError('不能使用内置或无效的滤镜 ID。')
    base = cube.base.lower() or 'standard'
    if base not in ('standard', 'monochrome'):
        raise ValueError('CUBE 的基础风格须为 Standard 或 Monochrome。')
    if icon is None:
        icon = make_icon(name)
    return Asset(look_id, name, 2, int(base == 'monochrome'), render_cube(cube, name, look_id), icon)


def save_file(path, data):
    """Replace an explicitly chosen destination only after all bytes are ready."""
    path = Path(path)
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temp = Path(output.name)
            output.write(data)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
