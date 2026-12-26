# PyInstaller recipe for a single-file program. From the main folder:  pyinstaller packaging/om-san-emu.spec
import glob
import importlib.util
import os
from PyInstaller.utils.hooks import collect_submodules

top = os.path.dirname(SPECPATH)
lib = os.path.join(os.path.dirname(importlib.util.find_spec("unicorn").origin), "lib")
emulator = [f for f in glob.glob(os.path.join(lib, "*")) if f.endswith((".dll", ".dylib")) or ".so" in f]
assert emulator, "the Unicorn library was not found"

# FFmpeg comes in only when asked for, even if it is installed: OM_SAN_EMU_MOVIES=1 (build_exe.bat asks)
movies = os.environ.get("OM_SAN_EMU_MOVIES") == "1"
assert not movies or importlib.util.find_spec("av"), "for movies:  pip install -r requirements-movies.txt"

a = Analysis(
    [os.path.join(top, "emu", "camera_gui.py")],
    pathex=[os.path.join(top, "emu")],
    binaries=[(f, "unicorn/lib") for f in emulator],
    datas=[(os.path.join(SPECPATH, "icon.png"), "packaging"), (os.path.join(top, "emu", "scenes", "bird.png"), "emu/scenes"), (os.path.join(top, "LICENSE"), ".")],
    hiddenimports=["san_controls", "san_models", "san_patch", "san_probe", "xz2_card", "xz2_image", "xz2_movie", "xz2_sound", "xz2_stabiliser", "PIL._tkinter_finder"] + collect_submodules("unicorn") + (collect_submodules("av") if movies else []),
    excludes=["capstone", "setuptools", "pkg_resources"] + ([] if movies else ["av"]),
)
exe = EXE(
    PYZ(a.pure), a.scripts, a.binaries, a.datas,
    name="om-san-emu",
    icon=os.path.join(SPECPATH, "icon.ico"),
    console=False,
    upx=False,
)

if os.name == "nt":
    # PyInstaller's launcher asks Windows for Control Flow Guard, which ends any program that jumps into code it made
    # itself. Unicorn works that way (0xC0000409 at the first instruction), so this program must go without, as Python does.
    import pefile
    with pefile.PE(exe.name, fast_load=True) as pe:
        pe.OPTIONAL_HEADER.DllCharacteristics &= ~0x4000    # IMAGE_DLLCHARACTERISTICS_GUARD_CF
        flags, at = pe.OPTIONAL_HEADER.DllCharacteristics, pe.OPTIONAL_HEADER.get_field_absolute_offset("DllCharacteristics")
        at_sum = pe.OPTIONAL_HEADER.get_field_absolute_offset("CheckSum")
        total = pe.generate_checksum()
    with open(exe.name, "r+b") as f:
        for where, value, size in ((at, flags, 2), (at_sum, total, 4)):
            f.seek(where)
            f.write(value.to_bytes(size, "little"))
