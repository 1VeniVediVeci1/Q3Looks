"""Join the paired camera with a temporary Native Wi-Fi profile; never fetch saved keys."""
import ctypes as c
import socket
import struct
import threading
import time
from contextlib import contextmanager
from ctypes import byref, sizeof
from ctypes.wintypes import DWORD, HANDLE
from dataclasses import dataclass
from xml.sax.saxutils import escape


@dataclass(frozen=True, repr=False)
class Target:
    ssid: bytes
    bssid: str
    frequency: int  # MHz


CAMERA = '192.168.54.1'
_api = c.WinDLL('wlanapi.dll')
_api.WlanFreeMemory.restype = None
_Name = c.c_wchar * 256
_Guid = DWORD * 4
_Mac = c.c_ubyte * 6
_ACM, _SCAN_COMPLETE, _SCAN_FAIL = 8, 7, 8
_INFRA, _RSNA_PSK, _CCMP = 1, 7, 4
_PROFILE, _TEMPORARY_PROFILE, _AUTO = 0, 1, 4


class _Interface(c.Structure):
    _fields_ = [('guid', _Guid), ('description', _Name), ('state', DWORD)]


class _Profile(c.Structure):
    _fields_ = [('name', _Name), ('flags', DWORD)]


class _SSID(c.Structure):
    _fields_ = [('length', DWORD), ('data', c.c_ubyte * 32)]

    def __bytes__(self):
        return bytes(self.data[:self.length])


class _Available(c.Structure):
    _fields_ = [('profile', _Name), ('ssid', _SSID), ('kind', DWORD),
                ('count', DWORD), ('connectable', DWORD), ('reason', DWORD),
                ('phy_count', DWORD), ('phys', DWORD * 8), ('more', DWORD),
                ('quality', DWORD), ('secure', DWORD), ('auth', DWORD),
                ('cipher', DWORD), ('flags', DWORD), ('reserved', DWORD)]


class _BSS(c.Structure):
    _fields_ = [('ssid', _SSID), ('phy_id', DWORD), ('mac', _Mac), ('kind', DWORD),
                ('phy', DWORD), ('rssi', c.c_long), ('quality', DWORD),
                ('in_domain', c.c_ubyte), ('period', c.c_ushort),
                ('timestamp', c.c_uint64), ('host_time', c.c_uint64),
                ('capabilities', c.c_ushort), ('khz', DWORD), ('rate_count', DWORD),
                ('rates', c.c_ushort * 126), ('ie_offset', DWORD), ('ie_size', DWORD)]


class _Connection(c.Structure):
    _fields_ = [('state', DWORD), ('mode', DWORD), ('profile', _Name),
                ('ssid', _SSID), ('kind', DWORD), ('mac', _Mac), ('phy', DWORD),
                ('phy_index', DWORD), ('quality', DWORD), ('rx', DWORD), ('tx', DWORD),
                ('secure', DWORD), ('one_x', DWORD), ('auth', DWORD), ('cipher', DWORD)]

    def matches(self, target):
        return (target is not None and bytes(self.ssid) == target.ssid
                and bytes(self.mac).hex(':') == target.bssid and self.kind == _INFRA
                and bool(self.secure) and self.auth == _RSNA_PSK and self.cipher == _CCMP)


class _Desired(c.Structure):
    _fields_ = [('type', c.c_ubyte), ('revision', c.c_ubyte), ('size', c.c_ushort),
                ('count', DWORD), ('total', DWORD), ('mac', _Mac)]


class _Params(c.Structure):
    _fields_ = [('mode', DWORD), ('profile', c.c_wchar_p), ('ssid', c.POINTER(_SSID)),
                ('desired', c.POINTER(_Desired)), ('kind', DWORD), ('flags', DWORD)]


class _Notice(c.Structure):
    # Only the fixed prefix of WLAN_NOTIFICATION_DATA is needed.
    _fields_ = [('source', DWORD), ('code', DWORD), ('guid', _Guid)]


_Callback = c.WINFUNCTYPE(None, c.POINTER(_Notice), c.c_void_p)


