"""WinRT GATT session for Q3 devices. Windows may populate its own value cache."""
import asyncio
import logging
from contextlib import ExitStack, contextmanager
from uuid import UUID

from winrt.windows.devices.bluetooth import BluetoothCacheMode as Cache, BluetoothConnectionStatus
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattCommunicationStatus, GattProtectionLevel, GattSession, GattSessionStatus, GattWriteOption,
)
from winrt.windows.storage.streams import DataWriter

from looks_text import Text, english

log = logging.getLogger(__name__)

E_ILLEGAL_METHOD_CALL = -2147483634  # PyWinRT reports 0x8000000E as a signed HRESULT.

# Windows manages GAP, GATT and the Service Changed subscription itself.
SYSTEM_SERVICES = {
    '00001800-0000-1000-8000-00805f9b34fb',
    '00001801-0000-1000-8000-00805f9b34fb',
}


class GattError(RuntimeError):
    def __init__(self, result, step):
        self.status = result.status
        self.code = result.protocol_error if result.status == GattCommunicationStatus.PROTOCOL_ERROR else None
        detail = f'ATT 0x{self.code:02X}' if self.code is not None else result.status.name
        super().__init__(Text(f'{step}失败（{detail}）。', f'{english(step)} failed ({detail}).'))


class GattInterrupted(RuntimeError):
    """WinRT canceled the operation, without an ATT result."""


class GattUnavailable(RuntimeError):
    """The link could not be used. WinRT does not identify a missing bond here."""


def _winrt_cancelled(error):
    # ERROR_CANCELLED can arrive as either a Win32 code or an HRESULT.
    return getattr(error, 'winerror', None) in (1223, -2147023673)


def checked(result, step):
    if result.status != GattCommunicationStatus.SUCCESS:
        raise GattError(result, step)
    return result


