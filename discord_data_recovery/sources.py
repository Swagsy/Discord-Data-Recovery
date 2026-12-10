"""Finding Discord data on disk and turning arbitrary input into something readable.

Inputs can be a Discord profile folder, a browser profile, any folder that holds some
of those files, a zip/7z/tar archive, or a pile of loose LevelDB files. Everything is
analysed into a ``Layout``: which folders are IndexedDB stores, which are Local Storage
stores, and which are HTTP caches.

Nothing here modifies the original files. LevelDB data is copied to a temporary folder
first (Discord locks and rewrites these files while it runs), the cache is read in place.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass, field

from . import browser_history, datapackage
from .util import ProgressFn, _noop

DATA_FILE = re.compile(r"^\d{6}\.(ldb|log|sst)$", re.IGNORECASE)
SKIP_DIRS = {
    "node_modules", "extensions", "code cache", "gpucache", "dawncache", "grshadercache",
    "shadercache", "service worker", "blob_storage", "crashpad", "webrtc_event_logs",
}
MAX_DEPTH = 8


# ---------------------------------------------------------------------------
# Discovery of installed clients
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    label: str
    roots: list[pathlib.Path]

    @property
    def display(self) -> str:
        return f"{self.label}  ({', '.join(str(r) for r in self.roots)})"


_DISCORD_FOLDERS = ["discord", "discordcanary", "discordptb", "discorddevelopment"]
_MOD_FOLDERS = ["vesktop", "equibop", "legcord", "ArmCord"]
_NICE = {
    "discord": "Discord", "discordcanary": "Discord Canary", "discordptb": "Discord PTB",
    "discorddevelopment": "Discord Development", "vesktop": "Vesktop", "equibop": "Equibop",
    "legcord": "Legcord", "ArmCord": "ArmCord",
}


def _has_content(root: pathlib.Path) -> bool:
    try:
        return root.is_dir() and any(root.iterdir())
    except OSError:
        return False


def discover(home: pathlib.Path | None = None, env: dict | None = None) -> list[Candidate]:
    """Look in the usual places for Discord clients and Chromium based browsers."""
    env = dict(os.environ if env is None else env)
    home = pathlib.Path(home) if home else pathlib.Path.home()
    found: list[Candidate] = []

    def add(label: str, *roots: pathlib.Path) -> None:
        roots_ok = [r for r in roots if _has_content(r)]
        if roots_ok:
            found.append(Candidate(label, roots_ok))

    if sys.platform.startswith("win"):
        appdata = pathlib.Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        local = pathlib.Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        for name in _DISCORD_FOLDERS + _MOD_FOLDERS:
            add(_NICE.get(name, name), appdata / name)
        browsers = {
            "Chrome": local / "Google" / "Chrome" / "User Data",
            "Edge": local / "Microsoft" / "Edge" / "User Data",
            "Brave": local / "BraveSoftware" / "Brave-Browser" / "User Data",
            "Chromium": local / "Chromium" / "User Data",
            "Vivaldi": local / "Vivaldi" / "User Data",
            "Opera": appdata / "Opera Software" / "Opera Stable",
            "Opera GX": appdata / "Opera Software" / "Opera GX Stable",
        }
        for name, root in browsers.items():
            add(f"{name} (browser)", root)
        add("Firefox (browser)", appdata / "Mozilla" / "Firefox" / "Profiles")
    elif sys.platform == "darwin":
        support = home / "Library" / "Application Support"
        caches = home / "Library" / "Caches"
        for name in _DISCORD_FOLDERS + _MOD_FOLDERS:
            add(_NICE.get(name, name), support / name)
        for name, sub in {
            "Chrome": "Google/Chrome", "Edge": "Microsoft Edge", "Brave": "BraveSoftware/Brave-Browser",
            "Chromium": "Chromium", "Vivaldi": "Vivaldi",
        }.items():
            add(f"{name} (browser)", support / sub, caches / sub)
        add("Firefox (browser)", support / "Firefox" / "Profiles")
    else:
        config = pathlib.Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        cache = pathlib.Path(env.get("XDG_CACHE_HOME") or home / ".cache")
        for name in _DISCORD_FOLDERS + _MOD_FOLDERS:
            add(_NICE.get(name, name), config / name)
        add("Discord (Flatpak)", home / ".var/app/com.discordapp.Discord/config/discord")
        add("Vesktop (Flatpak)", home / ".var/app/dev.vencord.Vesktop/config/vesktop")
        add("Discord (Snap)", home / "snap/discord/current/.config/discord")
        for name, sub in {
            "Chrome": "google-chrome", "Chromium": "chromium", "Edge": "microsoft-edge",
            "Brave": "BraveSoftware/Brave-Browser", "Vivaldi": "vivaldi", "Opera": "opera",
        }.items():
            add(f"{name} (browser)", config / sub, cache / sub)
        add("Firefox (browser)", home / ".mozilla" / "firefox", home / "snap/firefox/common/.mozilla/firefox",
            home / ".var/app/org.mozilla.firefox/.mozilla/firefox")
    return found


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------

ARCHIVE_SUFFIXES = (".zip", ".7z", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")


def is_archive(path: pathlib.Path) -> bool:
    return path.is_file() and path.name.lower().endswith(ARCHIVE_SUFFIXES)


def _inside(base: pathlib.Path, target: pathlib.Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def extract_archive(archive: pathlib.Path, dest: pathlib.Path) -> list[str]:
    """Extract a zip, 7z or tar archive into ``dest``. Entries that would escape it are skipped."""
    warnings: list[str] = []
    dest.mkdir(parents=True, exist_ok=True)
    name = archive.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if not _inside(dest, dest / info.filename):
                    warnings.append(f"skipped unsafe path in {archive.name}: {info.filename}")
                    continue
                zf.extract(info, dest)
    elif name.endswith(".7z"):
        try:
            import py7zr
        except ImportError as exc:  # pragma: no cover - py7zr is a hard dependency
            raise RuntimeError("py7zr is required to read .7z archives") from exc
        with py7zr.SevenZipFile(archive) as zf:
            names = [n for n in zf.getnames() if _inside(dest, dest / n)]
            skipped = len(zf.getnames()) - len(names)
            if skipped:
                warnings.append(f"skipped {skipped} unsafe paths in {archive.name}")
            zf.extract(path=dest, targets=names)
    else:
        with tarfile.open(archive) as tf:
            members = [m for m in tf.getmembers() if _inside(dest, dest / m.name) and (m.isfile() or m.isdir())]
            tf.extractall(dest, members=members)  # noqa: S202 - members are path-checked above
    return warnings


# ---------------------------------------------------------------------------
# Layout analysis
# ---------------------------------------------------------------------------

@dataclass
class Layout:
    idb: list[pathlib.Path] = field(default_factory=list)      # IndexedDB LevelDB folders
    ls: list[pathlib.Path] = field(default_factory=list)       # Local Storage LevelDB folders
    cache: list[pathlib.Path] = field(default_factory=list)    # Chromium HTTP cache folders
    history: list[pathlib.Path] = field(default_factory=list)  # copies of browser history databases
    packages: list[pathlib.Path] = field(default_factory=list)  # Discord data export folders
    notes: list[str] = field(default_factory=list)

    def merge(self, other: "Layout") -> None:
        for mine, theirs in ((self.idb, other.idb), (self.ls, other.ls), (self.cache, other.cache),
                             (self.history, other.history), (self.packages, other.packages)):
            for p in theirs:
                if p not in mine:
                    mine.append(p)
        self.notes.extend(other.notes)

    @property
    def empty(self) -> bool:
        return not (self.idb or self.ls or self.cache or self.history or self.packages)


def _looks_like_cache(files: list[str], subdirs: list[str]) -> bool:
    names = set(files)
    if "index-dir" in subdirs:
        return True
    if "index" in names and names & {"data_0", "data_1", "data_2", "data_3"}:
        return True
    if any(re.fullmatch(r"[0-9a-f]{16}_0", f) for f in files[:400]):
        return True
    return len({"data_0", "data_1", "data_2", "data_3"} & names) >= 2


def sniff_leveldb_file(path: pathlib.Path) -> str:
    """Decide whether a loose ``.ldb``/``.log`` file belongs to IndexedDB, Local Storage or neither."""
    from ccl_chromium_reader.storage_formats import ccl_leveldb as leveldb

    votes = {"idb": 0, "ls": 0}
    reader = None
    try:
        reader = leveldb.LogFile(path) if path.suffix.lower() == ".log" else leveldb.LdbFile(path)
        for i, record in enumerate(reader):
            key = record.user_key
            if key[:1] == b"\x00":
                votes["idb"] += 1
            elif (key[:1] == b"_" and b"\x00" in key[:300]) or key.startswith((b"META:", b"METAACCESS:", b"VERSION")):
                votes["ls"] += 1
            if i > 3000:
                break
    except Exception:  # noqa: BLE001 - unreadable file, treat as unknown
        pass
    finally:
        if reader is not None:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass
    if votes["idb"] == votes["ls"] == 0:
        return "unknown"
    return "idb" if votes["idb"] >= votes["ls"] else "ls"


def copy_files(files: list[pathlib.Path], dest: pathlib.Path, warnings: list[str]) -> int:
    """Copy files into ``dest`` one by one; unreadable ones become warnings instead of errors."""
    dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for f in files:
        try:
            shutil.copyfile(f, dest / f.name)
            copied += 1
        except OSError as exc:
            warnings.append(
                f"could not read {f} ({exc.strerror or exc}). If Discord is running, close it "
                "completely (also from the tray) and run again."
            )
    return copied


def analyze(root: pathlib.Path, workdir: pathlib.Path, say: ProgressFn = _noop) -> Layout:
    """Work out what is inside ``root`` and stage LevelDB data in ``workdir``."""
    root = pathlib.Path(root)
    layout = Layout()
    stage = workdir / "leveldb"
    loose: list[list[pathlib.Path]] = []

    def unique_dir(parent: pathlib.Path, prefix: str) -> pathlib.Path:
        # analyze() runs once per input with the same workdir, so names must be unique
        # across calls, or a second input would overwrite the first one's staged files.
        parent.mkdir(parents=True, exist_ok=True)
        return pathlib.Path(tempfile.mkdtemp(prefix=prefix, dir=parent))

    def stage_dir(kind: str, files: list[pathlib.Path]) -> pathlib.Path | None:
        dest = unique_dir(stage, f"{kind}_")
        if copy_files(files, dest, layout.notes) == 0:
            return None
        return dest

    if root.is_file():
        walk_items = [(str(root.parent), [], [root.name])]
        base_depth = len(root.parent.parts)
    else:
        walk_items = os.walk(root, followlinks=False)
        base_depth = len(root.parts)

    for dirpath, dirnames, filenames in walk_items:
        here = pathlib.Path(dirpath)
        depth = len(here.parts) - base_depth
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS] if depth < MAX_DEPTH else []
        data_files = sorted(here / f for f in filenames if DATA_FILE.match(f))
        lname = here.name.lower()

        if lname.endswith(".indexeddb.leveldb"):
            dirnames[:] = []
            if "discord" in lname and data_files:
                staged = stage_dir("idb", data_files)
                if staged:
                    layout.idb.append(staged)
            continue
        if lname == "leveldb" and here.parent.name.lower() == "local storage":
            dirnames[:] = []
            if data_files:
                staged = stage_dir("ls", data_files)
                if staged:
                    layout.ls.append(staged)
            continue
        if datapackage.is_package_root(list(filenames), list(dirnames)) and (
                datapackage.child(datapackage.child(here, "messages"), "index.json").is_file()
                or datapackage.child(datapackage.child(here, "servers"), "index.json").is_file()):
            layout.packages.append(here)
            dirnames[:] = []
            continue
        for fname in filenames:
            if fname in ("History", "places.sqlite") and browser_history.is_sqlite(here / fname):
                dest = unique_dir(workdir / "history", "h_")
                wal = here / f"{fname}-wal"
                if copy_files([here / fname] + ([wal] if wal.exists() else []), dest, layout.notes):
                    layout.history.append(dest / fname)
        if _looks_like_cache(list(filenames), list(dirnames)):
            layout.cache.append(here)
            dirnames[:] = []
            continue
        if data_files:
            loose.append(data_files)

    # Loose LevelDB files whose folder tells us nothing: decide per file.
    for files in loose:
        by_kind: dict[str, list[pathlib.Path]] = {"idb": [], "ls": []}
        for f in files:
            kind = sniff_leveldb_file(f)
            if kind in by_kind:
                by_kind[kind].append(f)
        for kind, group in by_kind.items():
            if group:
                staged = stage_dir(kind, group)
                if staged:
                    (layout.idb if kind == "idb" else layout.ls).append(staged)
                    say(f"  sorted {len(group)} loose file(s) as {'IndexedDB' if kind == 'idb' else 'Local Storage'}")
    return layout


def prepare_inputs(inputs: list[pathlib.Path], workdir: pathlib.Path, say: ProgressFn = _noop) -> Layout:
    """Analyse every input path (folder, file, archive) and combine the results."""
    total = Layout()
    for i, item in enumerate(inputs, 1):
        item = pathlib.Path(item).expanduser()
        if not item.exists():
            total.notes.append(f"not found: {item}")
            continue
        say(f"Reading {item}")
        target = item
        if is_archive(item):
            extracted = workdir / "archives" / f"{i:02d}_{item.stem}"
            say(f"  unpacking {item.name} ...")
            try:
                total.notes.extend(extract_archive(item, extracted))
            except Exception as exc:  # noqa: BLE001
                total.notes.append(f"could not unpack {item.name}: {exc}")
                continue
            target = extracted
        total.merge(analyze(target, workdir, say))
    return total


def make_workdir() -> pathlib.Path:
    return pathlib.Path(tempfile.mkdtemp(prefix="ddr_"))