def _check(code, operation):
    if code:
        hint = ' Check Windows location and Wi-Fi access permissions.' if code == 5 else ''
        raise RuntimeError(f'{operation} failed (Windows error {code}).{hint}')


def _rows(row, fn, *args):
    data = c.c_void_p()
    _check(fn(*args, byref(data)), fn.__name__)
    try:
        # BSS lists start with size/count; other lists start with count/index.
        header = (DWORD * 2).from_address(data.value)
        count = header[1 if row is _BSS else 0]
        return (row * count).from_buffer_copy(c.string_at(data, 8 + count * sizeof(row)), 8)
    finally:
        _api.WlanFreeMemory(data)


def _camera_profile(ssid, key):
    # Use the exact SSID octets; the label is local, not a Windows profile lookup.
    key_type = 'networkKey' if len(key) == 64 else 'passPhrase'
    return c.create_unicode_buffer(
        '<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
        '<name>Q3 Looks</name>'
        f'<SSIDConfig><SSID><hex>{ssid.hex().upper()}</hex></SSID></SSIDConfig>'
        '<connectionType>ESS</connectionType><connectionMode>manual</connectionMode>'
        '<MSM><security><authEncryption><authentication>WPA2PSK</authentication>'
        '<encryption>AES</encryption><useOneX>false</useOneX></authEncryption>'
        f'<sharedKey><keyType>{key_type}</keyType><protected>false</protected>'
        f'<keyMaterial>{escape(key.decode("ascii"))}</keyMaterial></sharedKey>'
        '</security></MSM></WLANProfile>')


