# PyInstaller spec. Build with:  pyinstaller packaging/discord-data-recovery.spec
#
# Windows: two executables
#   Discord-Data-Recovery.exe      window (no console), also accepts the same arguments as the CLI
#   Discord-Data-Recovery-CLI.exe  console program for terminals and scripts
# Linux / macOS: one executable, discord-data-recovery (opens the window when run without arguments)
import pathlib
import sys

from PyInstaller.utils.hooks import collect_submodules

root = pathlib.Path(SPECPATH).parent
vendor = root / "discord_data_recovery" / "_vendor"
sys.path.insert(0, str(vendor))

hidden = (
    collect_submodules("ccl_chromium_reader")
    + collect_submodules("ccl_simplesnappy")
    + collect_submodules("py7zr")
    + ["brotli", "zstandard", "tkinter", "tkinter.ttk", "tkinter.filedialog", "tkinter.messagebox"]
)
excludes = ["unittest", "pydoc", "pytest", "numpy", "matplotlib", "PIL"]
windows = sys.platform.startswith("win")
icon = str(root / "packaging" / "icon.ico") if windows else None


def build(entry, name, console):
    a = Analysis(
        [str(root / "packaging" / entry)],
        pathex=[str(root), str(vendor)],
        hiddenimports=hidden,
        excludes=excludes,
        noarchive=False,
    )
    pyz = PYZ(a.pure)
    return EXE(
        pyz, a.scripts, a.binaries, a.datas, [],
        name=name, console=console, icon=icon, upx=False, debug=False, strip=False,
    )


if windows:
    build("gui_entry.py", "Discord-Data-Recovery", console=False)
    build("cli_entry.py", "Discord-Data-Recovery-CLI", console=True)
else:
    build("cli_entry.py", "discord-data-recovery", console=True)
