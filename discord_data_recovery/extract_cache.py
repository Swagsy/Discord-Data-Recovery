"""Read Discord data out of a Chromium HTTP cache.

Electron (the Discord desktop app) and browsers keep a copy of every image and many API
responses they download. For Discord that means avatars, server icons, attachments, and also
JSON replies with messages, user profiles and invite details.

Two cache formats exist (block file and simple cache). Both are handled through the same
two calls: ``get_metadata`` for the HTTP headers and ``get_cachefile`` for the body.
"""

from __future__ import annotations

import gzip
import json
import pathlib
import re
import shutil
import zlib
from dataclasses import dataclass, field
from typing import Any

from .util import ProgressFn, _noop, is_snowflake

IMAGE_CATEGORIES = {
    # category: (url pattern, names of the captured groups)
    "avatars": (r"cdn\.discordapp\.com/avatars/(\d+)/(\w+)\.(\w+)", ("user_id", "hash", "ext")),
    "member_avatars": (r"cdn\.discordapp\.com/guilds/(\d+)/users/(\d+)/avatars/(\w+)\.(\w+)",
                       ("guild_id", "user_id", "hash", "ext")),
    "guild_icons": (r"cdn\.discordapp\.com/icons/(\d+)/(\w+)\.(\w+)", ("guild_id", "hash", "ext")),
    "group_dm_icons": (r"cdn\.discordapp\.com/channel-icons/(\d+)/(\w+)\.(\w+)", ("channel_id", "hash", "ext")),
    "banners": (r"cdn\.discordapp\.com/banners/(\d+)/(\w+)\.(\w+)", ("owner_id", "hash", "ext")),
    "splashes": (r"cdn\.discordapp\.com/(?:discovery-)?splashes/(\d+)/(\w+)\.(\w+)", ("guild_id", "hash", "ext")),
    "attachments": (r"(?:cdn\.discordapp\.com|media\.discordapp\.net)/attachments/(\d+)/(\d+)/([^?#]+)",
                    ("channel_id", "attachment_id", "filename")),
    # extras, only written with ``all_images``
    "emojis": (r"cdn\.discordapp\.com/emojis/(\d+)\.(\w+)", ("emoji_id", "ext")),
    "stickers": (r"(?:media\.discordapp\.net|cdn\.discordapp\.com)/stickers/(\d+)\.(\w+)", ("sticker_id", "ext")),
    "role_icons": (r"cdn\.discordapp\.com/role-icons/(\d+)/(\w+)\.(\w+)", ("role_id", "hash", "ext")),
    "guild_tag_badges": (r"cdn\.discordapp\.com/clan-badges/(\d+)/(\w+)\.(\w+)", ("guild_id", "hash", "ext")),
    "embeds": (r"images-ext-\d+\.discordapp\.net/external/([^/]+)/([^?#]+)", ("proxy_hash", "origin")),
}
EXTRA_CATEGORIES = {"emojis", "stickers", "role_icons", "guild_tag_badges", "embeds"}
_IMAGE_RES = {name: (re.compile(pat), groups) for name, (pat, groups) in IMAGE_CATEGORIES.items()}

API_RE = re.compile(r"discord(?:app)?\.com/api/v\d+(/[^?#]*)")
DM_PAGE_RE = re.compile(r"discord\.com/channels/@me/(\d{15,20})")
GUILD_PAGE_RE = re.compile(r"discord\.com/channels/(\d{15,20})(?:/(\d{15,20}))?")

MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "png"), (b"GIF87a", "gif"), (b"GIF89a", "gif"), (b"\xff\xd8\xff", "jpg"),
]


def sniff_ext(data: bytes, fallback: str = "bin") -> str:
    for magic, ext in MAGIC:
        if data.startswith(magic):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "avif"
    if data[4:8] == b"ftyp":
        return "mp4"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:3] == b"ID3" or data[:2] == b"\xff\xfb":
        return "mp3"
    return fallback


@dataclass
class CacheItem:
    cache: Any
    key: str
    category: str            # an IMAGE_CATEGORIES name, "api", "dm_page" or "guild_page"
    info: dict
    url: str


