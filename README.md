# Q3 Looks

A bilingual Windows desktop app for managing downloadable photo Looks and copying original JPG/DNG files from a **Leica Q3 43**. This is an independent, experimental project, not an official Leica application. It targets firmware **5.0.0** on Windows 11 x64. Other cameras and firmware versions are not supported.

适用于 **Leica Q3 43（固件 5.0.0）** 的非官方 Windows 桌面工具。管理可下载的照片滤镜，或从存储卡复制 JPG / DNG 原片。右上角的 **English / 中文** 可随时切换界面语言。

## Connect / 连接

1. Enable Bluetooth LE and Wi-Fi on the PC. On the camera, open **Leica FOTOS → Pairing**.
2. Click **Re-pair & connect** and confirm the prompts for this PC on the camera. Cancel if the camera asks to replace another device.
3. When the list appears, manage Looks or select **Download photos…**. Disconnect when finished.

> **Each new connection removes the matching Bluetooth pairing on this PC and pairs again.** The app joins the camera hotspot using a temporary Wi-Fi profile. Internet access may pause. If already on Wi-Fi, save that network in Windows first so the app can try to restore it when the session ends.

电脑开启蓝牙和 Wi-Fi，机身打开 **Leica FOTOS → 配对**，点击 **重新配对并连接**，在机身上确认本机的配对和授权。若提示替换其他设备，请取消。每次新连接都会移除此电脑上对应的旧蓝牙配对并重新配对。程序自动临时接入相机热点，不需要互联网，传输期间电脑可能暂时断网。若电脑已联网，请先在 Windows 中保存原 Wi-Fi，以便断开后尝试恢复。

## Features / 功能

- **Looks** — Import a 3D `.cube` (0–1 domain) or a compatible `.q3look` / `.bin` photo Look package. Preview the icon and customize its label. CUBE grids are resampled to 17³ if needed. Only downloadable Looks can be removed. Keep your original file: deletion cannot be undone.
- **Photos** — Filter by JPG or DNG, select one or more files, then choose a destination folder. Existing files are not overwritten. Canceling keeps completed downloads. Files on the card are not deleted.
- **滤镜** — 支持导入 3D `.cube` 和兼容的照片滤镜包，预览或修改图标短字。内置风格不可删除。删除下载滤镜无法撤销，请先保留源文件。
- **照片** — 支持按格式筛选和多选下载，不转码、不删除卡内文件。同名文件自动编号，取消时保留已完整下载的文件。

## Run from source / 从源码运行

Install 64-bit CPython 3.13 with Tcl/Tk and the Python launcher. In PowerShell, from the repository root:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe q3fw\q3_looks.py
```

## Build / 打包

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm q3fw\Q3Looks.spec
```

The output is `dist\Q3Looks.exe`. The program uses the Windows Bluetooth and Wi-Fi APIs directly. No Android device, virtual machine, or firmware update is needed.

生成文件为 `dist\Q3Looks.exe`。运行无需虚拟机，也不需要修改相机固件。Windows 若阻止 Wi-Fi 扫描，请检查系统的定位权限。

## Local data / 本地数据

The app keeps the camera registration and UI language in `%LOCALAPPDATA%\Q3Looks\`. The hotspot password is not written to the registration file. Photos are saved in the folder you select. Do not share your registration file, private photos or network logs in bug reports.

## License / 许可证

Q3 Looks uses the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) for its original code, documentation and LUTs in [Looks](Looks/). Section 2 excludes Anthropic, PBC and the other parties it defines. Everyone else may use, modify, redistribute and sell the work under the license terms. Third-party components retain their own licenses.

Q3 Looks 的原创代码、文档及 [Looks](Looks/) 中的原创滤镜采用 [MITNC-1.0（MIT + NO CLAUDE）](LICENSE)。第 2 条排除 Anthropic, PBC 及该条定义的其他相关方。其他用户可按协议使用、修改、再分发和商用。第三方组件沿用各自的许可证。
