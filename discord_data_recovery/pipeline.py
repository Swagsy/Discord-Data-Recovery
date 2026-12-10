"""The whole recovery run: read every source, merge the results, write the output folder."""

from __future__ import annotations

import csv
import json
import pathlib
import shutil
import time
from dataclasses import dataclass, field
from typing import Any

from . import browser_history, datapackage, extract_cache, extract_localstorage, extract_vencord, report, sources
from .util import (
    ProgressFn, _noop, is_snowflake, ms_iso, profile_url, redact, safe_name, scrub, snowflake_iso,
)


@dataclass
class Options:
    images: bool = True              # write recovered images
    all_images: bool = False         # also emojis, stickers, role icons, embeds, guild tag badges
    messages: bool = True            # write cached message transcripts
    exclude_accounts: set[str] = field(default_factory=set)
    keep_temp: bool = False


@dataclass
class Summary:
    outdir: pathlib.Path
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    nothing_found: bool = False


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _cell(value: Any) -> Any:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple, set)):
        value = "; ".join(str(v) for v in value)
    if isinstance(value, str):
        value = scrub(value)
        if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
            value = "'" + value
    return "" if value is None else value


def write_csv(path: pathlib.Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:  # BOM so Excel reads unicode names
        writer = csv.writer(fh)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_cell(row.get(c)) for c in columns])


def _strip_query(url: str) -> str:
    return url.split("?", 1)[0].split("#", 1)[0]


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def _fresh_outdir(outdir: pathlib.Path, say: ProgressFn) -> pathlib.Path:
    """Never mix two runs: an output folder that already has files gets a numbered sibling.

    Otherwise old images pile up next to new copies, and transcripts from an earlier run
    (perhaps of an account that is excluded now) would stay in the report folder.
    """
    def used(p: pathlib.Path) -> bool:
        try:
            return p.exists() and (not p.is_dir() or any(p.iterdir()))
        except OSError:
            return True

    if not used(outdir):
        return outdir
    n = 2
    while used(outdir.with_name(f"{outdir.name} ({n})")):
        n += 1
    fresh = outdir.with_name(f"{outdir.name} ({n})")
    say(f"{outdir} already has files in it, writing to {fresh} instead")
    return fresh


def run(inputs: list[pathlib.Path], outdir: pathlib.Path, options: Options | None = None,
        say: ProgressFn = _noop) -> Summary:
    options = options or Options()
    outdir = _fresh_outdir(pathlib.Path(outdir).expanduser(), say)
    outdir.mkdir(parents=True, exist_ok=True)
    summary = Summary(outdir=outdir)
    workdir = sources.make_workdir()
    started = time.time()
    index = extract_cache.CacheIndex()
    try:
        say("Looking at your files ...")
        layout = sources.prepare_inputs([pathlib.Path(p) for p in inputs], workdir, say)
        summary.warnings.extend(layout.notes)
        say(f"Found {len(layout.idb)} IndexedDB, {len(layout.ls)} Local Storage and {len(layout.cache)} cache folder(s)")
        if layout.empty:
            summary.nothing_found = True
            summary.warnings.append(
                "No Discord data found. Point the tool at your Discord folder "
                "(Windows: %APPDATA%\\discord, Linux: ~/.config/discord) or at a zip of it.")
            return summary

        excluded = set(options.exclude_accounts)

        # --- Vencord (IndexedDB) ---------------------------------------------------------
        vencord: dict[str, Any] = {"accounts": set(), "guilds": {}, "groups": {}, "friends": {}, "sessions": {},
                                   "notifications": [], "summaries": []}
        raw_store: list[str] = []
        if layout.idb:
            say("Reading IndexedDB (Vencord plugin data) ...")
            raw_store, vencord = extract_vencord.read_and_parse(layout.idb, say, summary.warnings)

        # --- Local Storage ----------------------------------------------------------------
        ls: dict[str, Any] = {"accounts": [], "last_account_id": None, "drafts": [], "searches": [], "per_account": {}}
        if layout.ls:
            say("Reading Local Storage ...")
            ls = extract_localstorage.read_and_parse(layout.ls, say, summary.warnings)

        # --- Cache --------------------------------------------------------------------------
        harvest = extract_cache.Harvest()
        if layout.cache:
            say("Reading HTTP cache ...")
            index = extract_cache.build_index(layout.cache, workdir, say)
            summary.warnings.extend(index.warnings)
            harvest = extract_cache.harvest_api(index, say)

        # --- Browser history and official data export --------------------------------------
        history: dict[str, Any] = {"pages": [], "invites": []}
        if layout.history:
            say("Reading browser history ...")
            history = browser_history.read(layout.history, say)
        if layout.packages:
            say("Reading Discord data export ...")
            package = datapackage.read(layout.packages, say)
            for gid, name in package["guilds"].items():
                harvest.guilds.setdefault(gid, {"id": gid, "name": name})
            for cid, ch in package["channels"].items():
                harvest.channels.setdefault(cid, ch)
            for msg in package["messages"]:
                harvest.messages.setdefault(msg["id"], msg)

        # --- Merge ----------------------------------------------------------------------------
        say("Putting it together ...")
        model = build_model(vencord, ls, index, harvest, excluded, history)

        # --- Write ----------------------------------------------------------------------------
        manifest: list[dict] = []
        if options.images and index.items:
            say("Saving images ...")
            manifest = write_images(index, outdir, model, options, say)
        model["images"] = manifest
        attach_images(model, manifest)
        summary.warnings.extend(model["warnings"])

        summary.counts = write_outputs(outdir, model, options, raw_store, say)
        summary.counts["images saved"] = len(manifest)
        summary.counts["cache entries read"] = index.total_entries
        summary.files = sorted(str(p.relative_to(outdir)) for p in outdir.glob("*") if p.is_file())
        say(f"Done in {time.time() - started:.0f}s. Results are in {outdir}")
        return summary
    finally:
        for cache in index.caches:
            try:
                cache.close()
            except Exception:  # noqa: BLE001
                pass
        if not options.keep_temp:
            shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Merging into report tables
