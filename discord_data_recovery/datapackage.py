"""Read Discord's official data export ("Request my data" in Privacy settings).

If somebody has one of those packages the server names, DM names and their own messages are all
in it. Only the pieces needed for recovery are read: ``servers/index.json``, ``messages/index.json``,
the per-channel ``channel.json`` and message files, and the account ID and name from ``account/user.json``.
Email, phone number, payment data and activity logs are not touched.
"""

from __future__ import annotations

import csv
import json
import pathlib
import sys
from typing import Any

from .util import ProgressFn, _noop, is_snowflake


def is_package_root(files: list[str], dirs: list[str]) -> bool:
    # Older exports use lower case folder names, newer ones "Messages", "Servers", "Account".
    lowered = {d.lower() for d in dirs}
    return "messages" in lowered or "servers" in lowered


def child(parent: pathlib.Path, name: str) -> pathlib.Path:
    """``parent / name``, matched case-insensitively (export folder names changed case over time)."""
    direct = parent / name
    if direct.exists():
        return direct
    try:
        for entry in parent.iterdir():
            if entry.name.lower() == name.lower():
                return entry
    except OSError:
        pass
    return direct


def _load_json(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read(roots: list[pathlib.Path], say: ProgressFn = _noop) -> dict:
    guilds: dict[str, str] = {}
    channels: dict[str, dict] = {}
    messages: list[dict] = []
    account = {"id": "", "username": ""}
    csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

    for root in roots:
        user = _load_json(child(child(root, "account"), "user.json"))
        if isinstance(user, dict) and is_snowflake(str(user.get("id"))):
            account = {"id": str(user["id"]), "username": str(user.get("username") or "")}

        index = _load_json(child(child(root, "servers"), "index.json"))
        if isinstance(index, dict):
            for gid, name in index.items():
                if is_snowflake(str(gid)) and isinstance(name, str):
                    guilds[str(gid)] = name

        messages_dir = child(root, "messages")
        msg_index = _load_json(child(messages_dir, "index.json")) or {}
        if not messages_dir.is_dir():
            continue
        for chan_dir in messages_dir.iterdir():
            if not (chan_dir.is_dir() and chan_dir.name[:1].lower() == "c"):
                continue
            meta = _load_json(child(chan_dir, "channel.json")) or {}
            cid = str(meta.get("id") or chan_dir.name[1:])
            if not is_snowflake(cid):
                continue
            name = msg_index.get(cid) if isinstance(msg_index, dict) else None
            channels[cid] = {"id": cid, "name": name or meta.get("name") or "", "type": meta.get("type"),
                             "guild_id": (meta.get("guild") or {}).get("id") if isinstance(meta.get("guild"), dict) else None}
            rows: list[dict] = []
            csv_path, json_path = child(chan_dir, "messages.csv"), child(chan_dir, "messages.json")
            try:
                if csv_path.exists():
                    with csv_path.open(encoding="utf-8", newline="") as fh:
                        rows = list(csv.DictReader(fh))
                elif json_path.exists():
                    loaded = _load_json(json_path)
                    rows = loaded if isinstance(loaded, list) else []
            except (OSError, csv.Error):
                rows = []
            for row in rows:
                mid = str(row.get("ID") or row.get("id") or "")
                if not is_snowflake(mid):
                    continue
                attachments = [p for p in str(row.get("Attachments") or "").split() if p]
                messages.append({
                    "id": mid, "channel_id": cid, "guild_id": channels[cid]["guild_id"],
                    "author_id": account["id"], "author_name": account["username"] or "you",
                    "content": str(row.get("Contents") or row.get("content") or ""),
                    "timestamp": str(row.get("Timestamp") or row.get("timestamp") or ""),
                    "edited_timestamp": None, "type": 0, "reply_to": None,
                    "attachments": [{"id": None, "filename": a.rstrip("/").split("/")[-1], "size": None,
                                     "content_type": None} for a in attachments],
                    "embed_count": 0, "mention_ids": [],
                })
    say(f"  data package: {len(guilds)} servers, {len(channels)} channels, {len(messages)} messages")
    return {"guilds": guilds, "channels": channels, "messages": messages, "account": account}
