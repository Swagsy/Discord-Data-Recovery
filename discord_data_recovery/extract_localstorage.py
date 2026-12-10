"""Read what the Discord web client keeps in Chromium Local Storage.

Account tokens live in this store. They are never read: keys that look sensitive are
skipped before their value is touched.
"""

from __future__ import annotations

import base64
import json
import pathlib
import re
from typing import Any

from . import protolite
from .util import ProgressFn, _noop, _SENSITIVE_KEY, is_snowflake

DISCORD_ORIGIN = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com$")

# Only keys we know how to use are kept in memory.
WANTED_KEYS = {
    "MultiAccountStore", "user_id_cache", "UserAffinitiesStoreV2", "GuildAffinitiesStore",
    "SelectedGuildStore", "SelectedChannelStore", "DraftStore", "SearchStore",
    "QuickSwitcherStore", "RecentVoiceChannelStore", "UserSettingsProtoStore-Cache",
    "GuildPowerupsStore",
}


def read_raw(dirs: list[pathlib.Path], say: ProgressFn = _noop,
             problems: list[str] | None = None) -> dict[str, list[tuple[int, str]]]:
    """Every stored version of every wanted Discord Local Storage key: ``{key: [(seq, value), ...]}``."""
    from ccl_chromium_reader import ccl_chromium_localstorage as ls

    versions: dict[str, dict[int, str]] = {}
    for folder in dirs:
        try:
            db = ls.LocalStoreDb(folder)
        except Exception as exc:  # noqa: BLE001
            say(f"  could not open Local Storage folder {folder.name}: {exc}")
            if problems is not None:
                problems.append(f"could not read a Local Storage database ({exc}).")
            continue
        try:
            # iter_all_records does not depend on the metadata records, which compaction can remove
            for rec in db.iter_all_records():
                if not DISCORD_ORIGIN.match(rec.storage_key):
                    continue
                key = rec.script_key
                if key not in WANTED_KEYS or _SENSITIVE_KEY.search(key) or rec.value is None:
                    continue
                versions.setdefault(key, {})[rec.leveldb_seq_number] = rec.value
        except Exception as exc:  # noqa: BLE001
            say(f"  Local Storage read problem in {folder.name}: {exc}")
            if problems is not None:
                problems.append(f"part of a Local Storage database could not be read ({exc}).")
        finally:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass
    return {k: sorted(v.items()) for k, v in versions.items()}


