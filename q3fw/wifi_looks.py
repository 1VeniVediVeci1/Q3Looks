"""Direct Wi-Fi/PTP-IP photo Look client for the paired Q3 43. No USB or FOTOS session reuse."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import http.client
from pathlib import Path
import select
import struct
import sys
import threading
import time

from look_observer import properties
from looks_text import Text, english

NAME = 'Q3LookPC'
TABLE = (0xffff, 0xffffffff)
LOOK_REMOVED = 0xc014


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def log(*args):
    if sys.stdout is not None:
        print(*args, flush=True)


def pack(kind, body=b''):
    return struct.pack('<II', len(body)+8, kind) + body


def _exact(sock, size):
    result = bytearray()
    while len(result) < size:
        block = sock.recv(size - len(result))
        if not block:
            raise ConnectionError('Camera closed the connection')
        result.extend(block)
    return bytes(result)


def _header(sock):
    length, kind = struct.unpack('<II', _exact(sock, 8))
    require(length >= 8, '相机返回的 PTP/IP 数据长度异常。')
    return kind, length - 8


def _packet(sock):
    kind, length = _header(sock)
    require(length <= 2**20 - 8, '相机返回的 PTP/IP 数据长度异常。')
    return kind, _exact(sock, length)


def receive(sock):
    while True:
        kind, data = _packet(sock)
        if kind != 13:
            return kind, data
        sock.sendall(pack(14))


class PtpError(RuntimeError):
    def __init__(self, op, rc):
        self.op = op
        self.rc = rc
        reason = {0x2003: '会话已关闭', 0x2005: '不支持此操作', 0x2009: '记录已失效',
                  0x200c: '没有可用位置', 0x200e: '只读', 0x200f: '拒绝访问',
                  0x2019: '机身正忙', 0x201d: '不支持此参数'}.get(rc, '操作未完成')
        super().__init__(Text(f'相机返回：{reason}（0x{op:04X} → 0x{rc:04X}）。',
                              f'Camera response: {english(reason)} (0x{op:04X} → 0x{rc:04X}).'))


class PtpNotListening(RuntimeError):
    """The command socket was refused before any PTP/IP packet was sent."""


class Camera:
    def __init__(self, command, open_events, client_id):
        self.cmd, self.tx = command, 0
        self.pending = False
        request = client_id.bytes + (NAME+'\0').encode('utf-16le') + struct.pack('<I', 0x10000)
        command.sendall(pack(1, request))
        kind, body = receive(command)
        require(kind == 2 and len(body)>=4, f'PTP/IP client not accepted (packet {kind})')
        events = self.events = open_events()
        events.sendall(pack(3, body[:4]))
        require(receive(events)[0] == 4, 'No event connection acknowledgement')
        log('PTP/IP command and event channels accepted')

    @contextmanager
    def event_service(self):
        # Camera probes must be answered even during a large LUT transfer.
        # Wait for readability *before* reading a complete frame, so idle time
        # is not a timeout and fragments keep their original framing.
        done = threading.Event()
        self.event_error = None
        self.removal = None

        def listen():
            try:
                while not done.is_set():
                    if not select.select([self.events], [], [], .1)[0]:
                        continue
                    kind, body = _packet(self.events)
                    if kind == 13:
                        self.events.sendall(pack(14))
                    elif kind == 8:
                        code, = struct.unpack_from('<H', body)
                        if code == 0x400b:  # DeviceReset
                            raise ConnectionError('相机已重置会话。')
                        watch = self.removal
                        if code == LOOK_REMOVED and watch is not None:
                            # PTP/IP Event: uint16 code, uint32 transaction, uint32 parameters.
                            handle, = struct.unpack_from('<I', body, 6)
                            if handle == watch[0]:
                                watch[1].set()
                    elif kind != 14:
                        raise ConnectionError('相机事件包类型异常。')
            except (OSError, RuntimeError, struct.error) as exc:
                self.event_error = exc

        worker = threading.Thread(target=listen, name='Q3 PTP events')
        worker.start()
        try:
            yield
        finally:
            done.set()
            worker.join()

    @contextmanager
    def watch_removal(self, handle):
        # The event may arrive on the other socket before the command returns.
        if not self.removal_supported:
            yield None
            return
        signal = threading.Event()
        self.removal = (handle, signal)
        try:
            yield signal
        finally:
            self.removal = None

    def check_channels(self):
        """Only call on the command thread between PTP transactions."""
        if self.event_error is not None:
            raise RuntimeError('相机事件连接中断，会话已结束。') from self.event_error
        if select.select([self.cmd], [], [], 0)[0]:
            kind, _ = _packet(self.cmd)
            if kind == 13:
                self.cmd.sendall(pack(14))
            elif kind != 14:
                raise RuntimeError('相机命令连接已失去同步。')

    def operation(self, op, *args, data=None, photo_size=None, write=None):
        tx = self.tx
        self.tx += 1
        require(data is None or op == 0x9035, 'Only photo Look data is supported')
        req = struct.pack('<IHI', 1 if data is None else 2, op, tx)
        self.pending = True
        self.cmd.sendall(pack(6, req + b''.join(struct.pack('<I', x) for x in args)))
        if data is not None:
            self.cmd.sendall(pack(9, struct.pack('<IQ', tx, len(data))))
            for start in range(0, len(data), 32768):
                chunk = data[start:start+32768]
                kind = 12 if start + len(chunk) == len(data) else 10
                self.cmd.sendall(pack(kind, struct.pack('<I', tx)+chunk))
        result = bytearray()
        consume = result.extend if write is None else write
        size = None
        received = 0
        done = False
        while True:
            kind, length = _header(self.cmd)
            if kind == 13 and length == 0:
                self.cmd.sendall(pack(14))
                continue
            if kind == 7:
                require(6 <= length <= 26, 'Invalid PTP/IP response')
                rc, tid = struct.unpack_from('<HI', _exact(self.cmd, length))
                require(tid == tx or (op == 0x1003 and tid == 0), 'Response transaction mismatch')
                self.pending = False
                if rc != 0x2001:
                    raise PtpError(op, rc)
                if photo_size is not None and not (done and received == size == photo_size):
                    raise ValueError('相机返回的照片不完整，未保存。')
                require(size is None or (done and size == received), 'Incomplete camera data')
                log(f'0x{op:04X} -> 0x{rc:04X}', received if data is None else len(data), 'bytes')
                return bytes(result)
            require(kind in (9, 10, 12) and not done and length >= 4, f'Unexpected PTP/IP packet {kind}')
            require(struct.unpack('<I', _exact(self.cmd, 4))[0] == tx, 'Data transaction mismatch')
            if kind == 9:
                require(size is None and length == 12, 'Invalid data start')
                size, = struct.unpack('<Q', _exact(self.cmd, 8))
                if photo_size is None:
                    require(size <= 2**20, 'Camera metadata too large')
                else:
                    require(size == photo_size, '照片大小已变化，未保存。请重新连接并刷新。')
                continue
            # A camera may send a whole DNG in one EndData frame. Bound the
            # reads independently of the wire frame size and the metadata cap.
            remaining = length - 4
            require(size is not None and received + remaining <= size, 'Invalid camera data length')
            while remaining:
                block = _exact(self.cmd, min(remaining, 256 * 1024))
                consume(block)
                received += len(block)
                remaining -= len(block)
            done = kind == 12

    def read(self, op, *args):
        for attempt in range(3):
            try:
                return self.operation(op, *args)
            except PtpError as exc:
                if exc.rc != 0x2019 or attempt == 2:
                    raise
                time.sleep(.55)

    def _end(self, op):
        # Never send another command behind a transaction with no response.
        if self.pending:
            return
        original = sys.exception()
        try:
            self.operation(op)
        except (OSError, RuntimeError, struct.error) as exc:
            if original is None:
                raise
            # A second failure on a broken link must not hide an unverified write.
            original.add_note(Text(f'结束会话 0x{op:04X} 失败：{exc}',
                                   f'Closing the session failed at 0x{op:04X}: {english(exc)}'))

    @contextmanager
    def session(self):
        self.operation(0x1002, 1)
        try:
            self.operation(0x9005)
            try:
                yield self
            finally:
                self._end(0x9006)
        finally:
            self._end(0x1003)


def check_model(info):
    # Only check the public model/version strings, not the serial number.
    def field(s):
        return bytes([len(s)+1]) + (s+'\0').encode('utf-16le')
    require(field('LEICA Q3 43') + field('5.0.0') in info, 'Not the expected Q3 43 5.0.0')
    log('LEICA Q3 43 5.0.0')


def supports_removal_event(info):
    # PTP DeviceInfo: skip the vendor description, FunctionalMode and OperationsSupported.
    offset = 9 + info[8] * 2 + 2
    try:
        operations, = struct.unpack_from('<I', info, offset)
        offset += 4 + operations * 2
        count, = struct.unpack_from('<I', info, offset)
        events = struct.unpack_from(f'<{count}H', info, offset + 4)
    except struct.error as exc:
        raise RuntimeError('无法解析机身支持的事件列表。') from exc
    return LOOK_REMOVED in events


def parse_table(raw):
    try:
        records = properties(raw, full=True)
    except (IndexError, ValueError, struct.error) as exc:
        raise RuntimeError('机身滤镜列表不完整，无法确认当前内容。') from exc
    table = {}
    for h, fields in records.items():
        row = {key:value for key,typ,size,value in fields}
        require(len(row)==len(fields) and all(row.get(k) is not None for k in (0xd861,0xd862,0xd864))
                and all(typ == 6 for code, typ, _, _ in fields if code in (0xd861,0xd862,0xd864,0xd866))
                and all(typ == 0xffff for code, typ, _, _ in fields if code == 0xdc44)
                and all(typ == 0x4002 for code, typ, _, _ in fields if code in (0xd860,0xdc86)),
                '机身滤镜属性异常，无法确认记录。')
        table[h] = row
    require(len({r[0xd861] for r in table.values()}) == len(table), '机身列表中的滤镜 ID 重复。')
    return table


def prepare_olive(raw, table, capacity):
    # This is the existing, locally checked photo asset, never a replay of a full PTP request.
    records = properties(raw)
    require(len(records)==1 and len(raw)==135167, 'Expected a single Olive photo asset')
    fields = next(iter(records.values()))
    expected = [(0xd861,6,4,1004),(0xdc44,0xffff,12,'Olive'),(0xdc86,0x4002,2224,'180x90/1bpp'),
                (0xd860,0x4002,132858,None),(0xd864,6,4,2),(0xd866,6,4,0)]
    require(fields == expected, 'Unexpected Olive schema')
    require(1 <= capacity <= 9 and sum(r[0xd864]!=1 for r in table.values()) < capacity, 'No free download slot')
    require({r[0xd861] for r in table.values() if r[0xd864]==1} == {11,12,13,15,16}, 'Unexpected core Looks')
    require(any(r.get(0xdc44)=='Contemporary' and r[0xd861]==1 for r in table.values()), 'Contemporary not found')
    require(all(r[0xd861]!=1004 and r.get(0xdc44)!='Olive' for r in table.values()), 'Olive already present')
    require(all(0x20000000<h<0x2000ffff for h in table), 'Unexpected record handle')
    handle = max(table) + 1
    out = bytearray(struct.pack('<I',len(fields)))
    offset = 4
    for code,typ,n,_ in fields:
        prefix = 1 if typ==0xffff else 4 if typ==0x4002 else 0
        end = offset+8+prefix+n
        out.extend(struct.pack('<I',handle))
        out.extend(raw[offset+4:end])
        offset = end
    require(properties(out)=={handle:fields}, 'Rebuilt Look mismatch')
    return handle, bytes(out)


def inspect_camera(cam, olive):
    info = cam.read(0x1001)
    check_model(info)
    cam.removal_supported = supports_removal_event(info)
    capacity, table = read_looks(cam)
    log('Look records:',len(table),'download capacity:',capacity,'IDs:',[row[0xd861] for row in table.values()])
    for h, row in table.items():
        if row.get(0xdc44):
            log(hex(h), row[0xdc44], 'ID', row[0xd861], 'menu index', row[0xd862])
    if olive is None:
        return capacity, table
    handle, payload = prepare_olive(olive,table,capacity)
    log('Adding Olive, ID 1004, handle',hex(handle),'once. No automatic retry.')
    cam.operation(0x9035,data=payload)
    after = parse_table(cam.read(0x9033,*TABLE))
    require(after.keys()-table.keys()=={handle} and all(after.get(h)==v for h,v in table.items()),'Look table changed unexpectedly')
    row = after[handle]
    require(row[0xd861]==1004 and row.get(0xdc44)=='Olive' and row[0xd864]==2 and row.get(0xd866)==0,
            'Olive not confirmed by readback')
    log('Verified Olive on camera. Menu index:',row[0xd862])
    return capacity, after


def read_looks(cam):
    capacity, = struct.unpack('<I', cam.read(0x1015, 0xd6b1))
    return capacity, parse_table(cam.read(0x9033, *TABLE))


def request_access(dial, uid, step):
    # Request permission as this PC. Do not present an app identity or use any saved session token.
    path = f'/cam.cgi?mode=accctrl&type=req_acc&value={uid}&value2={NAME}'
    request = (f'GET {path} HTTP/1.1\r\nHost: 192.168.54.1\r\nUser-Agent: {NAME}/1.0\r\n'
               'Connection: close\r\n\r\n').encode('ascii')
    deadline = time.monotonic() + 35
    backoff = iter((.1, .15, .225, .3, .3))
    while time.monotonic() < deadline:
        step(Text(f'正在请求相机许可，如有提示请确认 {NAME}。',
                  f'Requesting access from the camera. If prompted, approve {NAME}.'))
        try:
            with dial(80) as sock:
                sock.sendall(request)
                with http.client.HTTPResponse(sock) as response:
                    response.begin()
                    if response.status in (408, 504):
                        raise TimeoutError
                    require(response.status == 200, Text(f'相机许可请求失败（HTTP {response.status}）。',
                                                         f'Camera access request failed (HTTP {response.status}).'))
                    fields = response.read(64).strip().split(b',')
        except (ConnectionError, TimeoutError) as error:
            delay = next(backoff, None)
            if delay is None:
                raise RuntimeError('未能连接相机的首次许可服务。') from error
            time.sleep(delay)
            continue
        status = fields[0]
        if status == b'ok':
            mode = fields[2] if len(fields)>2 else None
            log('Camera accepted access request; mode:', mode.decode() if mode in (b'remote',b'upload',b'upload_bt',b'transfer',b'ptpip') else 'unspecified')
            return
        require(status in (b'ok_under_research', b'ok_under_research_no_msg'), '相机未批准本机连接。')
        time.sleep(.5)
    raise RuntimeError('等待机身许可超时。')


async def windows_transfer(uid, progress, stop, olive=None, *, network, status, after_approval=None, manage=None):
    import windows_wlan as link

    def step(text):
        if stop.is_set():
            raise RuntimeError('已取消连接。')
        status.check_failure()
        progress(text)

    def join():
        step('正在寻找相机热点…')
        wifi = resources.enter_context(link.WLAN())
        # A fresh, matching BSS is evidence the hotspot is up even if Windows
        # did not deliver the camera's BLE Enabled notification to this app.
        deadline = time.monotonic() + 40
        while True:
            target = wifi.scan(network.ssid, network.bssid)
            status.check_failure()
            if target:
                break
            if stop.wait(.25):
                raise RuntimeError('已取消连接。')
            if time.monotonic() >= deadline:
                raise RuntimeError('未检测到与蓝牙相机匹配的热点，未切换 Wi-Fi。请确认机身 Wi-Fi 状态。')
        step('正在自动连接相机 Wi-Fi…')
        resources.enter_context(wifi.temporary(target, network.key))
        resources.callback(progress, '正在结束连接并恢复网络…')
        # temporary() verifies the live SSID, BSSID and security. DHCP and
        # sockets stay bound to that interface; do not gate them on BLE 03.
        step('正在确认相机网络连接…')
        return wifi, target

    def exchange(phase):
        return camera_transfer(wifi, target, link, uid, olive, step, index=wifi.index, phase=phase,
                               on_remote_ready=status.remote_ready, manage=manage)

    # Native WLAN stays on one thread, including restoration. Keep its scope
    # open while the BLE loop finishes enrollment and decides whether to reuse it.
    loop = asyncio.get_running_loop()
    resources = ExitStack()
    with ThreadPoolExecutor(max_workers=1) as worker:
        def run(fn, *args):
            return loop.run_in_executor(worker, fn, *args)

        try:
            try:
                wifi, target = await run(join)
            finally:
                # Neither the BLE handoff nor the long-lived PTP session needs the key now.
                network.key.clear()
            if after_approval is not None:
                await run(exchange, 'approve')
                if not await after_approval() or not await run(wifi.connected, target):
                    return None
                step('已获机身许可，正在复用当前相机热点…')
            try:
                capacity, table = await run(exchange, 'remote')
            except PtpNotListening:
                if after_approval is None:
                    raise
                # HTTP permission alone does not guarantee a listening IPPT
                # port. Only this pre-session refusal can restart Remote Operation.
                step('热点尚未开放照片传输，正在切换至远程操作…')
                return None
        finally:
            original_error = sys.exception()
            try:
                await run(resources.close)
            except (RuntimeError, OSError) as exc:
                prior = (Text(f'{original_error}\n', f'{english(original_error)}\n')
                         if isinstance(original_error, RuntimeError) else '')
                raise RuntimeError(Text(
                    f'{prior}未能确认恢复原 Wi-Fi，请检查 Windows 网络连接。',
                    f'{english(prior)}Could not verify that the previous Wi-Fi connection was restored. '
                    'Check your Windows network connection.')) from exc
    rows = sorted(table.values(), key=lambda r:r[0xd862])
    return capacity, [row.get(0xdc44) or f"Look {row[0xd861]}" for row in rows if row[0xd864]!=1]


def camera_transfer(wifi, target, link, client_id, olive, step, *, index=None, phase='standalone',
                    on_remote_ready=None, manage=None):
    deadline = time.monotonic() + 14
    while True:
        step('正在等待相机分配网络地址…')
        if index is not None:
            adapter = link.wlan(index)
        else:
            try:
                adapter = link.wlan()
            except SystemExit:
                adapter = None
        if adapter is not None:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('未能获取相机网络地址。')
        time.sleep(.1 if index is not None else .5)

    def dial(port):
        require(wifi.connected(target),'相机 Wi-Fi 已断开。')
        log('Connecting to camera port',port)
        sock=link.camera_socket(adapter,port)
        sock.settimeout(8)
        return sock

    if phase != 'remote':
        request_access(dial, client_id, step)
        if phase == 'approve':
            return
    with ExitStack() as stack:
        for delay in (0 if phase == 'remote' else .5, 1, 2, 3):
            time.sleep(delay)
            step('正在建立相机会话…')
            try:
                cmd=stack.enter_context(dial(15740))
                break
            except ConnectionRefusedError:
                if delay == 3:
                    raise PtpNotListening('相机未启动照片传输服务。') from None
        with Camera(cmd,lambda:stack.enter_context(dial(15740)),client_id).session() as cam:
            if on_remote_ready is not None:
                # The local equivalent of SDK-ready: both channels and 1002/9005 accepted.
                on_remote_ready()
            step('正在读取机身 Looks…')
            result = inspect_camera(cam, olive)
            if manage is not None:
                # Keep the same camera, transaction counter, two sockets and
                # WLAN context alive. Management never redials after a failure.
                with cam.event_service():
                    manage(cam, *result, lambda: wifi.connected(target))
            return result


def windows_connect(progress, stop, olive=None, *, allow_pair=True, readd_target=None, resume_target=None,
                    repair_target=None, on_read=None, fresh_pair=False, manage=None):
    from windows_wlan import WLAN
    from windows_ble import check_saved_pairing, startup
    from q3_registration import PairingIssue
    require(manage is None or olive is None, '管理会话不能同时执行单次写入。')
    progress('正在检查 Windows 配对记录和网络配置…')
    try:
        with WLAN() as wifi:
            wifi.check_handoff()
    except RuntimeError as network_error:
        if fresh_pair:
            raise RuntimeError(Text(f'{network_error}\n未更改本机蓝牙配对。',
                                    f'{english(network_error)}\nBluetooth pairing on this PC was not changed.')) from network_error
        # Show both prerequisites before asking the user to change networks.
        try:
            asyncio.run(check_saved_pairing(stop))
        except PairingIssue as issue:
            if issue.resume_target is not None:
                raise RuntimeError(Text(
                    f'{network_error}\nWindows 配对仍在，网络就绪后可继续机身授权。',
                    f'{english(network_error)}\nThe Windows pairing is still in place. '
                    'You can continue camera authorization when the network is ready.')) from issue
            raise PairingIssue(Text(f'{network_error}\n{issue}', f'{english(network_error)}\n{english(issue)}')) from issue
        raise

    active = None

    async def transfer(uid, network, status, after_approval=None):
        nonlocal active
        if manage is None:
            result = await windows_transfer(uid, progress, stop, olive, network=network,
                                            status=status, after_approval=after_approval)
            if result is not None and on_read is not None and not stop.is_set():
                on_read(result)
            return result

        # Return control to the BLE owner once PTP is operational. Its normal
        # release window must not govern the lifetime of the Wi-Fi session.
        loop = asyncio.get_running_loop()
        ready = loop.create_future()

        def online(cam, capacity, table, connected):
            loop.call_soon_threadsafe(ready.set_result, True)
            manage(cam, capacity, table, connected)

        active = asyncio.create_task(windows_transfer(uid, progress, stop, network=network,
                                     status=status, after_approval=after_approval, manage=online))
        await asyncio.wait((ready, active), return_when=asyncio.FIRST_COMPLETED)
        if active.done():
            # May return None for the existing, pre-PTP enrollment handoff.
            return active.result()
        active.add_done_callback(status.transfer_ended)
        return active

    async def run_session():
        try:
            result = await startup(progress, stop, transfer, name=NAME, allow_pair=allow_pair,
                                   readd_target=readd_target, resume_target=resume_target,
                                   repair_target=repair_target, fresh_pair=fresh_pair)
        except BaseException:
            if active is not None and not active.done():
                # Do not cancel a running native WLAN worker during cleanup.
                stop.set()
                await active
            raise
        if active is not None and result is active:
            return await active
        return result

    return asyncio.run(run_session())


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--join',action='store_true',help='Temporarily switch Windows to the Q3 Wi-Fi')
    cli.add_argument('--windows', action='store_true', required=True, help='Use Windows Bluetooth and Wi-Fi')
    cli.add_argument('--pair', action='store_true', help='Allow first Windows pairing in camera pairing mode')
    cli.add_argument('--add-olive',type=Path,help='Add this Olive photo payload once; default is read only')
    args=cli.parse_args()
    require(args.join,'Pass --join only after approving a temporary WLAN switch')
    olive=args.add_olive.read_bytes() if args.add_olive else None
    log(windows_connect(log, threading.Event(), olive, allow_pair=args.pair))


if __name__=='__main__':
    try:
        main()
    except (RuntimeError,OSError,ValueError,struct.error,http.client.HTTPException) as exc:
        sys.exit(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__)