class CameraGatt:
    def __init__(self, device, service_for):
        self.device = device
        self.service_for = service_for
        self.resources = ExitStack()
        self.services = {}
        self.chars = {}
        self.listeners = {}
        self.changed = False
        self._active = asyncio.Event()
        self._lost = False

    async def __aenter__(self):
        self.session = await GattSession.from_device_id_async(self.device.bluetooth_device_id)
        if self.session is None:
            raise RuntimeError('无法创建相机蓝牙会话。')
        self.resources.callback(self.session.close)
        try:
            loop = asyncio.get_running_loop()

            def status_changed(sender, args):
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._status, args.status)

            token = self.session.add_session_status_changed(status_changed)
            self.resources.callback(self.session.remove_session_status_changed, token)
            token = self.device.add_gatt_services_changed(self._changed)
            self.resources.callback(self.device.remove_gatt_services_changed, token)
            self._status(self.session.session_status)
            self.session.maintain_connection = True
            return self
        except BaseException:
            self.resources.close()
            raise

    async def __aexit__(self, *exc):
        try:
            self.session.maintain_connection = False
        finally:
            self.resources.close()

    def _status(self, status):
        log.debug('GATT session: %s', status.name)
        if status == GattSessionStatus.ACTIVE:
            self._active.set()
        elif self._active.is_set():
            # An automatic reconnect is a different link. Never continue a
            # half-finished registration or retry its writes on that link.
            self._lost = True

    def _changed(self, sender, args):
        self.changed = True
        log.debug('GattServicesChanged')

    @property
    def is_connected(self):
        return (not self._lost and self.session.session_status == GattSessionStatus.ACTIVE
                and self.device.connection_status == BluetoothConnectionStatus.CONNECTED)

    def require_active(self):
        if self._lost or self.session.session_status != GattSessionStatus.ACTIVE:
            raise GattUnavailable('相机蓝牙连接已中断，已停止本次操作，未重新配对。')

    async def _query_services(self, service_id=None, *, cache=Cache.CACHED):
        # Only the first lookup may have to wait for Windows to bring up ATT.
        for attempt in range(3):
            if service_id is None:
                result = await self.device.get_gatt_services_async(cache)
            else:
                result = await self.device.get_gatt_services_for_uuid_async(UUID(service_id), cache)
            if (result.status != GattCommunicationStatus.UNREACHABLE or self.services
                    or self._active.is_set() or attempt == 2):
                break
            await asyncio.sleep(.5)
            if self._lost:
                self.require_active()
        services = checked(result, '打开相机蓝牙服务').services
        for svc in services:
            self.resources.callback(svc.close)
        return services

    async def _open_service(self, service_id):
        services = await self._query_services(service_id)
        if self.changed:
            return
        if len(services) != 1:
            raise RuntimeError('无法确定相机蓝牙服务，请检查机型及固件。')
        self.services[service_id] = services[0]

    async def _refresh_services(self):
        # WinRT recommends GetGattServicesAsync(Cached) after a map change.
        # The old services still own listener tokens until they are rebound.
        self.changed = False
        self.chars.clear()
        self.services.clear()
        primary = await self._query_services()
        if self.changed:
            return
        for service in primary:
            sid = str(service.uuid)
            if sid not in self.service_for.values():
                continue
            if sid in self.services:
                raise RuntimeError('无法确定相机蓝牙服务，请检查机型及固件。')
            self.services[sid] = service

    async def _prepare_pairing_directory(self, primary):
        required = set(self.service_for.values())
        # Windows can populate values from services the app never uses. Cover
        # their definitions too, including empty include lists, before pairing.
        # No characteristic values are requested during discovery.
        for svc in primary:
            sid = str(svc.uuid)
            if sid in SYSTEM_SERVICES:
                continue
            if sid in self.services:
                raise RuntimeError('相机蓝牙服务重复，未发起配对。')
            self.require_active()
            log.debug('Query included services: %s', sid[:8])
            included = await svc.get_included_services_async(Cache.UNCACHED)
            for child in checked(included, '查询相机包含的蓝牙服务').services:
                self.resources.callback(child.close)
            self.require_active()
            log.debug('Query characteristics: %s', sid[:8])
            result = await svc.get_characteristics_async(Cache.UNCACHED)
            chars = checked(result, '查询相机蓝牙特征目录').characteristics
            log.debug('Pairing directory %s: included=%d characteristics=%d',
                      sid[:8], len(included.services), len(chars))
            if sid not in required:
                continue
            self.services[sid] = svc
            for ch in chars:
                key = str(ch.uuid)
                if self.service_for.get(key) == sid:
                    if key in self.chars:
                        raise RuntimeError('相机蓝牙特征重复，未发起配对。')
                    self.chars[key] = ch
        if not required.issubset(self.services):
            raise RuntimeError('相机蓝牙服务目录不完整，未发起配对。')

    async def _resolve(self, key, *, live_group=()):
        service_id = self.service_for[key]
        if service_id not in self.services:
            await self._open_service(service_id)
        if self.changed:
            return
        # The service request can initiate the link. ACTIVE alone does not
        # imply that encryption or the peer's Service Changed is complete.
        await self.wait_active()
        if self.changed:
            return
        svc = self.services[service_id]
        try:
            if live_group:
                # CLIENT and FRIENDLY share one declaration range. Resolve both
                # from the same fresh service object before submitting either write.
                result = await svc.get_characteristics_async(Cache.UNCACHED)
            else:
                result = await svc.get_characteristics_for_uuid_async(UUID(key), Cache.CACHED)
        except OSError as error:
            # Service Changed can invalidate the service while this lookup is
            # pending. Only discard that lookup; discover() owns the retry budget.
            if not self.changed or getattr(error, 'winerror', None) != E_ILLEGAL_METHOD_CALL:
                raise
            self.require_active()
            log.debug('Characteristic lookup invalidated by GattServicesChanged (0x8000000E)')
            return
        if self.changed:
            return
        chars = checked(result, '查找相机蓝牙特征').characteristics
        wanted = live_group or (key,)
        resolved = {}
        for ch in chars:
            name = str(ch.uuid)
            if name not in wanted:
                continue
            if name in resolved:
                raise RuntimeError('相机蓝牙特征重复，未继续操作。')
            resolved[name] = ch
        if len(resolved) != len(wanted):
            raise RuntimeError('无法确定相机蓝牙特征，请检查机型及固件。')
        self.chars.update(resolved)

    async def wait_active(self):
        await self._active.wait()
        self.require_active()

    async def prepare(self, needed, *, bonded=False, reconnect=False):
        # Windows can require a service request to initiate the LE connection.
        # A cached service alone isn't enough to start resolving characteristics.
        if not bonded:
            # After unpairing, Windows may still be finishing the previous
            # connection and initializing GATT before it issues our first query.
            try:
                async with asyncio.timeout(45):
                    primary = await self._query_services(cache=Cache.UNCACHED)
                    await self.wait_active()
            except TimeoutError:
                raise RuntimeError('等待蓝牙建链和主服务超时，未发起配对。') from None
            log.debug('Primary services ready: %d', len(primary))
        async with asyncio.timeout(25):
            if not bonded:
                await self._prepare_pairing_directory(primary)
            # Only an approved reconnect starts with a live registration lookup.
            # Continuing first-use approval also has a bond, but starts with STATE.
            try:
                await self.discover(needed, connecting=reconnect)
            except GattError as error:
                if not reconnect or error.status != GattCommunicationStatus.UNREACHABLE:
                    raise
                raise GattUnavailable('已登记相机的蓝牙服务不可达。已保留配对，未写入本机标识。') from error
            self.require_active()

    async def discover(self, needed, *, connecting=False):
        # A Windows service-map change requires fresh references even when
        # it comes from the local cache rather than a remote indication.
        log.debug('Resolve start: changed=%s live=%s', self.changed, connecting)
        for attempt in range(3):
            if self._lost:
                self.require_active()
            try:
                if self.changed:
                    await self._refresh_services()
                for key in (*self.listeners, *needed):
                    if self.changed:
                        break
                    if key not in self.chars:
                        await self._resolve(key, live_group=needed if connecting and key == needed[0] else ())
            except OSError as error:
                # A directory operation can be cancelled before the change
                # callback is delivered. This loop never submits value writes.
                if not _winrt_cancelled(error) or not (connecting or self.changed):
                    raise
                self.require_active()
                self.changed = True
            except GattError:
                if not self.changed:
                    raise
            if not self.changed:
                break
            log.debug('Discarding invalidated definitions (pass %d)', attempt + 1)
        else:
            raise RuntimeError('相机蓝牙服务仍在变化，请稍后重连。')

        # A local ValueChanged token belongs to the old characteristic, not its UUID.
        for key, (old, token, callback) in self.listeners.items():
            ch = self.chars[key]
            if ch is not old:
                self.listeners[key] = ch, ch.add_value_changed(callback), callback
                old.remove_value_changed(token)
        log.debug('Resolve complete: changed=%s', self.changed)

    async def write(self, key, value, step):
        phase = '刷新蓝牙服务时中断，尚未提交写入'
        try:
            if self.changed or key not in self.chars:
                await self.discover((key,))
            self.require_active()
            phase = '准备加密写入时中断，尚未提交写入'
            ch = self.chars[key]
            ch.protection_level = GattProtectionLevel.ENCRYPTION_REQUIRED
            writer = DataWriter()
            try:
                writer.write_bytes(value)
                buf = writer.detach_buffer()
            finally:
                writer.close()
            if self.changed:
                raise RuntimeError(Text(f'{step}：相机服务再次变化，未提交写入。',
                                        f'{english(step)}: camera services changed again. No write was submitted.'))
            self.require_active()
            phase = '向 Windows 提交写入时中断，结果未知'
            log.debug('%s: call WriteValueWithResultAsync', step)
            operation = ch.write_value_with_result_async(buf, GattWriteOption.WRITE_WITH_RESPONSE)
            phase = '已调用 Windows 写入接口，等待结果时中断'
            log.debug('%s: operation returned', step)
            result = await operation
            log.debug('%s: result %s', step, result.status.name)
        except OSError as error:
            if not _winrt_cancelled(error):
                raise
            raise GattInterrupted(Text(f'{step}：{phase}。', f'{english(step)}: {english(phase)}.')) from error
        checked(result, step)

    async def read(self, key, step, *, encrypted=False):
        if self.changed or key not in self.chars:
            await self.discover((key,))
        self.require_active()
        ch = self.chars[key]
        if encrypted:
            ch.protection_level = GattProtectionLevel.ENCRYPTION_REQUIRED
        result = await ch.read_value_async(Cache.UNCACHED)
        return bytes(checked(result, step).value)

    @contextmanager
    def listen(self, key, on_value):
        # These Leica characteristics notify without a writable 0x2902.
        # Bleak.start_notify would additionally try to write that descriptor.
        loop = asyncio.get_running_loop()
        def deliver(code):
            current = self.listeners.get(key)
            if current and current[2] is received and not self._lost:
                on_value(code)

        def received(sender, event):
            value = bytes(event.characteristic_value)
            if value and not loop.is_closed():
                loop.call_soon_threadsafe(deliver, value[0])
        ch = self.chars[key]
        self.listeners[key] = ch, ch.add_value_changed(received), received
        try:
            yield
        finally:
            ch, token, _ = self.listeners.pop(key)
            ch.remove_value_changed(token)
