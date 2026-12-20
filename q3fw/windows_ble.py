"""Native Windows pairing and startup for the Q3 43 OS-bonding GATT service."""
import asyncio
import re
import time
import uuid
from contextlib import ExitStack, asynccontextmanager, closing
from dataclasses import dataclass, field, replace

from bleak import BleakScanner
from bleak.exc import BleakError
from winrt.windows.devices.bluetooth import (
    BluetoothAddressType, BluetoothAdapter, BluetoothConnectionStatus, BluetoothLEDevice,
)
from winrt.windows.devices.enumeration import (
    DeviceInformation, DevicePairingKinds, DevicePairingProtectionLevel, DevicePairingResultStatus,
    DeviceUnpairingResultStatus,
)
from looks_text import Text, english
from q3_gatt import CameraGatt, GattError, GattInterrupted, GattUnavailable
from q3_registration import PairedEndpoint, PairingIssue, Registration

SERVICE = 'e273bf5f-7065-4c43-bbf1-818cdfddb5c4'
WIFI_SERVICE = 'ea85f960-d832-4c6b-b649-15a7c77cd285'
DEVICE_INFO_SERVICE = '0000180a-0000-1000-8000-00805f9b34fb'
CLIENT = '2b04a61b-7ebb-49d4-b3bf-7046c7eb3b9e'
FRIENDLY = '85d27733-ccd3-4845-b1da-d2eead81e443'
INITIAL = 'cacc5405-74fb-466d-b0b1-2bb39e4f4630'
FIRMWARE = '00002a26-0000-1000-8000-00805f9b34fb'
AP = 'd407dc53-df2b-4b63-ad5c-6b3e6ba0f2b5'
ACTION = '321011a6-3555-44d3-90cd-ee2d5ef27d96'
ACTION_RESULT = 'e52a04ed-74a3-4fc6-bc2d-7d338a709851'
STATE = '3e23fae1-fbd4-4d00-b9f2-6b9327a96f26'
SSID = 'b097cdc7-f0ba-480a-980f-393016ea33cc'
BSSID = '1503c1f6-ec84-46c2-8dce-240ec979390d'
WIFI_KEY = 'e2439b9b-f89d-40f5-a95e-2760adb523e2'
# The camera advertises only SERVICE. AP and STATE belong to a separate service.
SERVICE_FOR = {
    CLIENT: SERVICE, FRIENDLY: SERVICE, INITIAL: SERVICE, ACTION: SERVICE,
    ACTION_RESULT: SERVICE, SSID: SERVICE, BSSID: SERVICE, WIFI_KEY: SERVICE,
    AP: WIFI_SERVICE, STATE: WIFI_SERVICE, FIRMWARE: DEVICE_INFO_SERVICE,
}
CONNECTABLE = 0
STARTING = 2
PAIRABLE = 3
MODEL = re.compile(r'\bQ3[ _-]*43\b', re.I)
# A Q3 43 first bond still has service discovery traffic after PairAsync.
# Match the observed first-write window; this is not an encryption signal.
FIRST_BOND_SETTLE_SECONDS = 3.5
# Match FOTOS' post-SDK release window, not an extra delay after Wi-Fi cleanup.
BLE_RELEASE_SECONDS = 15


def check(stop):
    if stop.is_set():
        raise RuntimeError('已取消连接。')


@dataclass(frozen=True, repr=False)
class CameraAdvertisement:
    address: int
    address_type: BluetoothAddressType
    mode: int
    camera_id: bytes | None

    @property
    def scan_key(self):
        # The five-byte advertising ID selects a camera, not a Windows bond.
        if self.camera_id is not None:
            return self.camera_id
        return self.address, self.address_type


def camera_advertisement(dev, adv):
    data = adv.manufacturer_data.get(0x1a05)
    # Bleak merges ADV and SCAN_RSP, so count distinct service UUIDs.
    if not data or set(adv.service_uuids) != {SERVICE} or not MODEL.search(adv.local_name or dev.name or ''):
        return None
    # Bleak keeps BLEDevice.details from the first packet for the address.
    # platform_data contains the current WinRT ADV/SCAN_RSP pair.
    packets = adv.platform_data[1]
    raw = packets.adv or packets.scan
    # xi6 treats byte 0 as flags and uses bytes 1 through 5 as AdvertisementData.uuid.
    camera_id = data[1:6] if len(data) >= 6 else None
    return CameraAdvertisement(raw.bluetooth_address, raw.bluetooth_address_type, data[0] & 15, camera_id)


