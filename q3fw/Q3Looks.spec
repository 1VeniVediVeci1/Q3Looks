# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = ['bleak.backends.winrt.scanner', 'bleak.backends.winrt.client']
hiddenimports += collect_submodules('winrt')

a = Analysis(
    [str(Path(SPECPATH) / 'q3_looks.py')],
    datas=[(str(Path(SPECPATH).parent / 'LICENSE'), '.')],
    hiddenimports=hiddenimports,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='Q3Looks',
    console=False,
    upx=True,
)
