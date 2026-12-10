"""Command line interface."""

from __future__ import annotations

import argparse
import pathlib
import sys
import time

from . import __version__, backup as backup_mod, pipeline, sources


def _out_default() -> pathlib.Path:
    return pathlib.Path.cwd() / f"discord-recovery-{time.strftime('%Y%m%d-%H%M%S')}"


def _inputs(paths: list[str], say, include_browsers: bool = False) -> list[pathlib.Path]:
    if paths:
        return [pathlib.Path(p) for p in paths]
    found = sources.discover()
    clients = [c for c in found if "(browser)" not in c.label]
    if clients and not include_browsers:
        found = clients
    if not found:
        say("No Discord folders found in the usual places. Pass the folder or zip with your data as an argument.")
        return []
    say("Using what was found on this computer:")
    result: list[pathlib.Path] = []
    for cand in found:
        say(f"  {cand.display}")
        result.extend(cand.roots)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discord-data-recovery",
        description="Recover servers, group DMs, friend IDs, images and cached messages from leftover Discord files.",
        epilog="Run with no arguments to open the window.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("gui", help="open the graphical window")
    sub.add_parser("scan", help="list Discord folders found on this computer")

    rec = sub.add_parser("recover", help="recover data and write a report folder")
    rec.add_argument("paths", nargs="*", help="Discord folder(s), browser profile(s), zip/7z archives or loose files. "
                                              "Leave empty to use what is found on this computer.")
    rec.add_argument("-o", "--output", type=pathlib.Path, help="output folder (default: ./discord-recovery-<time>)")
    rec.add_argument("--exclude-account", action="append", default=[], metavar="ID",
                     help="skip per-account data of this account ID (repeatable)")
    rec.add_argument("--no-images", action="store_true", help="do not save images")
    rec.add_argument("--all-images", action="store_true", help="also save emojis, stickers, role icons, embeds, guild tags")
    rec.add_argument("--no-messages", action="store_true", help="do not write cached message transcripts")
    rec.add_argument("--keep-temp", action="store_true", help="keep the temporary working copy")
    rec.add_argument("--include-browsers", action="store_true",
                     help="with no paths given: also scan browser profiles, not only Discord clients")

    bak = sub.add_parser("backup", help="copy the raw files somewhere safe (do this before using Discord again)")
    bak.add_argument("paths", nargs="*", help="folders to copy from (default: what is found on this computer)")
    bak.add_argument("-o", "--output", type=pathlib.Path, default=pathlib.Path.cwd(), help="folder to put the backup in")
    bak.add_argument("--no-zip", action="store_true", help="leave the backup as a folder instead of a zip")
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.stdout is None:  # windowed executables have no console
        sys.stdout = sys.stderr = open("nul" if sys.platform.startswith("win") else "/dev/null", "w")
    for stream in (sys.stdout, sys.stderr):
        # Paths and names are often not ASCII; a redirected Windows console is cp1252 and
        # would raise UnicodeEncodeError on the first such path.
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    args = build_parser().parse_args(argv)

    def say(msg: str) -> None:
        print(msg, flush=True)

    if args.command == "scan":
        found = sources.discover()
        if not found:
            say("Nothing found in the usual places.")
        for cand in found:
            say(cand.display)
        return 0

    if args.command == "recover":
        inputs = _inputs(args.paths, say, args.include_browsers)
        if not inputs:
            return 2
        options = pipeline.Options(
            images=not args.no_images, all_images=args.all_images, messages=not args.no_messages,
            exclude_accounts=set(args.exclude_account), keep_temp=args.keep_temp)
        out = args.output or _out_default()
        summary = pipeline.run(inputs, out, options, say)
        if summary.nothing_found:
            for w in summary.warnings:
                say(w)
            return 1
        say("")
        for key, value in summary.counts.items():
            say(f"{key:28} {value}")
        for w in summary.warnings:
            say(f"note: {w}")
        say(f"\nOpen {summary.outdir / 'report.html'} in your browser.")
        return 0

    if args.command == "backup":
        inputs = _inputs(args.paths, say)
        if not inputs:
            return 2
        result, skipped = backup_mod.backup(inputs, args.output, make_zip=not args.no_zip, say=say)
        for item in skipped:
            say(f"could not copy: {item}")
        if result is None:
            say("Nothing was copied: no Discord data was found in what you gave. If Discord is running, "
                "close it completely (also from the tray) and try again.")
            return 1
        say(f"Backup written to {result}")
        say("It contains your login token. Keep it private and do not share it.")
        return 0

    # no sub-command, or "gui"
    from . import gui
    return gui.main()
