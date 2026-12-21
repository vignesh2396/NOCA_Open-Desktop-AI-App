# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Open Desktop AI host sidecar (onedir).

Build with scripts/build_sidecar.py; onedir is preferred over onefile for
faster startup and fewer antivirus false positives.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is injected (packaging/)

datas, binaries, hiddenimports = [], [], []
for package in ("uvicorn", "mcp", "rfc3987_syntax"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

hiddenimports += [
    # Dynamically referenced by uvicorn at runtime.
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    # Lazily imported by the sidecar `mcp` subcommand.
    "open_desktop_ai.runtimes.mcp_server",
    # Optional native backends loaded from inside functions.
    "win32com.client",
    "pythoncom",
    "win32timezone",
    "sounddevice",
]

a = Analysis(  # noqa: F821 - injected by PyInstaller
    [str(ROOT / "src" / "open_desktop_ai" / "host" / "sidecar.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "matplotlib", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="oda-host",
    debug=False,
    strip=False,
    upx=False,
    console=True,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="oda-host",
)
