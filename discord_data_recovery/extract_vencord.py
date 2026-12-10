"""Read data that Vencord plugins save in the client's IndexedDB.

Vencord keeps its settings and plugin data in the IndexedDB database ``VencordData``
(object store ``VencordStore``). The RelationshipNotifier plugin stores a snapshot of your
servers, group DMs and friends, which is the best offline record of them there is.

LevelDB keeps older versions of a value until it compacts them away, so every version is
read and the results are merged. Entries that only appear in an older snapshot are marked
``in_latest = False``: those are servers, groups or friends that were gone by the last save.
"""

from __future__ import annotations

import pathlib
import re
from typing import Any

from .util import ProgressFn, _noop, is_snowflake

RELATIONSHIP = re.compile(r"^relationship-notifier-(guilds|groups|friends)-(\d{15,20})$")
SESSIONS = re.compile(r"^BetterSessions_savedSessions_(\d{15,20})$")


def _text(value: Any) -> Any:
    """V8 one-byte strings come back from the parser as Latin-1 bytes; turn them into text."""
    if isinstance(value, bytes):
        return value.decode("latin-1")
    if isinstance(value, dict):
        return {_text(k): _text(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_text(v) for v in value]
    return value


def read_store(dirs: list[pathlib.Path], say: ProgressFn = _noop,
               problems: list[str] | None = None) -> dict[str, list[tuple[int, Any]]]:
    """All stored versions of every key, oldest first: ``{key: [(sequence_number, value), ...]}``."""
    from ccl_chromium_reader import ccl_chromium_indexeddb as idb

    versions: dict[str, list[tuple[int, Any]]] = {}
    for folder in dirs:
        try:
            db = idb.WrappedIndexDB(folder)
            store = db["VencordData"]["VencordStore"]
        except Exception as exc:  # noqa: BLE001
            say(f"  no Vencord data in {folder.name} ({type(exc).__name__})")
            continue
        count = 0
        try:
            for rec in store.iterate_records(live_only=False, bad_deserializer_data_handler=lambda *_: None):
                key = _text(rec.key.value)
                if isinstance(key, str):
                    versions.setdefault(key, []).append((rec.ldb_seq_no, _text(rec.value)))
                    count += 1
        except Exception as exc:  # noqa: BLE001
            say(f"  stopped reading {folder.name} early: {exc}")
            if problems is not None:
                problems.append(f"part of the Vencord IndexedDB data could not be read ({exc}).")
        finally:
            try:
                db.close()      # release the file handles (matters on Windows)
            except Exception:  # noqa: BLE001
                pass
        say(f"  Vencord store: {count} record versions")
    for items in versions.values():
        items.sort(key=lambda t: t[0])
    return versions


def _merge_dict_versions(items: list[tuple[int, Any]]) -> dict[str, dict]:
    """Merge dict valued snapshots keyed by ID into one dict with an ``in_latest`` flag."""
    latest_ids = set()
    merged: dict[str, dict] = {}
    for index, (_seq, value) in enumerate(items):
        if not isinstance(value, dict):
            continue
        is_last = index == len(items) - 1
        for key, entry in value.items():
            if not is_snowflake(str(key)) or not isinstance(entry, dict):
                continue
            merged[str(key)] = {**merged.get(str(key), {}), **entry}
            if is_last:
                latest_ids.add(str(key))
    for key, entry in merged.items():
        entry["in_latest"] = key in latest_ids
    return merged


def _merge_friend_versions(items: list[tuple[int, Any]]) -> dict[str, dict[str, bool]]:
    out: dict[str, dict[str, bool]] = {"friends": {}, "requests": {}}
    for kind in out:
        snapshots = [
            {str(x) for x in value.get(kind, []) or [] if is_snowflake(str(x))}
            for _seq, value in items if isinstance(value, dict)
        ]
        if not snapshots:
            continue
        latest = snapshots[-1]
        for snapshot in snapshots:
            for uid in snapshot:
                out[kind][uid] = uid in latest
    return out


def parse(versions: dict[str, list[tuple[int, Any]]]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "accounts": set(), "guilds": {}, "groups": {}, "friends": {}, "sessions": {},
        "notifications": [], "summaries": [],
    }
    for key, items in versions.items():
        m = RELATIONSHIP.match(key)
        if m:
            kind, account = m.group(1), m.group(2)
            result["accounts"].add(account)
            if kind == "friends":
                result["friends"][account] = _merge_friend_versions(items)
            else:
                result[kind][account] = _merge_dict_versions(items)
            continue
        m = SESSIONS.match(key)
        if m:
            account = m.group(1)
            result["accounts"].add(account)
            sessions: dict[str, dict] = {}
            for _seq, value in items:
                if isinstance(value, dict):
                    for sid, info in value.items():
                        if isinstance(info, dict):
                            sessions[str(sid)] = info
            result["sessions"][account] = sessions

    seen_notifications: dict[str, dict] = {}
    for _seq, value in versions.get("notification-log", []):
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    key = str(item.get("id") or f"{item.get('timestamp')}-{item.get('title')}")
                    seen_notifications[key] = item
    result["notifications"] = sorted(seen_notifications.values(), key=lambda n: n.get("timestamp") or 0)

    summaries: dict[str, dict] = {}
    for _seq, value in versions.get("summaries-data", []):
        if not isinstance(value, dict):
            continue
        for channel_id, entries in value.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict):
                    summaries[f"{channel_id}:{entry.get('id')}"] = {**entry, "channel_id": str(channel_id)}
    result["summaries"] = list(summaries.values())
    return result


