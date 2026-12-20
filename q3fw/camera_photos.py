"""Read original JPEG and DNG files through the existing Windows camera session."""
from dataclasses import dataclass
from datetime import datetime
from itertools import count
import os
from pathlib import Path
import struct
from tempfile import NamedTemporaryFile
import time

from looks_text import Text, english
from wifi_looks import PtpError


@dataclass(frozen=True)
class Photo:
    handle: int
    storage: int
    parent: int
    name: str
    size: int
    date: str

    @property
    def captured(self):
        try:
            return datetime.strptime(self.date[:15], '%Y%m%dT%H%M%S').strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            return ''


def _ids(raw):
    if len(raw) < 4 or int.from_bytes(raw[:4], 'little') * 4 != len(raw) - 4:
        raise ValueError('相机返回的存储卡目录不完整，请刷新。')
    return [value for value, in struct.iter_unpack('<I', raw[4:])]


def _string(raw, pos):
    if pos >= len(raw):
        raise ValueError('相机返回的照片信息不完整。')
    end = pos + 1 + 2 * raw[pos]
    if end > len(raw):
        raise ValueError('相机返回的文件名或时间不完整。')
    return raw[pos + 1:end].decode('utf-16le').removesuffix('\0'), end


def _photo(handle, raw):
    # PTP ObjectInfo has 52 fixed bytes, then counted UTF-16 strings.
    if len(raw) < 53:
        raise ValueError('相机返回的文件信息不完整。')
    storage, fmt, size = struct.unpack_from('<IH2xI', raw)
    if fmt == 0x3001:  # Association / directory
        return None
    name, pos = _string(raw, 52)
    if not name.lower().endswith(('.jpg', '.jpeg', '.dng')):
        return None
    # Camera filenames are leaf names, never paths or Windows device names.
    if any(ch in name for ch in '/\\:') or os.path.isreserved(name):
        raise ValueError('存储卡中的照片文件名不适用于 Windows。')
    date, _ = _string(raw, pos) if pos < len(raw) else ('', pos)
    parent, = struct.unpack_from('<I', raw, 38)
    return Photo(handle, storage, parent, name, size, date)


def _publish(temp, path):
    # On Windows rename fails if the target exists. Never replace another photo.
    for index in count():
        target = path if not index else path.with_stem(f'{path.stem} ({index})')
        try:
            temp.rename(target)
        except FileExistsError:
            continue
        return target


