"""Discord pages found in browser history (Chromium based browsers and Firefox).

Page titles of the Discord web app look like ``Discord | #general | Server name`` and
``Discord | @username``, so history keeps server, channel and DM names around long after
the app data is gone. Only URLs that point at Discord are read, nothing else in the history.
"""

from __future__ import annotations

import datetime as _dt
import pathlib
import re
import sqlite3

from .util import ProgressFn, _noop

DISCORD_URL = ("%discord.com/channels/%", "%discordapp.com/channels/%", "%discord.com/users/%",
               "%discord.gg/%", "%discord.com/invite/%", "%discord.com/app%")
CHANNEL_RE = re.compile(r"discord(?:app)?\.com/channels/(@me|\d{15,20})(?:/(\d{15,20}))?")
INVITE_RE = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite)/([\w-]{2,32})")
USER_RE = re.compile(r"discord\.com/users/(\d{15,20})")


def is_sqlite(path: pathlib.Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _time(value: int | None, firefox: bool) -> str:
    if not value:
        return ""
    try:
        if firefox:  # microseconds since 1970
            dt = _dt.datetime.fromtimestamp(value / 1_000_000, tz=_dt.timezone.utc)
        else:        # Chromium: microseconds since 1601-01-01
            dt = _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc) + _dt.timedelta(microseconds=value)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


def parse_title(title: str, is_dm: bool) -> tuple[str, str]:
    """Return ``(channel_or_user, server)`` taken from a Discord tab title."""
    title = re.sub(r"^\(\d+\)\s*", "", title or "").replace("●", "").strip()
    parts = [p.strip() for p in title.split("|")]
    if parts and parts[0].lower() == "discord":
        parts = parts[1:]
    parts = [p for p in parts if p and p.lower() != "discord"]
    if not parts:
        return "", ""
    if is_dm:
        return parts[0], ""
    return parts[0], parts[1] if len(parts) > 1 else ""


def read(history_files: list[pathlib.Path], say: ProgressFn = _noop) -> dict:
    """Read Discord URLs from copies of ``History`` / ``places.sqlite`` files."""
    pages: list[dict] = []
    invites: dict[str, dict] = {}
    for path in history_files:
        firefox = path.name.lower().startswith("places")
        query = (
            "SELECT url, title, visit_count, last_visit_date FROM moz_places WHERE " if firefox
            else "SELECT url, title, visit_count, last_visit_time FROM urls WHERE "
        ) + " OR ".join("url LIKE ?" for _ in DISCORD_URL)
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                rows = con.execute(query, DISCORD_URL).fetchall()
            finally:
                con.close()
        except sqlite3.Error as exc:
            say(f"  could not read browser history {path.name}: {exc}")
            continue
        say(f"  browser history: {len(rows)} Discord pages")
        for url, title, visits, last in rows:
            m = CHANNEL_RE.search(url)
            if m:
                where, channel_id = m.group(1), m.group(2)
                name, server = parse_title(title or "", where == "@me")
                pages.append({
                    "url": url.split("?")[0], "guild_id": "" if where == "@me" else where,
                    "channel_id": channel_id or "", "dm": where == "@me", "channel_name": name, "server_name": server,
                    "visits": visits or 0, "last_visit": _time(last, firefox),
                })
                continue
            m = INVITE_RE.search(url)
            if m:
                invites[m.group(1)] = {"code": m.group(1), "last_visit": _time(last, firefox), "visits": visits or 0}
    return {"pages": pages, "invites": list(invites.values())}