# ---------------------------------------------------------------------------

def build_model(vencord: dict, ls: dict, index: Any, harvest: Any, excluded: set[str],
                history: dict | None = None) -> dict:
    history = history or {"pages": [], "invites": []}
    warnings: list[str] = []
    names: dict[str, str] = {}
    for acct in ls.get("accounts", []):
        if acct.get("username"):
            names[acct["id"]] = acct["username"]
    for uid, user in harvest.users.items():
        names.setdefault(uid, user.get("username"))

    def account_label(acct: str) -> str:
        return names.get(acct) or acct

    account_ids = set(vencord["accounts"]) | {a["id"] for a in ls.get("accounts", [])} | set(ls["per_account"]) - {"unknown"}
    accounts = []
    for acct in sorted(account_ids):
        accounts.append({"id": acct, "username": names.get(acct, ""), "included": acct not in excluded,
                         "last_signed_in": acct in (ls.get("last_account_ids") or [ls.get("last_account_id")])})
    included = [a["id"] for a in accounts if a["included"]]

    # ---- guilds ---------------------------------------------------------------------------
    guilds: dict[str, dict] = {}

    def guild(gid: str) -> dict:
        return guilds.setdefault(gid, {
            "guild_id": gid, "name": "", "accounts": set(), "status": "", "sources": set(),
            "folder": "", "list_position": None, "last_visited": "", "affinity_rank": None,
            "last_channel_id": "", "icon_url": "", "invite_codes": [], "in_latest": None,
        })

    for acct, items in vencord["guilds"].items():
        if acct in excluded:
            continue
        for gid, g in items.items():
            row = guild(gid)
            row["name"] = row["name"] or g.get("name") or ""
            row["icon_url"] = row["icon_url"] or g.get("iconURL") or ""
            row["accounts"].add(account_label(acct))
            row["sources"].add("vencord snapshot")
            row["in_latest"] = bool(row["in_latest"]) or bool(g.get("in_latest"))

    for acct, p in ls["per_account"].items():
        if acct in excluded:
            continue
        label = account_label(acct) if acct != "unknown" else "unknown account"
        position = 0
        for folder in p["folders"]:
            for gid in folder["guild_ids"]:
                row = guild(gid)
                row["accounts"].add(label)
                row["sources"].add("server list (settings)")
                row["list_position"] = row["list_position"] or position + 1
                position += 1
                if len(folder["guild_ids"]) > 1 or folder.get("name"):
                    row["folder"] = folder.get("name") or f"folder {folder.get('id')}"
        for item in p["guild_affinities"]:
            row = guild(item["guild_id"])
            row["accounts"].add(label)
            row["sources"].add("most-used servers")
            row["affinity_rank"] = (item.get("rank") or 0) + 1
        for gid, ms in p["guild_visits"].items():
            row = guild(gid)
            row["accounts"].add(label)
            row["sources"].add("last visited")
            row["last_visited"] = ms_iso(ms)
        for gid, cid in p["guild_last_channel"].items():
            row = guild(gid)
            row["accounts"].add(label)
            row["last_channel_id"] = cid
            row["sources"].add("last channel")
        for key, tag in (("settings_guild_ids", "has notification settings"), ("powerup_guild_ids", "boost data")):
            for gid in p[key]:
                row = guild(gid)
                row["accounts"].add(label)
                row["sources"].add(tag)

    for gid, g in harvest.guilds.items():
        row = guild(gid)
        row["name"] = row["name"] or g.get("name", "")
        row["sources"].add("cached API")
    for gid in harvest.guild_ids_seen:
        guild(gid)["sources"].add("cached API / page")
    history_channels: dict[str, dict] = {}
    for page in history["pages"]:
        if page["guild_id"]:
            row = guild(page["guild_id"])
            row["name"] = row["name"] or page["server_name"]
            row["sources"].add("browser history")
            if page["channel_id"] and not row["last_channel_id"]:
                row["last_channel_id"] = page["channel_id"]
        if page["channel_id"] and page["channel_name"]:
            history_channels[page["channel_id"]] = {
                "id": page["channel_id"], "name": ("Direct Message with " + page["channel_name"]) if page["dm"] else page["channel_name"],
                "type": 1 if page["dm"] else 0, "guild_id": page["guild_id"] or None}
    for item in index.items:
        if item.category == "guild_icons":
            guild(item.info["guild_id"])["sources"].add("cached image")
    for code, inv in harvest.invites.items():
        if inv.get("guild_id"):
            row = guild(inv["guild_id"])
            row["name"] = row["name"] or inv.get("guild_name") or ""
            row["invite_codes"].append(code)
            row["sources"].add("cached invite")

    for row in guilds.values():
        in_folders = "server list (settings)" in row["sources"]
        if row["in_latest"] or in_folders:
            row["status"] = "current"
        elif "vencord snapshot" in row["sources"]:
            row["status"] = "only in an older snapshot"
        else:
            row["status"] = "seen elsewhere (not in server list)"

    # ---- group DMs ------------------------------------------------------------------------
    groups: dict[str, dict] = {}
    for acct, items in vencord["groups"].items():
        if acct in excluded:
            continue
        for cid, g in items.items():
            row = groups.setdefault(cid, {"channel_id": cid, "name": "", "accounts": set(), "status": "", "icon_url": ""})
            row["name"] = row["name"] or g.get("name") or ""
            row["icon_url"] = row["icon_url"] or g.get("iconURL") or ""
            row["accounts"].add(account_label(acct))
            row["status"] = "current" if g.get("in_latest") else "only in an older snapshot"

    # ---- people ---------------------------------------------------------------------------
    people: dict[str, dict] = {}

    def person(uid: str) -> dict:
        return people.setdefault(uid, {
            "user_id": uid, "username": "", "display_name": "", "relation": "", "accounts": set(),
            "dm_rank": None, "server_message_rank": None, "voice_rank": None, "avatar_hash": "",
            "note": "", "bio": "", "pronouns": "", "connected_accounts": [], "mutual_servers": None,
            "sources": set(), "profile_url": profile_url(uid),
        })

    relation_rank = {"friend": 0, "pending request": 1, "former friend (older snapshot)": 2,
                     "old request (older snapshot)": 3, "": 9}
    for acct, rel in vencord["friends"].items():
        if acct in excluded:
            continue
        for kind, label_now, label_old in (("friends", "friend", "former friend (older snapshot)"),
                                           ("requests", "pending request", "old request (older snapshot)")):
            for uid, now in rel.get(kind, {}).items():
                row = person(uid)
                label = label_now if now else label_old
                if relation_rank[label] < relation_rank[row["relation"]]:
                    row["relation"] = label
                row["accounts"].add(account_label(acct))
                row["sources"].add("vencord snapshot")
    for acct, p in ls["per_account"].items():
        if acct in excluded:
            continue
        label = account_label(acct) if acct != "unknown" else "unknown account"
        for item in p["affinities"]:
            row = person(item["user_id"])
            row["accounts"].add(label)
            row["dm_rank"] = item.get("dm_rank")
            row["server_message_rank"] = item.get("server_message_rank")
            row["voice_rank"] = item.get("vc_rank")
            row["sources"].add("interaction ranking")
            if item.get("is_friend") and not row["relation"]:
                row["relation"] = "friend"
    for uid, user in harvest.users.items():
        row = person(uid)
        row["username"] = user.get("username") or row["username"]
        row["display_name"] = user.get("global_name") or row["display_name"]
        row["avatar_hash"] = user.get("avatar") or row["avatar_hash"]
        for key in ("bio", "pronouns", "connected_accounts"):
            if user.get(key):
                row[key] = user[key]
        if user.get("mutual_guild_ids"):
            row["mutual_servers"] = len(user["mutual_guild_ids"])
        row["sources"].add("cached messages/profiles")
    for uid, note in harvest.notes.items():
        person(uid)["note"] = note
    for item in index.items:
        if item.category in ("avatars", "member_avatars") and "user_id" in item.info:
            row = person(item.info["user_id"])
            row["sources"].add("cached avatar")
            if item.category == "avatars":
                row["avatar_hash"] = row["avatar_hash"] or item.info["hash"]
    for uid, name in names.items():
        if uid in people:
            people[uid]["username"] = people[uid]["username"] or name
    for acct in accounts:
        if acct["id"] in people:
            people[acct["id"]]["relation"] = people[acct["id"]]["relation"] or "your account"

    # ---- messages / channels --------------------------------------------------------------
    channels = {**history_channels, **harvest.channels}
    for cid, g in groups.items():
        channels.setdefault(cid, {"id": cid, "type": 3, "name": g["name"]})
    messages = sorted(harvest.messages.values(), key=lambda m: int(m["id"]))

    # ---- misc tables ------------------------------------------------------------------------
    notifications = [{
        "time": ms_iso(n.get("timestamp")), "title": n.get("title", ""), "body": n.get("body", ""),
    } for n in vencord["notifications"]]
    sessions = []
    for acct, items in vencord["sessions"].items():
        if acct in excluded:
            continue
        for sid, info in items.items():
            sessions.append({"account": account_label(acct), "session_id_hash": sid,
                             "name": info.get("name", ""), "new": info.get("isNew")})
    summaries = [{
        "channel_id": s.get("channel_id", ""), "topic": s.get("topic", ""), "summary": s.get("summShort", ""),
        "from": snowflake_iso(s.get("startId", "")), "to": snowflake_iso(s.get("endId", "")),
        "people_ids": [str(x) for x in s.get("people", []) or []],
    } for s in vencord["summaries"]]
    drafts = [{
        "account": account_label(d["account_id"]), "channel_id": d["channel_id"],
        "time": ms_iso(d.get("timestamp_ms")), "text": d["text"],
    } for d in ls["drafts"] if d["account_id"] not in excluded]
    searches = list(ls["searches"])
    recent = []
    for acct, p in ls["per_account"].items():
        if acct in excluded:
            continue
        for cid in p["recent_channels"]:
            recent.append({"account": account_label(acct) if acct != "unknown" else "", "channel_id": cid})
    invites = list(harvest.invites.values())
    known_codes = {i["code"] for i in invites}
    for inv in history["invites"]:
        if inv["code"] not in known_codes:
            invites.append({"code": inv["code"], "guild_id": None, "guild_name": "(visited in browser)",
                            "channel_name": None, "inviter": None, "members": None, "expires_at": None})
    history_pages = sorted(history["pages"], key=lambda r: r["last_visit"], reverse=True)

    # sort tables
    guild_rows = sorted(guilds.values(), key=lambda r: (
        {"current": 0, "only in an older snapshot": 1}.get(r["status"], 2), r["list_position"] or 10**6, r["name"].lower()))
    people_rows = sorted(people.values(), key=lambda r: (
        relation_rank.get(r["relation"], 9), r["dm_rank"] if r["dm_rank"] is not None else 10**6, r["user_id"]))

    return {
        "accounts": accounts, "guilds": guild_rows, "groups": sorted(groups.values(), key=lambda r: r["name"].lower()),
        "people": people_rows, "messages": messages, "channels": channels, "notifications": notifications,
        "sessions": sessions, "summaries": summaries, "drafts": drafts, "searches": searches,
        "recent_channels": recent, "invites": invites, "history_pages": history_pages, "dm_channel_ids": sorted(harvest.dm_channel_ids),
        "excluded": sorted(excluded), "warnings": warnings, "images": [],
        "folders": {acct: p["folders"] for acct, p in ls["per_account"].items() if acct not in excluded},
    }


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def write_images(index: Any, outdir: pathlib.Path, model: dict, options: Options, say: ProgressFn) -> list[dict]:
    selected = extract_cache.select_images(index, options.all_images)
    people = {p["user_id"]: p for p in model["people"]}
    guild_names = {g["guild_id"]: g["name"] for g in model["guilds"]}
    group_names = {g["channel_id"]: g["name"] for g in model["groups"]}
    friends = {p["user_id"] for p in model["people"] if p["relation"] == "friend"}
    hashes_per_user: dict[str, set[str]] = {}
    for item in selected.get("avatars", []):
        hashes_per_user.setdefault(item.info["user_id"], set()).add(item.info["hash"])

    root = outdir / "images"
    manifest: list[dict] = []
    skipped: dict[str, int] = {}
    failed_writes: list[str] = []
    done = 0
    total = sum(len(v) for v in selected.values())
    for category, items in selected.items():
        for item in items:
            body = None
            used = None
            for variant in item.info["_variants"]:
                body, _err = extract_cache.fetch(variant)
                if body:
                    used = variant
                    break
            done += 1
            if done % 500 == 0:
                say(f"  images {done}/{total} ...")
            if not body:
                skipped[category] = skipped.get(category, 0) + 1
                continue
            info = item.info
            ext = extract_cache.sniff_ext(body, info.get("ext", "bin"))
            if category == "attachments":
                fname = safe_name(info["filename"], 80)
                rel = pathlib.Path("attachments") / info["channel_id"] / f"{info['attachment_id']}__{fname}"
            elif category == "avatars":
                uid = info["user_id"]
                label = (people.get(uid, {}).get("username") or "unknown")
                suffix = f"__{info['hash'][:8]}" if len(hashes_per_user[uid]) > 1 else ""
                sub = "avatars/friends" if uid in friends else "avatars"
                rel = pathlib.Path(sub) / f"{safe_name(label)}__{uid}{suffix}.{ext}"
            elif category == "guild_icons":
                label = guild_names.get(info["guild_id"]) or "unknown"
                rel = pathlib.Path("guild_icons") / f"{safe_name(label)}__{info['guild_id']}.{ext}"
            elif category == "group_dm_icons":
                label = group_names.get(info["channel_id"]) or "unknown"
                rel = pathlib.Path("group_dm_icons") / f"{safe_name(label)}__{info['channel_id']}.{ext}"
            elif category == "member_avatars":
                rel = pathlib.Path("member_avatars") / f"{info['guild_id']}__{info['user_id']}__{info['hash'][:8]}.{ext}"
            elif category == "embeds":
                rel = pathlib.Path("embeds") / f"{safe_name(info['proxy_hash'][:16])}__{safe_name(info['origin'].split('/')[-1], 60)}"
                if rel.suffix == "":
                    rel = rel.with_suffix("." + ext)
            else:
                ids = "__".join(str(v) for k, v in info.items() if k not in ("ext", "_variants"))
                rel = pathlib.Path(category) / f"{safe_name(ids, 100)}.{ext}"
            target = root / rel
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    target = target.with_name(f"{target.stem}__{abs(hash(used.key)) % 10**5}{target.suffix}")
                target.write_bytes(body)
            except OSError as exc:
                # One bad file (path too long, disk full, antivirus lock) must not cost the whole report.
                failed_writes.append(f"{rel} ({exc.strerror or exc})")
                continue
            manifest.append({
                "category": category, "file": str(pathlib.Path("images") / target.relative_to(root)).replace("\\", "/"),
                "bytes": len(body), "source_url": _strip_query(used.url.split("https://")[-1]),
                **{k: v for k, v in info.items() if k in ("user_id", "guild_id", "channel_id", "attachment_id", "hash")},
            })
    if failed_writes:
        model["warnings"].append(
            f"{len(failed_writes)} image(s) could not be saved, for example {failed_writes[0]}. "
            "A shorter output folder path or more free disk space usually helps.")
    if skipped:
        detail = ", ".join(f"{n} {c.replace('_', ' ')}" for c, n in sorted(skipped.items(), key=lambda kv: -kv[1]))
        model["warnings"].append(
            f"{sum(skipped.values())} cached images had no data left ({detail}). Chromium frees old entries "
            "and keeps only the URL, so only their IDs could be recovered.")
    return manifest