async def find_camera(stop, *, verified_id=None, registered_pair=False):
    radio = await BluetoothAdapter.get_default_async()
    if not radio or not radio.is_low_energy_supported:
        raise RuntimeError('Windows 未检测到低功耗蓝牙，请确认蓝牙已开启且未被虚拟机占用。')
    cameras = {}
    matched = asyncio.Event() if verified_id is not None else None

    def received(dev, adv):
        camera = camera_advertisement(dev, adv)
        if camera is not None:
            cameras[camera.scan_key] = camera
            if matched is not None and camera.camera_id == verified_id:
                matched.set()

    async with BleakScanner(received):
        loop = asyncio.get_running_loop()
        started = loop.time()
        while loop.time() - started < 29:
            if matched is None:
                await asyncio.sleep(.4)
            else:
                try:
                    await asyncio.wait_for(matched.wait(), .4)
                except TimeoutError:
                    pass
            check(stop)
            if len(cameras) > 1 or (matched is not None and matched.is_set()):
                break
            if cameras:
                candidate = next(iter(cameras.values()))
                # Only shorten discovery for a unique approved Windows endpoint.
                # The candidate still has to resolve to that endpoint before unpairing.
                if registered_pair and candidate.camera_id and candidate.mode == PAIRABLE:
                    break
                if loop.time() - started >= 2.4:
                    break
        else:
            raise RuntimeError('未找到 Q3 43。请打开相机，确认蓝牙已开启，且未连接其他设备。')
    # Include any final packets delivered while the WinRT watcher stopped.
    check(stop)
    if len(cameras) > 1:
        raise RuntimeError('附近有多台 Q3 43，请仅保留目标相机开启。')
    return next(iter(cameras.values()))


async def wait_for_mode(target, expected, timeout, stop, *, repair_target=None):
    # Reacquire the address from a fresh advertisement. A scanner's device
    # dictionary can still contain the old private address after a rotation.
    latest = None

    def received(dev, adv):
        nonlocal latest
        camera = camera_advertisement(dev, adv)
        if camera is not None and target.scan_key == camera.scan_key:
            latest = camera

    async with BleakScanner(received):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(.4)
            check(stop)
            if latest is not None and (expected is None or latest.mode == expected):
                return latest
    if expected is None:
        raise RuntimeError('未能再次确认相机广播与 Windows 配对的对应关系，未更改配对。')
    if expected == CONNECTABLE:
        raise PairingIssue('正常重连请返回拍摄画面。仅当原配对反复无法使用时，才需要修复。',
                           repair_target=repair_target)
    raise RuntimeError('未检测到该相机进入配对状态，未发起配对。')


async def device_info(device):
    # BluetoothLEDevice.device_information is a snapshot, not live pairing state.
    snapshot = device.device_information
    info = await DeviceInformation.create_from_id_async(snapshot.id, [], snapshot.kind)
    if not info:
        raise RuntimeError('Windows 未能识别相机，请保持相机唤醒后重试。')
    return info


async def paired_devices():
    selector = BluetoothLEDevice.get_device_selector_from_pairing_state(True)
    # The paired-only selector filters rows; it doesn't request the flag itself.
    return await DeviceInformation.find_all_async(selector, ['System.Devices.Aep.IsPaired'])


def incomplete_pairing(target=None):
    if target is not None:
        return PairingIssue('Windows 已配对，但没有 Q3 Looks 的机身授权记录。请在机身打开「Leica FOTOS → 配对」。'
                            '可沿用现有配对继续授权；若原配对已失效，可单独修复。', resume_target=target)
    return PairingIssue('Windows 已配对，但没有 Q3 Looks 的机身授权记录。无法确认唯一的配对设备，请核对蓝牙设置。')


