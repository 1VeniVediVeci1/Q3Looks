"""Bilingual display strings for Q3 Looks. Only the window chooses a language."""
from looks_en_connection import EN as CONNECTION
from looks_en_media import EN as MEDIA


class Text(str):
    """Keep both renderings of a formatted message through worker queues and exceptions."""
    def __new__(cls, zh, en):
        value = super().__new__(cls, zh)
        value.en = en
        return value

    def __str__(self):
        # Existing callers use str(exc) for both user messages and CLI output.
        return self


def english(value):
    text = str(value)
    return text.en if isinstance(text, Text) else EN.get(text, text)


EN = {
    **CONNECTION,
    **MEDIA,
    # Main window and connection state
    '未连接': 'Disconnected',
    '连接中': 'Connecting',
    '已连接': 'Connected',
    '正在结束': 'Ending session',
    '重新配对并连接': 'Re-pair & connect',
    '请先在相机上打开「Leica FOTOS → 配对」。': 'On the camera, open Leica FOTOS → Pairing.',
    '打开蓝牙设置': 'Open Bluetooth settings',
    '请手动打开 Windows 设置 → 蓝牙和设备。': 'Open Windows Settings → Bluetooth & devices.',
    '正在准备重新配对…': 'Preparing to pair again…',
    '正在取消…': 'Canceling…',
    '正在断开…': 'Disconnecting…',
    '断开连接': 'Disconnect',
    '正在等待当前操作结束并恢复 Wi-Fi…': 'Finishing the current task and restoring Wi-Fi…',
    '可下载照片、导入新滤镜或删除已有滤镜。': 'Download photos, import a Look or delete an existing one.',
    '结束相机会话': 'Ending the camera session',
    '已断开。下次连接请再次打开「Leica FOTOS → 配对」。':
        'Disconnected. To connect again, open Leica FOTOS → Pairing on the camera.',
    '语言设置': 'Language preference',
    '语言已切换，但无法保存。下次打开时可能需要重新选择。':
        'The language changed, but your preference could not be saved for next time.',

    # Looks and import dialog
    '已下载的照片滤镜': 'Downloaded Looks',
    '尚未读取': 'Not loaded yet',
    '刷新': 'Refresh',
    '导入…': 'Import…',
    '删除…': 'Delete…',
    '下载照片…': 'Download photos…',
    '连接后可查看和管理相机中的照片滤镜。': 'Connect to view and manage Looks on the camera.',
    '相机中还没有下载的 Look。': 'No downloaded Looks on this camera yet.',
    '标准': 'Standard',
    '黑白': 'Monochrome',
    '正在刷新滤镜列表…': 'Refreshing Looks…',
    '选择照片滤镜': 'Select a photo Look',
    '照片滤镜': 'Photo Looks',
    'Q3 滤镜包': 'Q3 Look packages',
    '正在检查滤镜文件…': 'Checking the Look file…',
    '已检查文件，尚未写入相机。': 'File checked. Nothing has been written to the camera.',
    '从相机删除滤镜': 'Delete Look from camera',
    '滤镜操作未确认': 'Look change not confirmed',
    '导入照片滤镜 · Q3 Looks': 'Import a Look · Q3 Looks',
    '使用滤镜包中的 LUT': 'Use the LUT in the Look package',
    '机身显示名称': 'Name on camera',
    '图标短字': 'Icon label',
    '1–4 位英文字母或数字': '1–4 letters (A–Z) or digits',
    '保留滤镜包原图标': 'Keep the original icon',
    '机身菜单图标': 'Camera menu icon',
    '取消': 'Cancel',
    '名称须为 1–64 位英文字母、数字、空格、短横线或下划线。':
        'Use 1–64 characters: A–Z, a–z, digits, spaces, hyphens or underscores.',
    '占用 1 个位置，不覆盖或启用其他滤镜。': 'Uses one slot. Other Looks will not be overwritten or activated.',

    # Photo browser
    '下载照片 · Q3 Looks': 'Download photos · Q3 Looks',
    '相机照片': 'Camera photos',
    '全部': 'All',
    '格式': 'Format',
    '全选': 'Select all',
    '下载所选…': 'Download selected…',
    '按 Ctrl 或 Shift 多选 · 同名文件自动编号，不覆盖':
        'Ctrl/Shift: multi-select · Duplicates are numbered, not replaced',
    '文件名': 'File name',
    '拍摄时间': 'Date taken',
    '大小': 'Size',
    '正在读取相机照片…': 'Reading photos from the camera…',
    '正在取消，已下载的文件将保留…': 'Canceling… Files already saved will be kept.',
}
