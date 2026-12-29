import re
import runpy
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

project = Path(SPECPATH)
release = runpy.run_path(str(project / "src" / "nonius" / "__init__.py"))["__version__"]
brand = runpy.run_path(str(project / "src" / "nonius" / "brand.py"))
version_match = re.match(r"^(\d+)\.(\d+)\.(\d+)", release)
if not version_match:
    raise ValueError(f"Unsupported Nonius version format: {release!r}")
version_tuple = tuple(int(part) for part in version_match.groups()) + (0,)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=version_tuple,
        prodvers=version_tuple,
        mask=0x3F,
        flags=0,
        OS=0x40004,
        fileType=1,
        subtype=0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    "040904B0",
                    [
                        StringStruct("CompanyName", brand["AUTHOR_NAME"]),
                        StringStruct(
                            "FileDescription",
                            "Nonius - AIDA64 hardware companion and local power diary",
                        ),
                        StringStruct("FileVersion", release),
                        StringStruct("InternalName", "Nonius"),
                        StringStruct("OriginalFilename", "Nonius.exe"),
                        StringStruct("ProductName", "Nonius"),
                        StringStruct("ProductVersion", release),
                        StringStruct("Comments", f"Contact: {brand['CONTACT_EMAIL']}"),
                    ],
                ),
            ]
        ),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

a = Analysis(
    [str(project / "src" / "nonius" / "__main__.py")],
    pathex=[str(project / "src")],
    binaries=[],
    datas=[(str(project / "assets" / "fonts"), "assets/fonts")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Nonius",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(project / "assets" / "nonius.ico"),
    version=version_info,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Nonius")
