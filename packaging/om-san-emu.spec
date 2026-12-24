# PyInstaller recipe for a single-file program. From the main folder:  pyinstaller packaging/om-san-emu.spec
import glob
import importlib.util
import os
from PyInstaller.utils.hooks import collect_submodules

top = os.path.dirname(SPECPATH)
lib = os.path.join(os.path.dirname(importlib.util.find_spec("unicorn").origin), "lib")
emulator = [f for f in glob.glob(os.path.join(lib, "*")) if f.endswith((".dll", ".dylib")) or ".so" in f]
assert emulator, "the Unicorn library was not found"

a = Analysis(
    [os.path.join(top, "camera_gui.py")],
    pathex=[top],
    binaries=[(f, "unicorn/lib") for f in emulator],
    datas=[(os.path.join(SPECPATH, "icon.png"), "packaging"), (os.path.join(top, "LICENSE"), ".")],
    hiddenimports=["san_probe", "PIL._tkinter_finder"] + collect_submodules("unicorn"),
    excludes=["numpy", "capstone", "setuptools", "pkg_resources"],
)
exe = EXE(
    PYZ(a.pure), a.scripts, a.binaries, a.datas,
    name="om-san-emu",
    icon=os.path.join(SPECPATH, "icon.ico"),
    console=False,
    upx=False,
)