async def check_saved_pairing(stop, resume_target=None):
    """Read only the app record and paired endpoint list, without scanning."""
    check(stop)
    registration = Registration.load()
    if registration is None or registration.pending_approval:
        # A scan alone can cause Windows to reconnect an orphaned bond.
        # Check paired endpoints before starting an advertisement watcher.
        saved = [item for item in await paired_devices() if MODEL.search(item.name or '')]
        check(stop)
        target = None
        if len(saved) == 1 and saved[0].pairing.is_paired:
            target = PairedEndpoint(saved[0].id, int(saved[0].kind))
        if resume_target is None and saved:
            raise incomplete_pairing(target)
        if resume_target is not None and resume_target != target:
            raise RuntimeError('Windows 配对记录已变化，未继续授权或发起配对。')
    elif resume_target is not None:
        raise RuntimeError('本机已有授权记录，请重新发起连接。')
    return registration


def check_endpoint(target, info):
    if not info.pairing.is_paired or not target.matches(info):
        raise RuntimeError('当前相机与选中的 Windows 配对记录不一致，未继续授权。')


async def fresh_pairing_target(registration, stop):
    """Select at most one Windows bond for an explicit new-pairing action."""
    check(stop)
    saved = [item for item in await paired_devices()
             if MODEL.search(item.name or '') or (registration and registration.matches(item))]
    check(stop)
    if not saved:
        return None
    if len(saved) != 1 or not saved[0].pairing.is_paired:
        raise PairingIssue('无法确认唯一的 Q3 43 蓝牙配对，未移除任何设备。请核对 Windows 蓝牙设置。')
    info = saved[0]
    if registration is not None:
        if not registration.matches(info):
            raise PairingIssue('Windows 配对与本机登记的相机不符，未移除任何设备。')
        return registration
    return PairedEndpoint(info.id, int(info.kind))


async def check_repair_target(target, stop):
    if target is None or await fresh_pairing_target(Registration.load(), stop) != target:
        raise PairingIssue('Windows 配对或本机登记已变化，未移除任何设备。')


async def remove_selected_pairing(target, progress, stop, *, fresh_pair=False):
    """Recheck the selected bond against the live camera before replacing it."""
    progress('正在核对本机配对和机身配对页面…')
    registered = fresh_pair and isinstance(target, Registration) and not target.pending_approval
    camera = await find_camera(stop, registered_pair=registered)
    if camera.mode != PAIRABLE or not camera.camera_id:
        raise RuntimeError('请先在这台 Q3 43 上打开「Leica FOTOS → 配对」再试。未移除任何设备。')
    device = await BluetoothLEDevice.from_bluetooth_address_async(camera.address, camera.address_type)
    if not device:
        raise RuntimeError('无法核对相机，未移除任何设备。')
    with closing(device):
        info = await device_info(device)
        check_endpoint(target, info)
    await check_repair_target(target, stop)
    progress('正在移除此电脑上选定的 Q3 43 配对…')
    check(stop)
    result = await info.pairing.unpair_async()
    if result.status != DeviceUnpairingResultStatus.UNPAIRED:
        raise RuntimeError(Text(
            f'Windows 未确认移除原配对（{result.status.name}），未开始新配对。',
            f'Windows did not confirm removal of the old pairing ({result.status.name}). No new pairing was started.'))
    progress('本机旧配对已移除，正在重新识别同一台相机…')
    check(stop)
    return camera.camera_id