def _json(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _state(obj: Any) -> dict:
    if isinstance(obj, dict):
        inner = obj.get("_state")
        return inner if isinstance(inner, dict) else obj
    return {}


def parse_settings_proto(raw_store: str | None) -> dict:
    """Guild folders, server order and guilds with custom settings from Discord's cached user settings."""
    out = {"folders": [], "guild_positions": [], "settings_guild_ids": []}
    store = _state(_json(raw_store))
    proto_b64 = (store.get("1") or {}).get("proto") if isinstance(store.get("1"), dict) else None
    if not proto_b64:
        return out
    try:
        top = protolite.parse(base64.b64decode(proto_b64))
    except Exception:  # noqa: BLE001
        return out

    for field, wire, value in top:
        if wire != 2 or not isinstance(value, bytes):
            continue
        try:
            if field == 14:  # guild folders
                for sub_field, sub_wire, sub in protolite.parse(value):
                    if sub_field == 1 and sub_wire == 2 and isinstance(sub, bytes):
                        folder = {"id": None, "name": None, "color": None, "guild_ids": []}
                        for f, w, v in protolite.parse(sub):
                            if f == 1:
                                folder["guild_ids"].extend(str(x) for x in protolite.fixed64_values(v, w))
                            elif f == 2 and isinstance(v, bytes):
                                folder["id"] = protolite.wrapper_value(v)
                            elif f == 3 and isinstance(v, bytes):
                                name = protolite.wrapper_value(v)
                                folder["name"] = name.decode("utf-8", "replace") if isinstance(name, bytes) else None
                            elif f == 4 and isinstance(v, bytes):
                                folder["color"] = protolite.wrapper_value(v)
                        out["folders"].append(folder)
                    elif sub_field == 2:
                        out["guild_positions"].extend(str(x) for x in protolite.fixed64_values(sub, sub_wire))
            elif field == 3:  # per guild notification settings, a map keyed by guild ID
                for entry_field, entry_wire, entry in protolite.parse(value):
                    if entry_field == 1 and entry_wire == 2 and isinstance(entry, bytes):
                        for f, w, v in protolite.parse(entry):
                            if f == 1 and w == 1:
                                out["settings_guild_ids"].append(str(v))
        except Exception:  # noqa: BLE001 - a damaged section should not hide the others
            continue
    return out


def parse(raw: dict[str, str], say: ProgressFn = _noop) -> dict:
    """Turn raw Local Storage values into structured records."""
    result: dict[str, Any] = {
        "accounts": [], "last_account_id": None, "affinities": [], "guild_affinities": [],
        "guild_visits": {}, "guild_last_channel": {}, "drafts": [], "searches": [],
        "recent_channels": [], "settings": {"folders": [], "guild_positions": [], "settings_guild_ids": []},
        "powerup_guild_ids": [],
    }

    uid = _json(raw.get("user_id_cache"))
    if is_snowflake(uid):
        result["last_account_id"] = uid

    for user in _state(_json(raw.get("MultiAccountStore"))).get("users", []) or []:
        if isinstance(user, dict) and is_snowflake(user.get("id")):
            result["accounts"].append({
                "id": user["id"], "username": user.get("username"),
                "global_name": user.get("globalName") or user.get("global_name"),
                "avatar": user.get("avatar"),
            })

    aff_state = _state(_json(raw.get("UserAffinitiesStoreV2")))
    for item in aff_state.get("userAffinities", []) or []:
        if isinstance(item, dict) and is_snowflake(item.get("otherUserId")):
            result["affinities"].append({
                "user_id": item["otherUserId"], "is_friend": bool(item.get("isFriend")),
                "dm_rank": item.get("dmRank"), "dm_probability": item.get("dmProbability"),
                "server_message_rank": item.get("serverMessageRank"),
                "vc_rank": item.get("vcRank"), "communication_rank": item.get("communicationRank"),
            })
    result["affinities_fetched_ms"] = aff_state.get("lastFetched")

    g_state = _state(_json(raw.get("GuildAffinitiesStore")))
    for item in g_state.get("guildAffinities", []) or []:
        if isinstance(item, dict) and is_snowflake(item.get("guildId")):
            result["guild_affinities"].append({"guild_id": item["guildId"], "score": item.get("score"),
                                               "rank": item.get("index")})

    sel_guild = _state(_json(raw.get("SelectedGuildStore")))
    for gid, ms in (sel_guild.get("selectedGuildTimestampMillis") or {}).items():
        if is_snowflake(gid):
            result["guild_visits"][gid] = ms

    sel_chan = _json(raw.get("SelectedChannelStore"))
    if isinstance(sel_chan, dict):
        for gid, cid in (sel_chan.get("selectedChannelIds") or {}).items():
            if is_snowflake(gid) and is_snowflake(cid):
                result["guild_last_channel"][gid] = cid

    for acct, chans in _state(_json(raw.get("DraftStore"))).items():
        if not (is_snowflake(acct) and isinstance(chans, dict)):
            continue
        for channel_id, kinds in chans.items():
            if not isinstance(kinds, dict):
                continue
            for _kind, body in kinds.items():
                if isinstance(body, dict) and body.get("draft"):
                    result["drafts"].append({"account_id": acct, "channel_id": channel_id,
                                             "timestamp_ms": body.get("timestamp"), "text": body["draft"]})

    history = (_json(raw.get("SearchStore")) or {}).get("history") if isinstance(_json(raw.get("SearchStore")), dict) else None
    for scope_id, queries in (history or {}).items():
        for q in queries if isinstance(queries, list) else []:
            if isinstance(q, str):
                result["searches"].append({"scope_id": scope_id, "query": q})

    recent: list[str] = []
    recent += _state(_json(raw.get("QuickSwitcherStore"))).get("channelHistory", []) or []
    rv = _state(_json(raw.get("RecentVoiceChannelStore")))
    recent += rv.get("textChannelHistory", []) or []
    recent += rv.get("voiceChannelHistory", []) or []
    seen = set()
    for cid in recent:
        if is_snowflake(cid) and cid not in seen:
            seen.add(cid)
            result["recent_channels"].append(cid)

    result["settings"] = parse_settings_proto(raw.get("UserSettingsProtoStore-Cache"))
    result["powerup_guild_ids"] = [g for g in _state(_json(raw.get("GuildPowerupsStore"))) if is_snowflake(g)]
    return result


PER_ACCOUNT_KEYS = (
    "UserAffinitiesStoreV2", "GuildAffinitiesStore", "SelectedGuildStore", "SelectedChannelStore",
    "QuickSwitcherStore", "RecentVoiceChannelStore", "UserSettingsProtoStore-Cache", "GuildPowerupsStore",
)


def _empty_account() -> dict:
    return {
        "affinities": {}, "guild_affinities": {}, "guild_visits": {}, "guild_last_channel": {},
        "recent_channels": [], "folders": [], "guild_positions": [], "settings_guild_ids": [],
        "powerup_guild_ids": [], "affinities_fetched_ms": None,
    }


def _merge_part(acc: dict, part: dict) -> None:
    """Fold one parsed Local Storage version into an account's running result.

    Versions are applied oldest first, so newer values win, but a newer version that is empty
    (Discord clears these stores on logout) never erases what an older version still held.
    """
    for item in part["affinities"]:
        acc["affinities"][item["user_id"]] = item
    for item in part["guild_affinities"]:
        acc["guild_affinities"][item["guild_id"]] = item
    for gid, ms in part["guild_visits"].items():
        if not isinstance(ms, (int, float)):
            continue
        acc["guild_visits"][gid] = max(ms, acc["guild_visits"].get(gid, 0))
    acc["guild_last_channel"].update(part["guild_last_channel"])
    for cid in part["recent_channels"]:
        if cid not in acc["recent_channels"]:
            acc["recent_channels"].append(cid)
    settings = part["settings"]
    if sum(len(f["guild_ids"]) for f in settings["folders"]) >= sum(len(f["guild_ids"]) for f in acc["folders"]):
        if settings["folders"]:
            acc["folders"] = settings["folders"]
    for gid in settings["guild_positions"]:
        if gid not in acc["guild_positions"]:
            acc["guild_positions"].append(gid)
    for key in ("settings_guild_ids", "powerup_guild_ids"):
        src = settings["settings_guild_ids"] if key == "settings_guild_ids" else part["powerup_guild_ids"]
        for gid in src:
            if gid not in acc[key]:
                acc[key].append(gid)
    if part.get("affinities_fetched_ms"):
        acc["affinities_fetched_ms"] = part["affinities_fetched_ms"]


def parse_versions(versions: dict[str, list[tuple[int, str]]], say: ProgressFn = _noop) -> dict:
    """Parse Local Storage and attribute per-account values to the account that was signed in.

    The Discord client keeps one set of keys that is rewritten when you switch accounts. LevelDB
    still holds older copies for a while, so each version is attributed to the account named by
    the most recent ``user_id_cache`` write before it (best effort, ordered by sequence number).
    """
    logins = []
    for seq, value in versions.get("user_id_cache", []):
        uid = _json(value)
        if is_snowflake(uid):
            logins.append((seq, uid))

    def account_at(seq: int) -> str:
        current = "unknown"
        for login_seq, uid in logins:
            if login_seq <= seq:
                current = uid
            else:
                break
        return current

    latest_overall = {k: v[-1][1] for k, v in versions.items() if v}
    global_part = parse(latest_overall, say)

    per_account: dict[str, dict] = {}
    for key in PER_ACCOUNT_KEYS:
        for seq, value in versions.get(key, []):
            part = parse({key: value})
            _merge_part(per_account.setdefault(account_at(seq), _empty_account()), part)
    for acc in per_account.values():
        acc["affinities"] = sorted(acc["affinities"].values(), key=lambda x: (x.get("dm_rank") is None, x.get("dm_rank") or 0))
        acc["guild_affinities"] = sorted(acc["guild_affinities"].values(), key=lambda x: x.get("rank") or 0)

    return {
        "accounts": global_part["accounts"],
        "last_account_id": global_part["last_account_id"],
        "drafts": global_part["drafts"],
        "searches": global_part["searches"],
        "per_account": per_account,
    }


def _merge_account(into: dict, other: dict) -> None:
    """Combine one account's results from two different Local Storage databases."""
    for key, id_key in (("affinities", "user_id"), ("guild_affinities", "guild_id")):
        by_id = {item[id_key]: item for item in into[key]}
        for item in other[key]:
            by_id.setdefault(item[id_key], item)
        into[key] = list(by_id.values())
    into["affinities"].sort(key=lambda x: (x.get("dm_rank") is None, x.get("dm_rank") or 0))
    into["guild_affinities"].sort(key=lambda x: x.get("rank") or 0)
    for gid, ms in other["guild_visits"].items():
        into["guild_visits"][gid] = max(ms, into["guild_visits"].get(gid, 0))
    for gid, cid in other["guild_last_channel"].items():
        into["guild_last_channel"].setdefault(gid, cid)
    if sum(len(f["guild_ids"]) for f in other["folders"]) > sum(len(f["guild_ids"]) for f in into["folders"]):
        into["folders"] = other["folders"]
    for key in ("recent_channels", "guild_positions", "settings_guild_ids", "powerup_guild_ids"):
        for item in other[key]:
            if item not in into[key]:
                into[key].append(item)
    stamps = [x for x in (into["affinities_fetched_ms"], other["affinities_fetched_ms"]) if x]
    into["affinities_fetched_ms"] = max(stamps) if stamps else None


def read_and_parse(dirs: list[pathlib.Path], say: ProgressFn = _noop,
                   problems: list[str] | None = None) -> dict:
    """Read and parse each Local Storage database on its own, then merge the results.

    LevelDB sequence numbers only order writes inside one database, so versions from
    different folders (Discord and Canary, two machines, ...) must never be interleaved.
    """
    merged: dict[str, Any] = {"accounts": [], "last_account_id": None, "last_account_ids": [],
                              "drafts": [], "searches": [], "per_account": {}}
    for folder in dirs:
        part = parse_versions(read_raw([folder], say, problems), say)
        known = {a["id"]: a for a in merged["accounts"]}
        for acct in part["accounts"]:
            if acct["id"] not in known:
                merged["accounts"].append(acct)
                known[acct["id"]] = acct
            elif not known[acct["id"]].get("username") and acct.get("username"):
                known[acct["id"]].update(acct)
        if part["last_account_id"]:
            merged["last_account_id"] = part["last_account_id"]
            if part["last_account_id"] not in merged["last_account_ids"]:
                merged["last_account_ids"].append(part["last_account_id"])
        for key in ("drafts", "searches"):
            for item in part[key]:
                if item not in merged[key]:
                    merged[key].append(item)
        for acct, data in part["per_account"].items():
            if acct in merged["per_account"]:
                _merge_account(merged["per_account"][acct], data)
            else:
                merged["per_account"][acct] = data
    return merged
