# PyInstaller spec — run via:  scripts/build_windows.ps1

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None
root = Path(SPECPATH)

datas = [
    (".env.build", "."),
    ("logo.png", "."),
    ("logo_blue.png", "."),
    ("tahmeed/assets/update_public_keys.json", "tahmeed/assets"),
    ("tahmeed/assets/app.ico", "tahmeed/assets"),
    ("tahmeed/assets/app_icon.png", "tahmeed/assets"),
    ("tahmeed/assets/splash_mark.png", "tahmeed/assets"),
    ("tahmeed/assets/horse_mark.png", "tahmeed/assets"),
    ("tahmeed/assets/logo_blue.png", "tahmeed/assets"),
    ("tahmeed/assets/tungstack-logo-light-bg.svg", "tahmeed/assets"),
    ("tahmeed/assets/tungstack-logo-dark-bg.svg", "tahmeed/assets"),
    (
        "tahmeed/assets/mapping_packs/expense_automation.tmpack.json",
        "tahmeed/assets/mapping_packs",
    ),
]
datas += collect_data_files("qtawesome")

hiddenimports = (
    collect_submodules("motor")
    + collect_submodules("pymongo")
    + collect_submodules("httpx")
    + [
    "qasync",
    "openpyxl",
    "pyqtgraph",
    "qtawesome",
    "qtawesome.iconic_font",
    "bson",
    "dns",
    "dns.resolver",
    "fitz",
    ]
)

a = Analysis(
    ["run.py"],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # zstandard is not an app dependency. A stray global install got bundled
    # as compiled .pyd files without its Python package (4.8.12), so
    # ``import zstandard`` succeeded but was empty and broke httpx decoding.
    excludes=["zstandard"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="meedexpe",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(root / "tahmeed" / "assets" / "app.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="meedexpe",
)