@asynccontextmanager
async def selected_device(progress, stop, allow_pair, readd_target=None, resume_target=None, *, fresh_pair=False):
    if fresh_pair:
        if not allow_pair or readd_target is not None or resume_target is not None:
            raise RuntimeError('重新配对不能与其他连接方式同时使用，未更改配对。')
        registration = Registration.load()
        target = await fresh_pairing_target(registration, stop)
        if target is not None:
            readd_target = await remove_selected_pairing(target, progress, stop, fresh_pair=True)
    else:
        registration = await check_saved_pairing(stop, resume_target)
    progress('正在查找附近的 Q3 43…')
    # Only this action has just verified the advertising ID and removed its bond.
    camera = await find_camera(stop, verified_id=readd_target if fresh_pair else None)
    if fresh_pair and readd_target is None:
        # No Windows bond at preflight. A stale app record must not turn this
        # action into a reconnect, even if the endpoint changes during the scan.
        readd_target = camera.scan_key
    refreshed = False
    while True:
        check(stop)
        if readd_target is not None and camera.scan_key != readd_target:
            raise RuntimeError('未能重新识别同一台相机，未发起新配对。')
        if camera.mode not in (CONNECTABLE, STARTING, PAIRABLE):
            raise RuntimeError('相机处于休眠或不支持的连接状态，请唤醒相机。')
        if resume_target is not None and camera.mode != PAIRABLE:
            raise RuntimeError('相机尚未进入配对页，未继续机身授权。Windows 配对已保留。')
        device = await BluetoothLEDevice.from_bluetooth_address_async(camera.address, camera.address_type)
        if not device:
            raise RuntimeError('Windows 无法打开相机蓝牙设备。')
        with closing(device):
            info = await device_info(device)
            check(stop)
            if resume_target is not None:
                # An existing OS bond is not an approved Q3 Looks client. Only
                # this explicit branch may start a new permission exchange on it.
                check_endpoint(resume_target, info)
                progress('正在使用已有的 Windows 配对连接相机…')
                yield device, None
                return
            if info.pairing.is_paired:
                if readd_target is not None:
                    raise RuntimeError('Windows 仍报告已配对。未复用旧配对，也不会自动重试，请核对蓝牙状态。')
                if registration is None or registration.pending_approval:
                    raise incomplete_pairing()
                if not registration.matches(info):
                    raise PairingIssue('当前相机与 Q3 Looks 登记的 Windows 设备不一致，未更改配对。')
                if camera.mode != PAIRABLE:
                    progress('正在连接已登记的 Q3 43…')
                    yield device, registration.client_id
                    return
                progress('请返回拍摄画面，检测到可连接状态后自动重连。')
                expected, timeout = CONNECTABLE, 10
            elif registration is not None and readd_target is None and not refreshed:
                # An address lookup may still be a cached unpaired endpoint.
                # Give Windows one fresh advertisement, never pair over a saved identity.
                progress('正在重新核对已登记相机的蓝牙地址…')
                refreshed = True
                expected, timeout = None, 5
            else:
                saved = await paired_devices()
                check(stop)
                if any(MODEL.search(item.name or '') or (registration and registration.matches(item))
                       for item in saved):
                    raise PairingIssue('Windows 已保存 Q3 43，但未能与当前广播匹配。请核对蓝牙设置，未重新配对。')
                if registration is not None and readd_target is None:
                    raise PairingIssue('Windows 没有确认已登记相机的蓝牙配对。若已移除旧配对，可选择重新添加；机身授权成功前保留原登记。',
                                       readd_target=camera.scan_key if allow_pair else None)
                if not allow_pair:
                    raise RuntimeError('请先在相机的 Leica FOTOS 菜单中选择配对，再点连接。')
                if camera.mode == PAIRABLE:
                    if Registration.load() != registration:
                        raise RuntimeError('本机登记已变化，未开始新配对。')
                    if registration is not None and not registration.pending_approval:
                        replace(registration, pending_approval=True).save()
                    yield device, None
                    return
                progress('请在机身选择 Leica FOTOS → 配对。两分钟内自动继续，无需再次点击。')
                expected, timeout = PAIRABLE, 120
        camera = await wait_for_mode(camera, expected, timeout, stop,
                                     repair_target=registration if allow_pair else None)