class PhotoTransfer:
    def __init__(self, cam, events, stop, service):
        self.cam = cam
        self.events = events
        self.stop = stop
        self.service = service
        self.photos = {}

    def scan(self, cancel):
        self.photos.clear()
        handles = []
        for storage in _ids(self.cam.read(0x1004)):
            if self.stop.is_set() or cancel.is_set():
                return '已取消读取。'
            self.service()
            # Zero format and association select all formats at every depth.
            handles.extend(_ids(self.cam.read(0x1007, storage, 0, 0)))
        if not handles:
            return '未找到照片，请检查相机存储卡。'
        batch = []
        last = 0
        skipped = 0
        for index, handle in enumerate(reversed(handles), 1):
            if self.stop.is_set() or cancel.is_set():
                break
            self.service()
            try:
                photo = _photo(handle, self.cam.read(0x1008, handle))
            except PtpError as exc:
                if exc.rc != 0x2009:  # Removed since GetObjectHandles
                    raise
                skipped += 1
                continue
            except ValueError:
                skipped += 1
                continue
            if photo is not None and handle not in self.photos:
                self.photos[handle] = photo
                batch.append(photo)
            now = time.monotonic()
            if now - last >= .25 or len(batch) >= 100:
                if batch:
                    self.events.put(('photo_batch', tuple(batch)))
                    batch.clear()
                self.events.put(('progress', Text(
                    f'正在读取目录 {index}/{len(handles)} · 已找到 {len(self.photos)} 个照片文件',
                    f'Scanning {index}/{len(handles)} · Photo files found: {len(self.photos)}',
                )))
                last = now
        if batch:
            self.events.put(('photo_batch', tuple(batch)))
        state = '已停止读取' if cancel.is_set() else '读取完成'
        note = Text(f'，跳过 {skipped} 个无法读取的项目', f'. Unreadable items skipped: {skipped}') if skipped else ''
        return Text(
            f'{state}，找到 {len(self.photos)} 个照片文件{note}。',
            f'{english(state)}. Photo files found: {len(self.photos)}{english(note)}.',
        )

    def download(self, photos, directory, cancel):
        saved = renamed = 0
        for photo in photos:
            if cancel.is_set() or self.stop.is_set():
                break
            self.service()
            try:
                if self.photos.get(photo.handle) != photo:
                    raise ValueError('照片不在当前列表中，请刷新后重新选择。')
                current = _photo(photo.handle, self.cam.read(0x1008, photo.handle))
                if current != photo:
                    raise ValueError('照片已变化，请刷新后重新选择。')
                if not 0 < photo.size < 0xffffffff:
                    raise ValueError('机身未提供有效的原片大小。')
                if cancel.is_set() or self.stop.is_set():
                    break
                label = f'{saved + 1}/{len(photos)} · {photo.name}'
                result = self._save(photo, directory, cancel, label)
            except (ValueError, PtpError) as exc:
                if isinstance(exc, PtpError) and exc.rc == 0x2003:
                    raise
                raise ValueError(Text(
                    f'已保存 {saved} 个，下载「{photo.name}」失败：{exc}',
                    f'Files saved: {saved}. Could not download “{photo.name}”: {english(exc)}',
                )) from exc
            except OSError as exc:
                if self.cam.pending:
                    raise RuntimeError(Text(
                        f'传输中断，已保存 {saved} 个，未保存「{photo.name}」。',
                        f'Transfer interrupted. Files saved: {saved}. “{photo.name}” was not saved.',
                    )) from exc
                raise ValueError(Text(
                    f'已保存 {saved} 个，无法写入「{photo.name}」，请检查目标文件夹权限和可用空间。',
                    f'Files saved: {saved}. Could not write “{photo.name}”. Check folder permissions and free space.',
                )) from exc
            if result is None:
                break
            saved += 1
            renamed += result.name != photo.name
        state = '下载完成' if saved == len(photos) else '已取消下载'
        note = Text(f'，其中 {renamed} 个同名文件已另存', f'. Renamed to avoid overwriting: {renamed}') if renamed else ''
        return Text(
            f'{state}，已保存 {saved}/{len(photos)} 个文件{note}。',
            f'{english(state)}. Files saved: {saved}/{len(photos)}{english(note)}.',
        )

    def _save(self, photo, directory, cancel, label):
        failure = None
        last = 0
        temp = None

        def write(block):
            nonlocal failure, last
            # Finish receiving the current transaction even after cancellation
            # or a local write error, so the session stays usable.
            if failure or cancel.is_set() or self.stop.is_set():
                return
            try:
                output.write(block)
                position = output.tell()
            except OSError as exc:
                failure = exc
                return
            now = time.monotonic()
            if now - last >= .15:
                self.events.put(('progress', Text(
                    f'正在下载 {label} · {position * 100 // photo.size}%',
                    f'Downloading {label} · {position * 100 // photo.size}%',
                )))
                last = now

        try:
            with NamedTemporaryFile(dir=directory, prefix='.q3-', suffix='.part', delete=False) as output:
                temp = Path(output.name)
                self.cam.operation(0x1009, photo.handle, photo_size=photo.size, write=write)
                if failure:
                    raise failure
                if cancel.is_set() or self.stop.is_set():
                    return None
                if output.tell() != photo.size:
                    raise ValueError('原片长度不符。')
                output.seek(0)
                header = output.read(4)
                if photo.name.lower().endswith('.dng'):
                    valid = header in (b'II*\0', b'MM\0*')
                else:
                    valid = header.startswith(b'\xff\xd8\xff')
                if not valid:
                    raise ValueError('原片格式与文件名不符。')
            if cancel.is_set() or self.stop.is_set():
                return None
            return _publish(temp, directory / photo.name)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
