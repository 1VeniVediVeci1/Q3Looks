"""Sequential operations for one live, already approved Q3 43 PTP/IP session."""
from dataclasses import dataclass, replace
import queue
import struct
import time

from look_cube import parse_cube
from look_files import Asset, CORE_IDS, MAX_PACKAGE, from_cube, load_file, save_file, valid_name
from camera_photos import PhotoTransfer
from looks_text import Text, english
from wifi_looks import PtpError, read_looks

KEEPALIVE_SECONDS = 3.0


@dataclass(frozen=True)
class Entry:
    handle: int
    look_id: int
    name: str
    kind: int
    base: int | None

    @classmethod
    def from_row(cls, handle, row):
        look_id = row[0xd861]
        return cls(handle, look_id, row.get(0xdc44) or f'Look {look_id}', row[0xd864], row.get(0xd866))


def identities(table):
    # The menu index may shift after a deletion. It is never the deletion key.
    return {h: Entry.from_row(h, row) for h, row in table.items()}


class LookSession:
    """Only the Native WLAN worker may touch the camera or the association."""

    def __init__(self, commands, events, stop):
        self.commands = commands
        self.events = events
        self.stop = stop

    def run(self, cam, capacity, table, connected):
        self.cam = cam
        self.connected = connected
        self.pulse = 0.0
        self.photos = PhotoTransfer(cam, self.events, self.stop, self.service)
        try:
            self.catalog(capacity, table)
            while not self.stop.is_set():
                self.service()
                try:
                    operation, args = self.commands.get(timeout=.1)
                except queue.Empty:
                    continue
                if self.stop.is_set():
                    break
                try:
                    self.execute(operation, args)
                except PtpError as exc:
                    if exc.rc == 0x2003:  # SessionNotOpen
                        raise
                    self.events.put(('issue', str(exc)))
                except ValueError as exc:
                    self.events.put(('issue', str(exc)))
        finally:
            self.events.put(('leaving', None))

    def service(self):
        if time.monotonic() >= self.pulse:
            self.check_link()
            self.pulse = time.monotonic() + KEEPALIVE_SECONDS
            self.cam.read(0x901d)
        else:
            self.cam.check_channels()

    def execute(self, operation, args):
        if operation == 'prepare':
            self.events.put(('preview', self.prepare(*args)))
            return
        if operation == 'read_lut':
            self.events.put(('export_ready', self.read_lut(*args)))
            return
        if operation == 'refresh':
            self.refresh()
            message = '已从相机刷新滤镜列表。'
        elif operation == 'import':
            message = self.upload(*args)
        elif operation == 'delete':
            message = self.delete(*args)
        elif operation == 'export':
            message = self.export(*args)
        elif operation == 'photos':
            message = self.photos.scan(*args)
        elif operation == 'download':
            message = self.photos.download(*args)
        else:
            raise ValueError('不支持的相机操作。')
        self.events.put(('done', message))

    def catalog(self, capacity, table):
        self.capacity = capacity
        self.table = table
        self.entries = identities(table)
        downloads = [self.entries[h] for h in sorted(table, key=lambda h: table[h][0xd862])
                     if self.entries[h].kind != 1]
        if not len(downloads) <= capacity <= 9:
            raise RuntimeError('相机返回的滤镜容量异常，请重新连接。')
        self.events.put(('catalog', (capacity, downloads)))

    def check_link(self):
        self.cam.check_channels()
        if not self.connected():
            raise RuntimeError('相机 Wi-Fi 已断开，本次会话已结束。')

    def refresh(self):
        self.check_link()
        self.catalog(*read_looks(self.cam))

    def check_target(self, entry):
        if self.entries.get(entry.handle) != entry:
            raise ValueError('相机列表已变化。请重新选择滤镜，未执行原操作。')
        if (entry.kind not in (2, 3) or entry.look_id in CORE_IDS or not self.table[entry.handle].get(0xdc44)
                or not 0 < entry.look_id < 0xffffffff or not 0x20000010 < entry.handle <= 0x2000ffff):
            raise ValueError('只能操作下载的照片滤镜，不能操作内置风格或未知记录。')

    def prepare(self, path):
        try:
            source = load_file(path)
        except OSError as exc:
            raise ValueError('无法读取所选文件，请检查文件和访问权限。') from exc
        if isinstance(source, Asset):
            return source, source.name, source.look_id
        if source.base.lower() not in ('', 'standard', 'monochrome'):
            raise ValueError('CUBE 的基础风格须为 Standard 或 Monochrome。')
        taken = {row.look_id for row in self.entries.values()}
        look_id = source.look_id
        if look_id is None:
            look_id = next(n for n in range(1001, 1002 + len(taken)) if n not in taken)
        name = next((s for s in (source.title, path.stem) if valid_name(s)), f'Look {look_id}')
        return source, name, look_id

    def check_writable(self):
        builtins = {row.look_id for row in self.entries.values() if row.kind == 1}
        if builtins != CORE_IDS or any(not 0x20000000 < h <= 0x2000ffff or not row.get(0xdc44)
                                      for h, row in self.table.items()):
            raise ValueError('机身滤镜表与 Q3 43 不符，未提交更改。')

    def change(self, action, expected, op, *params, data=None, removed=None):
        self.check_writable()
        self.check_link()
        if self.stop.is_set():
            raise ValueError('已取消，未提交更改。')
        before = self.entries
        # Once submitted, finish the readback even if Disconnect was clicked.
        # Never use the busy-retrying read helper for a mutating transaction.
        try:
            self.cam.operation(op, *params, data=data)
        except PtpError:
            raise
        except (OSError, RuntimeError, struct.error) as exc:
            raise RuntimeError(Text(
                f'{action}结果未知，未重试。请重新连接并核对机身列表。',
                f'{english(action)} result unknown. No retry was attempted. Reconnect and check the camera’s Look list.',
            )) from exc
        # 5.0.0 can acknowledge a delete before GetLookPropList reflects it.
        # Wait only on the exact old list. Never retry the write, or interpret
        # an unrelated change as completion of this operation.
        try:
            delays = (0, .3, .45, .75, 1.5)
            if removed is not None:
                deadline = time.monotonic() + 5
                while not removed.wait(.1):
                    if time.monotonic() >= deadline:
                        # Some cameras advertise LookRemoved but never report it.
                        # Even then, the table, not the timeout, decides the result.
                        delays = (0,)
                        break
                    self.service()
            elif op == 0x9038:
                delays = delays[1:]
            for delay in delays:
                if delay:
                    time.sleep(delay)
                    self.service()
                self.refresh()
                if self.entries == expected:
                    return
                if self.entries != before:
                    raise ValueError(Text(
                        f'{action}后的列表与预期不符，请核对机身。未重试。',
                        f'{english(action)}: the Look list differs from what was expected. '
                        'Check the camera. No retry was attempted.',
                    ))
        except (OSError, RuntimeError, struct.error) as exc:
            raise RuntimeError(Text(
                f'机身已回应{action}，但未能读回列表。请重新连接后核对，勿重复操作。',
                f'The camera acknowledged the {english(action).lower()} request, but the Look list could not be read. '
                'Reconnect and check the list. Do not repeat the operation.',
            )) from exc
        raise ValueError(Text(
            f'相机已接收{action}指令，列表仍未更新。请稍后刷新核对，不要重复提交。',
            f'The camera received the {english(action).lower()} request, but the Look list has not updated. '
            'Refresh the list later to check. Do not send the request again.',
        ))

    def upload(self, source, name, look_id, icon=None):
        if isinstance(source, Asset):
            asset = source if icon is None else replace(source, icon=icon)
        else:
            asset = from_cube(source, name, look_id, icon)
        self.refresh()
        before = self.entries
        if sum(row.kind != 1 for row in before.values()) >= self.capacity:
            raise ValueError('相机没有剩余位置，未写入。')
        if any(row.look_id == asset.look_id or row.name.casefold() == asset.name.casefold()
               for row in before.values()):
            raise ValueError('相机中已有相同名称或 ID 的滤镜，未覆盖。')
        handle = max(before, default=0) + 1
        if not 0x20000010 < handle <= 0x2000ffff:
            raise ValueError('没有可用的下载记录编号，未写入。')
        payload = asset.pack(handle)
        wanted = Entry(handle, asset.look_id, asset.name, asset.kind, asset.base)
        self.change('导入', {**before, handle: wanted}, 0x9035, data=payload)
        return Text(f'已导入「{asset.name}」，并已从机身列表确认。',
                    f'Imported “{asset.name}” and verified it on the camera’s Look list.')

    def delete(self, entry):
        self.refresh()
        self.check_target(entry)
        expected = self.entries.copy()
        del expected[entry.handle]
        with self.cam.watch_removal(entry.handle) as removed:
            self.change('删除', expected, 0x9038, entry.handle, removed=removed)
        return Text(f'已删除「{entry.name}」，并已从机身列表确认。',
                    f'Deleted “{entry.name}” and confirmed its removal from the camera’s Look list.')

    def asset_field(self, entry, code):
        value = self.table[entry.handle].get(code)
        if value is not None:
            return value
        # The usual 9033 list contains no LUT or icon. 903E returns one value,
        # not another property list. A PTP byte array starts with its count.
        try:
            raw = self.cam.read(0x903e, entry.handle, code)
        except PtpError as exc:
            if exc.rc != 0xa801:
                raise
            if code == 0xd860:
                raise ValueError(Text(
                    f'机身未提供「{entry.name}」的 LUT（0xA801），无法导出。',
                    f'Cannot export “{entry.name}”. The camera did not provide its LUT (0xA801).',
                )) from exc
            raise ValueError('机身不提供图标（0xA801），可改为导出 .cube。') from exc
        if len(raw) >= 4 and int.from_bytes(raw[:4], 'little') == len(raw) - 4:
            raw = raw[4:]
        if not raw:
            raise ValueError('机身未提供该属性。')
        # Unwrapped data is accepted only by the CUBE / BMP parser below.
        return raw

    def read_lut(self, entry):
        # Both output formats require the camera LUT. Ask for a path only if it exists.
        self.refresh()
        self.check_target(entry)
        lut = self.asset_field(entry, 0xd860)
        cube = parse_cube(lut)
        if cube.look_id is not None and cube.look_id != entry.look_id:
            raise ValueError('机身 LUT 与选中滤镜的 ID 不符。')
        return entry, lut

    def export(self, entry, lut, path):
        suffix = path.suffix.lower()
        if suffix not in ('.cube', '.q3look'):
            raise ValueError('导出文件名应以 .cube 或 .q3look 结尾。')
        data = lut
        if suffix == '.q3look':
            icon = self.asset_field(entry, 0xdc86)
            asset = Asset(entry.look_id, entry.name, entry.kind, entry.base, lut, icon)
            asset.validate()
            data = asset.pack(entry.handle)
            if len(data) > MAX_PACKAGE:
                raise ValueError('相机数据超过单个滤镜包的大小上限。')
        self.refresh()
        self.check_target(entry)
        if self.stop.is_set():
            raise ValueError('已取消导出。')
        try:
            save_file(path, data)
        except OSError as exc:
            raise ValueError('无法保存滤镜，请检查目标位置和文件权限。') from exc
        return Text(f'已从相机导出「{entry.name}」到 {path.name}。',
                    f'Exported “{entry.name}” from the camera to {path.name}.')