@dataclass
class CacheIndex:
    caches: list = field(default_factory=list)
    items: list[CacheItem] = field(default_factory=list)
    total_entries: int = 0
    warnings: list[str] = field(default_factory=list)


def open_cache(path: pathlib.Path, tmp_root: pathlib.Path, say: ProgressFn = _noop,
               problems: list[str] | None = None):
    """Open a cache folder read-only; fall back to a temporary copy if the files are locked."""
    from ccl_chromium_reader import ccl_chromium_cache as cc

    cls = cc.guess_cache_class(path)
    if cls is None:
        say(f"  {path} does not look like a Chromium cache")
        return None
    try:
        return cls(path)
    except PermissionError:
        say("  cache files are locked, copying them first (this can take a moment) ...")
        copy = tmp_root / f"cache_copy_{abs(hash(str(path))) % 10**6}"
        failed: list[str] = []

        def copy_or_skip(src: str, dst: str) -> None:
            try:
                shutil.copy2(src, dst)
            except OSError:
                failed.append(src)

        shutil.copytree(path, copy, dirs_exist_ok=True, copy_function=copy_or_skip)
        if failed and problems is not None:
            problems.append(f"{len(failed)} cache file(s) in {path} were locked and could not be read."
                            " If Discord is running, close it completely (also from the tray) and run again.")
        return cls(copy)


def build_index(dirs: list[pathlib.Path], tmp_root: pathlib.Path, say: ProgressFn = _noop) -> CacheIndex:
    index = CacheIndex()
    for folder in dirs:
        try:
            cache = open_cache(folder, tmp_root, say, index.warnings)
        except Exception as exc:  # noqa: BLE001
            say(f"  could not open cache {folder}: {exc}")
            index.warnings.append(f"could not read the cache in {folder} ({exc})."
                                  " If Discord is running, close it completely (also from the tray) and run again.")
            continue
        if cache is None:
            continue
        index.caches.append(cache)
        count = 0
        for key in cache.keys():
            count += 1
            item = classify(cache, key)
            if item:
                index.items.append(item)
        index.total_entries += count
        say(f"  cache {folder.name}: {count} entries")
    return index


def classify(cache: Any, key: str) -> CacheItem | None:
    if "discord" not in key:
        return None
    for category, (regex, names) in _IMAGE_RES.items():
        m = regex.search(key)
        if m:
            return CacheItem(cache, key, category, dict(zip(names, m.groups())), key)
    m = API_RE.search(key)
    if m:
        return CacheItem(cache, key, "api", {"path": m.group(1)}, key)
    m = DM_PAGE_RE.search(key)
    if m:
        return CacheItem(cache, key, "dm_page", {"channel_id": m.group(1)}, key)
    m = GUILD_PAGE_RE.search(key)
    if m:
        return CacheItem(cache, key, "guild_page", {"guild_id": m.group(1), "channel_id": m.group(2)}, key)
    return None


# ---------------------------------------------------------------------------
# Bodies
# ---------------------------------------------------------------------------

def _decode(data: bytes, encoding: str | None) -> bytes:
    enc = (encoding or "").strip().lower()
    if data[:2] == b"\x1f\x8b" or enc in ("gzip", "x-gzip"):
        try:
            return gzip.decompress(data)
        except OSError:
            pass
    if enc == "br":
        import brotli
        return brotli.decompress(data)
    if enc == "zstd":
        import zstandard
        return zstandard.ZstdDecompressor().decompressobj().decompress(data)
    if enc == "deflate":
        try:
            return zlib.decompress(data)
        except zlib.error:
            return zlib.decompress(data, -15)
    return data


def fetch(item: CacheItem) -> tuple[bytes | None, str | None]:
    """Return ``(body, error)``. Exactly one of them is None."""
    try:
        bodies = item.cache.get_cachefile(item.key)
        body = bodies[-1] if bodies else None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    if not body:
        return None, "no body stored (Chromium already freed this entry, only its URL is left)"
    encoding = None
    try:
        metas = item.cache.get_metadata(item.key)
        meta = metas[-1] if metas else None
        if meta is not None:
            values = meta.get_attribute("content-encoding")
            encoding = values[0] if values else None
    except Exception:  # noqa: BLE001
        pass
    try:
        return _decode(body, encoding), None
    except Exception as exc:  # noqa: BLE001
        return None, f"could not decode {encoding or 'body'}: {exc}"