def attach_images(model: dict, manifest: list[dict]) -> None:
    """Remember which saved file belongs to which person, server or group DM."""
    avatar = {m["user_id"]: m["file"] for m in manifest if m["category"] == "avatars"}
    icon = {m["guild_id"]: m["file"] for m in manifest if m["category"] == "guild_icons"}
    gicon = {m["channel_id"]: m["file"] for m in manifest if m["category"] == "group_dm_icons"}
    for p in model["people"]:
        p["avatar_file"] = avatar.get(p["user_id"], "")
    for g in model["guilds"]:
        g["icon_file"] = icon.get(g["guild_id"], "")
    for g in model["groups"]:
        g["icon_file"] = gicon.get(g["channel_id"], "")


# ---------------------------------------------------------------------------
# Writing everything out
# ---------------------------------------------------------------------------

def _channel_label(model: dict, cid: str) -> str:
    ch = model["channels"].get(cid) or {}
    people = {p["user_id"]: p for p in model["people"]}
    if ch.get("recipient_ids") and ch.get("type") == 1:
        who = people.get(ch["recipient_ids"][0], {})
        return f"DM with {who.get('display_name') or who.get('username') or ch['recipient_ids'][0]}"
    if ch.get("name"):
        return ("#" if ch.get("type") not in (1, 3) else "") + ch["name"]
    return f"channel {cid}"