class WLAN:
    """Use one instance per session, with sequential calls on the same thread."""

    def __enter__(self):
        self._handle = HANDLE()
        self._target = None
        _check(_api.WlanOpenHandle(2, None, byref(DWORD()), byref(self._handle)), 'WlanOpenHandle')
        try:
            interfaces = [i for i in _rows(_Interface, _api.WlanEnumInterfaces, self._handle, None)
                          if i.state != 0]  # wlan_interface_state_not_ready
            if not interfaces:
                raise RuntimeError('Windows 未检测到可用的无线网卡，请开启 Wi-Fi。')
            if len(interfaces) > 1:
                interfaces = [i for i in interfaces if i.state == 1]
                if len(interfaces) != 1:
                    raise RuntimeError('无法确定用于连接相机的无线网卡，请只启用一张 Wi-Fi 网卡。')
            self._guid = interfaces[0].guid
            luid, index = c.c_uint64(), DWORD()
            _check(_ip.ConvertInterfaceGuidToLuid(byref(self._guid), byref(luid)), 'ConvertInterfaceGuidToLuid')
            _check(_ip.ConvertInterfaceLuidToIndex(byref(luid), byref(index)), 'ConvertInterfaceLuidToIndex')
            self.index = index.value
            self._done = threading.Event()
            self._callback = _Callback(self._notice)  # Keep alive until WlanCloseHandle returns.
            _check(_api.WlanRegisterNotification(self._handle, _ACM, False, self._callback,
                                                 None, None, None), 'WlanRegisterNotification')
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *exc):
        _check(_api.WlanCloseHandle(self._handle, None), 'WlanCloseHandle')
        self._callback = None

    def _notice(self, ptr, context):
        n = ptr.contents
        if (n.source == _ACM and n.code in (_SCAN_COMPLETE, _SCAN_FAIL)
                and bytes(n.guid) == bytes(self._guid)):
            self._scan_ok = n.code == _SCAN_COMPLETE
            self._done.set()

    def _profiles(self):
        rows = _rows(_Profile, _api.WlanGetProfileList, self._handle, self._guid, None)
        return [r.name for r in rows]

    def check_handoff(self):
        self._check_original(self._settled_connection())

    def _check_original(self, current):
        # Only the network we would leave needs a saved profile.
        if current and (current.mode not in (_PROFILE, _AUTO) or current.kind != _INFRA
                        or not current.ssid.length or not any(current.mac)
                        or not current.profile or current.profile not in self._profiles()):
            raise RuntimeError('当前 Wi-Fi 无法自动恢复，请先保存该网络或断开 Wi-Fi。')

    def scan(self, ssid: bytes, bssid: str) -> Target | None:
        self._target = None

        self._done.clear()
        # ullHostTimestamp is a Windows FILETIME. Do not return old cached beacons.
        start = time.time_ns() // 100 + 116444736000000000
        _check(_api.WlanScan(self._handle, self._guid, None, None, None), 'WlanScan')
        if not self._done.wait(5):
            raise RuntimeError('Wi-Fi scan timed out.')
        if not self._scan_ok:
            raise RuntimeError('Wi-Fi scan failed. Check the adapter and radio.')
        networks = _rows(_Available, _api.WlanGetAvailableNetworkList,
                         self._handle, self._guid, 0, None)
        matches = [n for n in networks if bytes(n.ssid) == ssid]
        if not matches:
            return None
        # A saved profile can be absent, renamed or stale; it is not identity evidence.
        if any(not row.connectable or row.kind != _INFRA or not row.secure
               or row.auth != _RSNA_PSK or row.cipher != _CCMP for row in matches):
            raise RuntimeError('相机热点不可用或安全类型与预期不符，未切换 Wi-Fi。')
        entries = _rows(_BSS, _api.WlanGetNetworkBssList, self._handle, self._guid,
                        byref(matches[0].ssid), _INFRA, True, None)
        seen = [b for b in entries if bytes(b.ssid) == ssid and bytes(b.mac).hex(':') == bssid
                and b.host_time >= start]
        if not seen:
            return None
        b = seen[0]
        if len(seen) != 1 or not b.khz:
            raise RuntimeError('无法确定唯一的相机热点，未切换 Wi-Fi。')
        self._target = Target(ssid, bssid, b.khz // 1000)
        self._scanned = time.monotonic()
        return self._target

    def _current(self):
        data = c.c_void_p()
        size = DWORD()
        code = _api.WlanQueryInterface(self._handle, self._guid, 7, None,
                                       byref(size), byref(data), None)
        # Realtek can return ERROR_NOT_FOUND while dropping the camera link.
        # No current association is not an error that should abort restoration.
        if code in (5023, 1168):
            return None
        _check(code, 'WlanQueryInterface')
        try:
            current = _Connection.from_buffer_copy(c.string_at(data, size.value))
            return current if current.state == 1 else None
        finally:
            _api.WlanFreeMemory(data)

    def connected(self, target: Target) -> bool:
        current = self._current()
        return current is not None and current.matches(target)

    def _settled_connection(self):
        # During a manual switch, current_connection may briefly be unavailable.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = self._current()
            if current:
                return current
            interfaces = _rows(_Interface, _api.WlanEnumInterfaces, self._handle, None)
            if any(bytes(i.guid) == bytes(self._guid) and i.state == 4 for i in interfaces):
                return None  # wlan_interface_state_disconnected
            time.sleep(0.2)
        raise RuntimeError('Wi-Fi state is unsettled. Check the connection manually.')

    def _connect(self, profile, ssid, mac=None, *, mode=_PROFILE):
        name = _SSID(len(ssid))
        name.data[:len(ssid)] = ssid
        desired = None
        if mac is not None:
            desired = c.pointer(_Desired(0x80, 1, sizeof(_Desired), 1, 1, _Mac.from_buffer_copy(mac)))
        params = _Params(mode, profile, c.pointer(name), desired, _INFRA, 0)
        _check(_api.WlanConnect(self._handle, self._guid, byref(params), None), 'WlanConnect')

    def _connect_camera(self, target, key):
        profile = _camera_profile(target.ssid, key)
        try:
            mac = bytes.fromhex(target.bssid.replace(':', ''))
            self._connect(c.cast(profile, c.c_wchar_p), target.ssid, mac, mode=_TEMPORARY_PROFILE)
        finally:
            c.memset(profile, 0, sizeof(profile))

    def _wait(self, predicate, message):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            current = self._current()
            if predicate(current):
                return
            time.sleep(0.1)
        raise RuntimeError(message)

    @contextmanager
    def temporary(self, target: Target, key: bytearray):
        original = self._settled_connection()
        if not target or target is not self._target or time.monotonic() - self._scanned > 30:
            raise RuntimeError('请重新扫描相机热点后再切换 Wi-Fi。')
        if original and original.matches(target):
            yield
            return
        self._check_original(original)

        def restored(current):
            # The original WLAN may roam to another AP on the same saved profile.
            return (original is not None and current is not None and current.profile == original.profile
                    and bytes(current.ssid) == bytes(original.ssid))

        pending = False
        try:
            self._connect_camera(target, key)
            pending = True
            self._wait(lambda cur: cur is not None and cur.matches(target),
                       '未能自动连接到配对相机的热点，请确认相机仍处于连接状态。')
            pending = False
            yield
        finally:
            current = self._settled_connection()
            back = current is not None and restored(current)
            if current and not back and not current.matches(target):
                raise RuntimeError('Wi-Fi changed to another network; left it untouched.')
            # A pending asynchronous request can outlive a failed entry; supersede it.
            if original is None:
                if current or pending:
                    _check(_api.WlanDisconnect(self._handle, self._guid, None), 'WlanDisconnect')
                    self._wait(lambda cur: cur is None or not cur.matches(target),
                               'Could not disconnect from the camera Wi-Fi.')
            elif pending or not back:
                self._connect(original.profile, bytes(original.ssid))
                self._wait(restored, 'Could not verify Wi-Fi restoration. Please reconnect manually.')


# netioapi.h: SOCKADDR_INET occupies 28 bytes even for an IPv4-only query.
class _UnicastRow(c.Structure):
    _fields_ = [('family', c.c_ushort), ('port', c.c_ushort), ('ipv4', c.c_ubyte * 4),
                ('rest', c.c_ubyte * 20), ('luid', c.c_uint64), ('index', DWORD),
                ('prefix_origin', DWORD), ('suffix_origin', DWORD), ('valid_lifetime', DWORD),
                ('preferred_lifetime', DWORD), ('prefix', c.c_ubyte), ('skip_source', c.c_ubyte),
                ('dad_state', DWORD), ('scope', DWORD), ('created', c.c_int64)]


class _UnicastTable(c.Structure):
    _fields_ = [('count', DWORD), ('rows', _UnicastRow * 1)]


_ip = c.WinDLL('iphlpapi.dll')
_ip.GetUnicastIpAddressTable.argtypes = (c.c_ushort, c.POINTER(c.POINTER(_UnicastTable)))
_ip.GetUnicastIpAddressTable.restype = DWORD
_ip.FreeMibTable.argtypes = (c.c_void_p,)
_ip.FreeMibTable.restype = None
_CAMERA_PREFIX = socket.inet_aton(CAMERA)[:3]
_IP_DAD_STATE_PREFERRED = 4


def wlan(index):
    """Return only a unique, preferred camera-subnet address on the selected WLAN."""
    table = c.POINTER(_UnicastTable)()
    _check(_ip.GetUnicastIpAddressTable(socket.AF_INET, byref(table)), 'GetUnicastIpAddressTable')
    try:
        rows = c.cast(table.contents.rows, c.POINTER(_UnicastRow))
        addresses = [socket.inet_ntoa(row.ipv4) for row in rows[:table.contents.count]
                     if row.index == index and row.family == socket.AF_INET and row.prefix == 24
                     and row.dad_state == _IP_DAD_STATE_PREFERRED and bytes(row.ipv4)[:3] == _CAMERA_PREFIX]
        return (index, addresses[0]) if len(addresses) == 1 else None
    finally:
        _ip.FreeMibTable(table)


def camera_socket(adapter, port):
    idx, local = adapter
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(4)
        sock.setsockopt(socket.IPPROTO_IP, getattr(socket, 'IP_UNICAST_IF', 31), struct.pack('!I', idx))
        sock.bind((local, 0))
        sock.connect((CAMERA, port))
        sock.settimeout(None)
        return sock
    except OSError:
        sock.close()
        raise