# ---------------------------------------------------------------------------
# API responses (JSON)
# ---------------------------------------------------------------------------

@dataclass
class Harvest:
    users: dict[str, dict] = field(default_factory=dict)
    messages: dict[str, dict] = field(default_factory=dict)
    channels: dict[str, dict] = field(default_factory=dict)
    guilds: dict[str, dict] = field(default_factory=dict)
    invites: dict[str, dict] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    dm_channel_ids: set[str] = field(default_factory=set)
    guild_ids_seen: set[str] = field(default_factory=set)
    api_entries: int = 0
    api_failed: int = 0


def _looks_like_user(d: dict) -> bool:
    return is_snowflake(d.get("id")) and isinstance(d.get("username"), str) and (
        "avatar" in d or "discriminator" in d or "global_name" in d)


def _keep_user(d: dict, into: dict[str, dict]) -> None:
    uid = d["id"]
    entry = into.setdefault(uid, {"id": uid})
    for field_name in ("username", "global_name", "avatar", "discriminator", "bot"):
        if d.get(field_name) not in (None, ""):
            entry[field_name] = d[field_name]


def _walk(obj: Any, h: Harvest, ctx: str = "") -> None:
    if isinstance(obj, list):
        for x in obj:
            _walk(x, h, ctx)
        return
    if not isinstance(obj, dict):
        return

    if _looks_like_user(obj):
        _keep_user(obj, h.users)

    if (is_snowflake(obj.get("id")) and is_snowflake(obj.get("channel_id"))
            and isinstance(obj.get("author"), dict) and "timestamp" in obj):
        author = obj["author"]
        if _looks_like_user(author):
            _keep_user(author, h.users)
        existing = h.messages.get(obj["id"])
        record = {
            "id": obj["id"], "channel_id": obj["channel_id"],
            "guild_id": obj.get("guild_id"), "author_id": author.get("id"),
            "author_name": author.get("global_name") or author.get("username"),
            "content": obj.get("content", ""), "timestamp": obj.get("timestamp"),
            "edited_timestamp": obj.get("edited_timestamp"), "type": obj.get("type"),
            "reply_to": (obj.get("message_reference") or {}).get("message_id"),
            "attachments": [
                {"id": a.get("id"), "filename": a.get("filename"), "size": a.get("size"),
                 "content_type": a.get("content_type")}
                for a in obj.get("attachments", []) or [] if isinstance(a, dict)
            ],
            "embed_count": len(obj.get("embeds", []) or []),
            "mention_ids": [m.get("id") for m in obj.get("mentions", []) or [] if isinstance(m, dict)],
        }
        if existing is None or len(json.dumps(record)) >= len(json.dumps(existing)):
            h.messages[obj["id"]] = record
        for m in obj.get("mentions", []) or []:
            if isinstance(m, dict) and _looks_like_user(m):
                _keep_user(m, h.users)

    if is_snowflake(obj.get("id")) and isinstance(obj.get("type"), int) and (
            "recipients" in obj or ("name" in obj and ("guild_id" in obj or "parent_id" in obj))):
        ch = h.channels.setdefault(obj["id"], {"id": obj["id"]})
        for name in ("name", "type", "guild_id", "parent_id", "icon", "topic"):
            if obj.get(name) not in (None, ""):
                ch[name] = obj[name]
        recipients = [r for r in obj.get("recipients", []) or [] if isinstance(r, dict) and _looks_like_user(r)]
        if recipients:
            ch["recipient_ids"] = [r["id"] for r in recipients]
            for r in recipients:
                _keep_user(r, h.users)
        if obj.get("guild_id"):
            h.guild_ids_seen.add(obj["guild_id"])

    guild = obj.get("guild")
    if isinstance(guild, dict) and is_snowflake(guild.get("id")) and isinstance(guild.get("name"), str):
        g = h.guilds.setdefault(guild["id"], {"id": guild["id"]})
        g.update({k: guild[k] for k in ("name", "icon", "description") if guild.get(k)})

    for value in obj.values():
        if isinstance(value, (dict, list)):
            _walk(value, h, ctx)