async def pair(client, progress, stop):
    info = await device_info(client.device)
    check(stop)
    client.require_active()
    if info.pairing.is_paired:
        raise PairingIssue('Windows 配对状态已变化，未发起配对或登记。')
    if not info.pairing.can_pair:
        raise RuntimeError('Windows 尚未将这台相机标记为可配对，未发起配对。')
    custom = info.pairing.custom
    kind = DevicePairingKinds.CONFIRM_ONLY
    def accept(sender, args):
        if args.pairing_kind == kind and not stop.is_set():
            args.accept()
    token = custom.add_pairing_requested(accept)
    try:
        progress('请在机身确认本次配对。如果提示替换其他设备，请取消。')
        operation = custom.pair_async(kind, DevicePairingProtectionLevel.ENCRYPTION)
        async with asyncio.timeout(50):
            result = await operation
        if result.status == DevicePairingResultStatus.ALREADY_PAIRED:
            raise PairingIssue('Windows 已有配对，但尚未确认机身授权。未重新登记。')
        if result.status != DevicePairingResultStatus.PAIRED:
            raise RuntimeError(Text(
                f'Windows 配对未完成（{result.status.name}），请检查相机配对页面。',
                f'Windows pairing did not complete ({result.status.name}). Check the pairing screen on the camera.'))
    finally:
        custom.remove_pairing_requested(token)


async def register(client, uid, name, progress, stop):
    async def write(key, value, step):
        # Retry only an explicit security rejection on the same live link.
        # A cancelled or unacknowledged write is not safe to assume rejected.
        for attempt in range(5):
            check(stop)
            try:
                await client.write(key, value, step)
                return
            except GattError as error:
                if (error.code not in (0x05, 0x0f) or attempt == 4 or
                        client.changed or not client.is_connected):
                    raise
                await asyncio.sleep(.1)

    progress('正在向相机登记本机标识…')
    await write(CLIENT, uid.bytes, '登记本机标识')
    # Windows can report a local service-map update even without an ATT
    # indication. Refresh the next target in write(), never replay an ACKed ID.
    # z39.i writes the actual UTF-8 byte count plus one NUL, not a padded field.
    progress('正在登记本机名称…')
    await write(FRIENDLY, name.encode('utf-8') + b'\0', '登记本机名称')


class CameraStatus:
    """Honor explicit errors even when WinRT misses positive notifications."""

    def __init__(self):
        self.active = False
        self.failure = None
        self.release_at = 0.0

    def remote_ready(self):
        self.release_at = time.monotonic() + BLE_RELEASE_SECONDS

    def transfer_ended(self, _task):
        self.release_at = 0.0

    async def finish(self, client, stop):
        # A managed PTP session can outlive this BLE handoff. Do not restart
        # BLE or make an established Wi-Fi session depend on BLE liveness.
        while not stop.is_set():
            remaining = self.release_at - time.monotonic()
            if remaining <= 0 or not client.is_connected:
                break
            await asyncio.sleep(min(.2, remaining))

    def state_changed(self, code):
        if code == 1:  # Disabled can precede Enabled on a normal startup.
            if self.active and not self.failure:
                self.failure = '相机热点已关闭。'
        elif code in (2, 3):
            self.active = True
        elif not self.failure:
            self.failure = '相机报告连接失败，已停止连接。'

    def action_result(self, code):
        # ACTION success is not an AP-ready indication. Failures can also arrive
        # after the AP starts, while Native Wi-Fi is still associating.
        if code and not self.failure:
            self.failure = {
                1: '机身已取消连接。',
                2: '机身正在自动传输，请结束后重试。',
                3: '机身正在测试连接，请结束后重试。',
                4: '机身正在通过 USB 供电，暂时无法连接。',
                5: '机身处于 Wi-Fi 客户端模式，无法启用热点。',
            }.get(code, Text(f'机身拒绝远程操作（{code}）。', f'The camera rejected remote operation ({code}).'))

    def check_failure(self):
        if self.failure:
            raise RuntimeError(self.failure)

    async def before_wifi(self, client, stop):
        # Deliver pending STATE / ACTION_RESULT callbacks. An unsolicited ATT
        # notification can reach the controller without reaching ValueChanged.
        # Native WLAN must find and associate with the exact advertised AP.
        await asyncio.sleep(0)
        check(stop)
        self.check_failure()
        if not client.is_connected:
            raise RuntimeError('蓝牙连接已中断，未切换 Wi-Fi。')


@dataclass(frozen=True, repr=False)
class CameraNetwork:
    ssid: bytes
    bssid: str
    # A second handoff checks the AP identity, not the previous one-use key.
    key: bytearray = field(compare=False, repr=False)