def write_outputs(outdir: pathlib.Path, model: dict, options: Options, raw_store: list[str], say: ProgressFn) -> dict[str, int]:
    names = {a["id"]: a["username"] for a in model["accounts"]}

    guild_rows = [{
        **g, "accounts": sorted(g["accounts"]), "sources": sorted(g["sources"]),
        "invite_links": [f"https://discord.gg/{c}" for c in g["invite_codes"]],
        "link": f"https://discord.com/channels/{g['guild_id']}",
        "last_channel_link": f"https://discord.com/channels/{g['guild_id']}/{g['last_channel_id']}" if g["last_channel_id"] else "",
    } for g in model["guilds"]]
    write_csv(outdir / "servers.csv",
              ["guild_id", "name", "status", "accounts", "list_position", "folder", "last_visited", "affinity_rank",
               "invite_links", "link", "last_channel_link", "icon_file", "icon_url", "sources"], guild_rows)

    group_rows = [{**g, "accounts": sorted(g["accounts"]),
                   "link": f"https://discord.com/channels/@me/{g['channel_id']}"} for g in model["groups"]]
    write_csv(outdir / "group_dms.csv", ["channel_id", "name", "status", "accounts", "link", "icon_file", "icon_url"], group_rows)

    people_rows = [{**p, "accounts": sorted(p["accounts"]), "sources": sorted(p["sources"])} for p in model["people"]]
    write_csv(outdir / "people.csv",
              ["user_id", "username", "display_name", "relation", "dm_rank", "server_message_rank", "voice_rank",
               "note", "bio", "pronouns", "connected_accounts", "mutual_servers", "avatar_file", "avatar_hash",
               "profile_url", "accounts", "sources"], people_rows)
    friends = [p["user_id"] for p in model["people"] if p["relation"] == "friend"]
    (outdir / "friend_ids.txt").write_text("\n".join(friends) + ("\n" if friends else ""), encoding="utf-8")

    write_csv(outdir / "invites.csv", ["code", "guild_name", "guild_id", "channel_name", "inviter", "members", "expires_at", "link"],
              [{**i, "link": f"https://discord.gg/{i['code']}"} for i in model["invites"]])
    write_csv(outdir / "notification_log.csv", ["time", "title", "body"], model["notifications"])
    write_csv(outdir / "login_sessions.csv", ["account", "session_id_hash", "name", "new"], model["sessions"])
    write_csv(outdir / "channel_summaries.csv", ["channel_id", "topic", "summary", "from", "to", "people_ids"], model["summaries"])
    write_csv(outdir / "drafts.csv", ["account", "channel_id", "time", "text"], model["drafts"])
    write_csv(outdir / "search_history.csv", ["scope_id", "query"], model["searches"])
    write_csv(outdir / "recent_channels.csv", ["account", "channel_id"], model["recent_channels"])
    write_csv(outdir / "browser_history.csv",
              ["last_visit", "visits", "server_name", "channel_name", "guild_id", "channel_id", "url"], model["history_pages"])
    write_csv(outdir / "images_manifest.csv",
              ["category", "file", "bytes", "user_id", "guild_id", "channel_id", "attachment_id", "hash", "source_url"],
              model["images"])

    message_channels = 0
    if options.messages and model["messages"]:
        message_channels = write_messages(outdir, model)

    redacted = redact({
        "accounts": model["accounts"],
        "servers": guild_rows, "group_dms": group_rows, "people": people_rows,
        "invites": model["invites"], "notification_log": model["notifications"],
        "login_sessions": model["sessions"], "channel_summaries": model["summaries"],
        "drafts": model["drafts"], "folders": model["folders"],
        "vencord_store_keys": sorted(raw_store),
    })
    (outdir / "recovery.json").write_text(json.dumps(redacted, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    counts = {
        "servers": len(model["guilds"]),
        "servers (current)": sum(1 for g in model["guilds"] if g["status"] == "current"),
        "group DMs": len(model["groups"]),
        "people (IDs)": len(model["people"]),
        "friends": len(friends),
        "people with a username": sum(1 for p in model["people"] if p["username"]),
        "cached messages": len(model["messages"]),
        "channels with messages": message_channels,
        "invite codes": len(model["invites"]),
        "browser history pages": len(model["history_pages"]),
        "drafts": len(model["drafts"]),
        "channel summaries": len(model["summaries"]),
        "notification log entries": len(model["notifications"]),
    }
    report.write_html(outdir / "report.html", model, counts)
    report.write_summary(outdir / "summary.md", model, counts, names)
    return counts


def write_messages(outdir: pathlib.Path, model: dict) -> int:
    by_channel: dict[str, list[dict]] = {}
    for m in model["messages"]:
        by_channel.setdefault(m["channel_id"], []).append(m)
    write_csv(outdir / "messages.csv",
              ["time", "channel", "channel_id", "author", "author_id", "content", "attachments", "message_id"],
              [{
                  "time": (m["timestamp"] or "")[:19].replace("T", " "), "channel": _channel_label(model, m["channel_id"]),
                  "channel_id": m["channel_id"], "author": m["author_name"], "author_id": m["author_id"],
                  "content": m["content"], "attachments": [a.get("filename") for a in m["attachments"]],
                  "message_id": m["id"],
              } for m in model["messages"]])
    folder = outdir / "messages"
    folder.mkdir(exist_ok=True)
    for cid, msgs in by_channel.items():
        label = _channel_label(model, cid)
        ch = model["channels"].get(cid) or {}
        first, last = (msgs[0]["timestamp"] or "")[:10], (msgs[-1]["timestamp"] or "")[:10]
        lines = [f"{label}  (channel ID {cid})"]
        if ch.get("guild_id"):
            lines.append(f"Server ID {ch['guild_id']}")
        lines += [f"{len(msgs)} cached messages, {first} to {last}",
                  "Only what happened to be in the cache is here, so there may be gaps.", "-" * 60]
        for m in msgs:
            when = (m["timestamp"] or "")[:19].replace("T", " ")
            lines.append(f"[{when}] {m['author_name']}: {m['content']}")
            for a in m["attachments"]:
                lines.append(f"      [attachment] {a.get('filename')}")
        text = scrub("\n".join(lines)) + "\n"
        (folder / f"{safe_name(label, 50)}__{cid}.txt").write_text(text, encoding="utf-8")
    return len(by_channel)
