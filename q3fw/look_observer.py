"""Passive PTP/IP Look metadata observer. No HTTP, capture files, injection or replay."""
from collections import Counter
import struct


LOOK = {0x9033, 0x9035, 0x9038, 0x9039, 0x903e, 0x903f, 0x9040, 0x9042, 0x9043, 0x9045, 0x9046}


def properties(data, *, full=False):
    """Decode Look fields. Only the camera client requests actual names and binary assets."""
    count, = struct.unpack_from('<I', data)
    pos = 4
    records = {}
    for _ in range(count):
        handle, code, dtype = struct.unpack_from('<IHH', data, pos)
        pos += 8
        value = None
        if dtype == 0xffff:
            size = data[pos] * 2
            pos += 1
            if code == 0xdc44 and size:
                text = bytes(data[pos:pos+size]).decode('utf-16-le')
                if not text.endswith('\0') or '\0' in text[:-1]:
                    raise ValueError('滤镜名称格式无效。')
                name = text[:-1]
                if full or name in ('Contemporary', 'Olive', 'Leica Contemporary'):
                    value = name
        elif dtype == 0x4002:
            size, = struct.unpack_from('<I', data, pos)
            pos += 4
            if full and code in (0xd860, 0xdc86):
                value = bytes(data[pos:pos+size])
            elif code == 0xdc86 and size >= 30 and data[pos:pos+2] == b'BM':
                width, height, planes, bits = struct.unpack_from('<iiHH', data, pos+18)
                value = f'{width}x{height}/{bits}bpp'
        elif 1 <= dtype <= 10:
            size = 1 << ((dtype-1)//2)
            if full or code in (0xd861, 0xd862, 0xd864, 0xd866):
                value = int.from_bytes(data[pos:pos+size], 'little', signed=bool(dtype % 2))
        else:
            raise ValueError(f'unknown Look type 0x{dtype:04x} at {pos-2}')
        pos += size
        if pos > len(data):
            raise ValueError('滤镜属性数据不完整。')
        records.setdefault(handle, []).append((code, dtype, size, value))
    if pos != len(data):
        raise ValueError(f'decoded {pos} of {len(data)} bytes')
    return records


def summary(data, write):
    records = properties(data)
    if write:
        return {hex(h): [(f'{c:04x}/{t:04x}', n, v) for c,t,n,v in fields]
                for h,fields in records.items()}
    return {hex(h): {f'{c:04x}': v for c,t,n,v in fields if v is not None}
            for h,fields in records.items()}


class LookObserver:
    """One instance per TCP connection. Feed both directions without changing bytes."""
    def __init__(self, emit=print):
        self.emit = emit
        self.buffers = {True: bytearray(), False: bytearray()}
        self.live = {}
        self.counts = Counter()
        self.stopped = False

    def feed(self, outgoing, data):
        if self.stopped:
            return
        buf = self.buffers[outgoing]
        buf.extend(data)
        while len(buf) >= 8:
            size, kind = struct.unpack_from('<II', buf)
            if not 8 <= size <= 8*1024*1024 or not 1 <= kind <= 14:
                self.emit('PTP/IP frame not recognized; observation stopped')
                self.stopped = True
                self.buffers.clear()
                self.live.clear()
                return
            if len(buf) < size:
                return
            try:
                self.packet(outgoing, kind, memoryview(buf)[8:size])
            except (struct.error, ValueError, IndexError) as e:
                self.emit('Look metadata unavailable', type(e).__name__)
            del buf[:size]

    def packet(self, outgoing, kind, body):
        if outgoing and kind == 6:
            phase, op, tx = struct.unpack_from('<IHI', body)
            if op not in LOOK:
                return
            self.counts[op] += 1
            params = list(struct.unpack('<' + 'I'*((len(body)-10)//4), body[10:])) if op in (0x9033, 0x9035) else []
            self.live[tx] = (op, bytearray())
            self.emit('request', hex(op), 'tx', tx, 'phase', phase, 'args', list(map(hex, params)))
        elif not outgoing and kind == 7:
            rc, tx = struct.unpack_from('<HI', body)
            if tx in self.live:
                op, payload = self.live.pop(tx)
                self.emit('response', hex(op), 'tx', tx, hex(rc), 'bytes', len(payload))
        elif kind in (9, 10, 12):
            tx, = struct.unpack_from('<I', body)
            if tx not in self.live:
                return
            op, payload = self.live[tx]
            if op not in (0x9033, 0x9035) or (op == 0x9035) != outgoing:
                return
            if kind == 9:
                self.emit('declared', hex(op), struct.unpack_from('<Q', body, 4)[0])
                return
            if len(payload) + len(body)-4 <= 1024*1024:
                payload.extend(body[4:])
            if kind == 12 and payload:
                self.emit('fields', hex(op), summary(payload, outgoing))