async def camera_network(client, stop):
    await client.discover((SSID, BSSID, WIFI_KEY))
    check(stop)
    ssid = (await client.read(SSID, '读取热点名称', encrypted=True)).rstrip(b'\0')
    check(stop)
    mac = await client.read(BSSID, '读取热点地址', encrypted=True)
    if len(mac) > 6 and not any(mac[6:]):
        mac = mac[:6]
    if len(mac) != 6:
        text = mac.rstrip(b'\0').replace(b':', b'').replace(b'-', b'')
        if not re.fullmatch(rb'[0-9a-fA-F]{12}', text):
            raise RuntimeError('相机未提供可验证的热点地址，未切网。')
        mac = bytes.fromhex(text.decode('ascii'))
    if not 1 <= len(ssid) <= 32 or not any(mac) or mac[0] & 1:
        raise RuntimeError('相机热点信息无效，未切网。')
    check(stop)
    key = (await client.read(WIFI_KEY, '读取相机热点连接信息', encrypted=True)).rstrip(b'\0')
    if not re.fullmatch(rb'[ -~]{8,63}|[0-9a-fA-F]{64}', key):
        raise RuntimeError('相机返回的热点口令无效，未切换 Wi-Fi。请重新打开机身配对页面。')
    return CameraNetwork(ssid, mac.hex(':'), bytearray(key))


async def identify(client, uid, name, progress, stop):
    async with asyncio.timeout(40):
        try:
            await register(client, uid, name, progress, stop)
        except GattInterrupted as error:
            check(stop)
            raise RuntimeError(Text(f'{error}未重发，已保留 Windows 配对。',
                                    f'{english(error)} The write was not retried. The Windows pairing was kept.')) from error
        await client.discover((INITIAL, FIRMWARE))
        progress('正在读取机身状态和固件版本…')
        check(stop)
        await client.read(INITIAL, '读取机身状态')
        check(stop)
        await client.read(FIRMWARE, '读取固件版本')


async def connect_session(client, uid, name, reconnect, progress, stop, transfer, *, resume_target=None):
    enrolled_network = None
    if reconnect:
        await identify(client, uid, name, progress, stop)
        await asyncio.to_thread(stop.wait, 2)
    else:
        enrollment = CameraStatus()
        with ExitStack() as listeners:
            listeners.enter_context(client.listen(STATE, enrollment.state_changed))
            if resume_target is None:
                await pair(client, progress, stop)
                progress('Windows 已配对，正在等待相机完成蓝牙初始化…')
                await asyncio.to_thread(stop.wait, FIRST_BOND_SETTLE_SECONDS)
            else:
                check_endpoint(resume_target, await device_info(client.device))
            check(stop)
            client.require_active()
            await identify(client, uid, name, progress, stop)
            async with asyncio.timeout(20):
                enrolled_network = await camera_network(client, stop)
            await enrollment.before_wifi(client, stop)

            async def approved():
                # End just the first STATE subscription. Keep the camera WLAN
                # associated through the handoff and commit before trying PTP.
                listeners.close()
                progress('机身已许可，正在完成首次登记…')
                await asyncio.to_thread(stop.wait, 2.4)
                check(stop)
                info = await device_info(client.device)
                check(stop)
                if not info.pairing.is_paired:
                    raise RuntimeError('已收到机身许可，但 Windows 未确认蓝牙配对；未保存登记。')
                if resume_target is not None:
                    check_endpoint(resume_target, info)
                Registration(info.id, int(info.kind), uid).save()
                return client.is_connected

            result = await transfer(uid, enrolled_network, enrollment, approved)
        if result is not None:
            await enrollment.finish(client, stop)
            return result
        if not client.is_connected:
            return None

    # Only a new Remote Operation needs new STATE notifications. Attach before
    # reading the wireless configuration, not after the camera can signal ready.
    check(stop)
    status = CameraStatus()
    async with asyncio.timeout(20):
        await client.discover((STATE,))
    with ExitStack() as listeners:
        listeners.enter_context(client.listen(STATE, status.state_changed))
        async with asyncio.timeout(20):
            network = await camera_network(client, stop)
            if enrolled_network is not None and network != enrolled_network:
                raise RuntimeError('配对后相机热点已变化，已停止连接。')
            await client.discover((AP, ACTION, ACTION_RESULT))
        listeners.enter_context(client.listen(ACTION_RESULT, status.action_result))
        progress('正在启动相机远程操作…')
        async with asyncio.timeout(20):
            check(stop)
            status.check_failure()
            await client.write(AP, b'\x01', '选择热点模式')
            check(stop)
            status.check_failure()
            await client.write(ACTION, b'\x03', '启动远程操作')
        await status.before_wifi(client, stop)
        result = await transfer(uid, network, status)
    if result is not None:
        await status.finish(client, stop)
    return result