def _merge_parsed(into: dict[str, Any], other: dict[str, Any]) -> None:
    """Combine the parsed results of two different IndexedDB databases."""
    into["accounts"] |= other["accounts"]
    for kind in ("guilds", "groups"):
        for account, items in other[kind].items():
            mine = into[kind].setdefault(account, {})
            for key, entry in items.items():
                if key in mine:
                    in_latest = mine[key].get("in_latest") or entry.get("in_latest")
                    mine[key] = {**entry, **mine[key], "in_latest": bool(in_latest)}
                else:
                    mine[key] = entry
    for account, rel in other["friends"].items():
        mine = into["friends"].setdefault(account, {"friends": {}, "requests": {}})
        for kind, people in rel.items():
            for uid, current in people.items():
                mine.setdefault(kind, {})[uid] = mine.get(kind, {}).get(uid, False) or current
    for account, sessions in other["sessions"].items():
        into["sessions"].setdefault(account, {}).update(sessions)
    seen = {str(n.get("id") or f"{n.get('timestamp')}-{n.get('title')}") for n in into["notifications"]}
    for n in other["notifications"]:
        key = str(n.get("id") or f"{n.get('timestamp')}-{n.get('title')}")
        if key not in seen:
            seen.add(key)
            into["notifications"].append(n)
    into["notifications"].sort(key=lambda n: n.get("timestamp") or 0)
    have = {f"{s.get('channel_id')}:{s.get('id')}" for s in into["summaries"]}
    into["summaries"] += [s for s in other["summaries"] if f"{s.get('channel_id')}:{s.get('id')}" not in have]


def read_and_parse(dirs: list[pathlib.Path], say: ProgressFn = _noop,
                   problems: list[str] | None = None) -> tuple[list[str], dict[str, Any]]:
    """Read and parse each IndexedDB database on its own, then merge the results.

    Returns ``(store_keys, parsed)``. Sequence numbers only order writes inside one LevelDB,
    so "latest snapshot" is decided per database and never across databases.
    """
    merged = parse({})
    keys: set[str] = set()
    for folder in dirs:
        versions = read_store([folder], say, problems)
        keys |= set(versions)
        _merge_parsed(merged, parse(versions))
    return sorted(keys), merged