def harvest_api(index: CacheIndex, say: ProgressFn = _noop) -> Harvest:
    h = Harvest()
    seen_urls: set[str] = set()
    for item in index.items:
        if item.category == "dm_page":
            h.dm_channel_ids.add(item.info["channel_id"])
            continue
        if item.category == "guild_page":
            h.guild_ids_seen.add(item.info["guild_id"])
            continue
        if item.category != "api":
            continue
        path = item.info["path"]
        if not re.search(r"/(channels|users|guilds|invites)/", path):
            continue
        if item.key in seen_urls:
            continue
        seen_urls.add(item.key)
        body, error = fetch(item)
        h.api_entries += 1
        if body is None:
            h.api_failed += 1
            continue
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            h.api_failed += 1
            continue

        m = re.match(r"/invites/([\w-]+)$", path)
        if m and isinstance(data, dict) and data.get("code"):
            h.invites[data["code"]] = {
                "code": data["code"],
                "guild_id": (data.get("guild") or {}).get("id"),
                "guild_name": (data.get("guild") or {}).get("name"),
                "channel_name": (data.get("channel") or {}).get("name"),
                "inviter": ((data.get("inviter") or {}).get("username")),
                "members": data.get("approximate_member_count"),
                "expires_at": data.get("expires_at"),
            }
        m = re.match(r"/users/@me/notes/(\d+)$", path)
        if m and isinstance(data, dict) and data.get("note"):
            h.notes[m.group(1)] = data["note"]
        m = re.match(r"/users/(\d+)/profile$", path)
        if m and isinstance(data, dict):
            profile = data.get("user_profile") or {}
            entry = h.users.setdefault(m.group(1), {"id": m.group(1)})
            if profile.get("bio"):
                entry["bio"] = profile["bio"]
            if profile.get("pronouns"):
                entry["pronouns"] = profile["pronouns"]
            accounts = [f"{a.get('type')}: {a.get('name')}" for a in data.get("connected_accounts", []) or []
                        if isinstance(a, dict) and a.get("name")]
            if accounts:
                entry["connected_accounts"] = accounts
            mutual = [g.get("id") for g in data.get("mutual_guilds", []) or [] if isinstance(g, dict)]
            if mutual:
                entry["mutual_guild_ids"] = [g for g in mutual if is_snowflake(g)]
        m = re.match(r"/guilds/(\d+)/", path)
        if m:
            h.guild_ids_seen.add(m.group(1))
            if isinstance(data, dict) and data.get("id") == m.group(1) and isinstance(data.get("name"), str):
                g = h.guilds.setdefault(m.group(1), {"id": m.group(1)})
                g.update({k: data[k] for k in ("name", "icon", "description") if data.get(k)})
        _walk(data, h)

    say(f"  API responses read: {h.api_entries - h.api_failed} of {h.api_entries}; "
        f"{len(h.messages)} messages, {len(h.users)} users with names, {len(h.invites)} invite codes")
    return h


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _size_hint(url: str) -> int:
    m = re.search(r"[?&]size=(\d+)", url)
    return int(m.group(1)) if m else 0


def image_base(item: CacheItem) -> str:
    return re.sub(r"[?#].*$", "", item.url.split("https://")[-1] if "https://" in item.url else item.url)


def select_images(index: CacheIndex, all_images: bool) -> dict[str, list[CacheItem]]:
    """One entry per distinct image URL (query string ignored), grouped by category, largest size first."""
    wanted = {c for c in IMAGE_CATEGORIES if all_images or c not in EXTRA_CATEGORIES}
    by_url: dict[str, list[CacheItem]] = {}
    for item in index.items:
        if item.category in wanted:
            by_url.setdefault(image_base(item), []).append(item)
    out: dict[str, list[CacheItem]] = {}
    for variants in by_url.values():
        variants.sort(key=lambda it: _size_hint(it.url), reverse=True)
        out.setdefault(variants[0].category, []).append(variants[0])
        out[variants[0].category][-1].info["_variants"] = variants
    return out
