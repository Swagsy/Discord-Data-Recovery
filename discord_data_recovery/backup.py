"""Copy the raw files the recovery reads, so they can be kept safe before anything else touches them.

Discord (and any other Chromium app) overwrites its cache and Local Storage whenever it runs, and
LevelDB compaction throws old records away. Making a copy first means a recovery attempt can be
repeated later. The copy contains your login token (it is in Local Storage), so keep it private.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import time

from . import datapackage, sources
from .util import ProgressFn, _noop


def _raw_dirs(root: pathlib.Path) -> tuple[list[pathlib.Path], list[pathlib.Path]]:
    """Folders to copy whole, and single files (browser history databases) to copy on their own."""
    found: list[pathlib.Path] = []
    files: list[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = pathlib.Path(dirpath)
        lname = here.name.lower()
        depth = len(here.relative_to(root).parts)
        dirnames[:] = [d for d in dirnames if d.lower() not in sources.SKIP_DIRS] if depth < sources.MAX_DEPTH else []
        for fname in filenames:
            if fname in ("History", "places.sqlite") or fname in ("History-wal", "places.sqlite-wal"):
                files.append(here / fname)
        if lname.endswith(".indexeddb.leveldb"):
            if "discord" in lname:      # a browser keeps one per website; only Discord's matter
                found.append(here)
            dirnames[:] = []
        elif datapackage.is_package_root(list(filenames), list(dirnames)) and (
                datapackage.child(datapackage.child(here, "messages"), "index.json").is_file()
                or datapackage.child(datapackage.child(here, "servers"), "index.json").is_file()):
            found.append(here)          # an official Discord data export
            dirnames[:] = []
        elif lname == "leveldb" and here.parent.name.lower() == "local storage":
            found.append(here)
            dirnames[:] = []
        elif sources._looks_like_cache(list(filenames), list(dirnames)):
            found.append(here)
            dirnames[:] = []
        elif any(sources.DATA_FILE.match(f) for f in filenames):
            found.append(here)
    return found, files


def _copy(src: pathlib.Path, dst: pathlib.Path, skipped: list[str]) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        if entry.name.upper() == "LOCK":
            continue
        try:
            if entry.is_dir():
                _copy(entry, dst / entry.name, skipped)
            else:
                shutil.copyfile(entry, dst / entry.name)
        except OSError as exc:
            skipped.append(f"{entry} ({exc.strerror or exc})")


def backup(inputs: list[pathlib.Path], dest_dir: pathlib.Path, make_zip: bool = True,
           say: ProgressFn = _noop) -> tuple[pathlib.Path | None, list[str]]:
    """Copy the relevant folders of every input into ``dest_dir`` and optionally zip the result.

    Returns ``(None, skipped)`` when nothing at all could be copied.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = pathlib.Path(dest_dir) / f"discord-raw-backup-{stamp}"
    skipped: list[str] = []
    for i, item in enumerate(inputs, 1):
        item = pathlib.Path(item).expanduser()
        if not item.exists():
            skipped.append(f"{item} (not found)")
            continue
        base = target / f"{i:02d}_{sources_safe(item)}"
        if item.is_file():
            base.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(item, base / item.name)
            except OSError as exc:
                skipped.append(f"{item} ({exc.strerror or exc})")
            continue
        folders, files = _raw_dirs(item)
        for folder in folders:
            rel = folder.relative_to(item) if folder != item else pathlib.Path(".")
            say(f"  copying {folder}")
            _copy(folder, base / rel, skipped)
        for f in files:
            dest = base / f.relative_to(item)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, dest)
            except OSError as exc:
                skipped.append(f"{f} ({exc.strerror or exc})")
    if not target.exists() or not any(p.is_file() for p in target.rglob("*")):
        shutil.rmtree(target, ignore_errors=True)
        return None, skipped
    result = target
    if make_zip:
        say("  zipping ...")
        result = pathlib.Path(shutil.make_archive(str(target), "zip", root_dir=target))
        shutil.rmtree(target, ignore_errors=True)
    return result, skipped


def sources_safe(path: pathlib.Path) -> str:
    from .util import safe_name
    return safe_name(path.name or "root", 40)