@asynccontextmanager
async def ready_camera(progress, stop, allow_pair, readd_target=None, resume_target=None, *, fresh_pair=False):
    async with selected_device(progress, stop, allow_pair, readd_target, resume_target,
                               fresh_pair=fresh_pair) as (device, saved_uid):
        # Windows may already have brought up the link during device selection.
        # Skip only the pre-GATT delay, never discovery, pairing or initialization.
        if resume_target is None and not (
                fresh_pair and device.connection_status == BluetoothConnectionStatus.CONNECTED):
            await asyncio.to_thread(stop.wait, 1)
        check(stop)
        async with CameraGatt(device, SERVICE_FOR) as client:
            needed = (CLIENT, FRIENDLY) if saved_uid is not None else (STATE, CLIENT, FRIENDLY)
            bonded = saved_uid is not None or resume_target is not None
            progress('正在查找相机登记服务…' if bonded else '正在读取配对所需的蓝牙服务目录…')
            try:
                await client.prepare(needed, bonded=bonded, reconnect=saved_uid is not None)
            except GattUnavailable as error:
                check(stop)
                if saved_uid is None or not allow_pair:
                    raise
                snapshot = device.device_information
                target = Registration(snapshot.id, int(snapshot.kind), saved_uid)
                raise PairingIssue(Text(
                    f'{error}请唤醒相机并退出其他相机应用。若反复失败，可在机身配对页修复。',
                    f'{english(error)} Wake the camera and close other camera apps. If this keeps happening, '
                    'you can repair the pairing on the camera’s pairing screen.'), repair_target=target) from error
            except TimeoutError:
                if bonded:
                    if not client.is_connected:
                        raise RuntimeError('Windows 已记录配对，但未能建立蓝牙连接。未重新配对。') from None
                    raise RuntimeError('已建立蓝牙连接，但登记服务未就绪，未提交身份写入。') from None
                raise RuntimeError('相机蓝牙服务没有就绪，未发起配对或登记。') from None
            check(stop)
            yield client, saved_uid


async def startup(progress, stop, transfer, *, name, allow_pair=False, readd_target=None, resume_target=None,
                  repair_target=None, fresh_pair=False):
    if repair_target is not None:
        if not allow_pair or fresh_pair or readd_target is not None or resume_target is not None:
            raise RuntimeError('修复配对需单独确认，未更改配对。')
        await check_repair_target(repair_target, stop)
        readd_target = await remove_selected_pairing(repair_target, progress, stop)
    try:
        async with ready_camera(progress, stop, allow_pair, readd_target, resume_target,
                                fresh_pair=fresh_pair) as (client, saved_uid):
            uid = saved_uid or uuid.uuid4()
            result = await connect_session(client, uid, name, saved_uid is not None, progress, stop, transfer,
                                           resume_target=resume_target)
            if result is not None:
                return result

        # The first permission completed, but the BLE link ended during handoff.
        # Reopen only the newly approved endpoint, never start a second pairing.
        check(stop)
        progress('机身已授权，正在重新连接这台相机…')
        async with ready_camera(progress, stop, False) as (client, saved_uid):
            if saved_uid != uid:
                raise RuntimeError('已授权的相机登记发生变化，未继续连接。')
            return await connect_session(client, uid, name, True, progress, stop, transfer)
    except TimeoutError:
        raise RuntimeError('等待相机回应超时。请确认机身处于唤醒状态。') from None
    except BleakError:
        raise RuntimeError('蓝牙会话未完成。Windows 中显示已配对，不代表机身已接受本次连接。') from None
