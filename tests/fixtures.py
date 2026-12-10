"""Builders for tiny synthetic Chromium data, so the tests never need real Discord files."""

from __future__ import annotations

import base64
import gzip
import json
import pathlib
import sqlite3
import struct

import discord_data_recovery  # noqa: F401  (puts the bundled parsers on the import path)
from ccl_simplesnappy import crc32c

# A made-up token in Discord's shape, used to check that tokens never reach the output.
# Joined at runtime so secret scanners don't mistake the source line for a real token.
FAKE_TOKEN = ".".join(["NzU5MjQxMjM0NTY3ODkwMTIz", "GabcDe", "abcdefghijklmnopqrstuvwxyz1"])
ACCOUNT_A = "100000000000000001"
ACCOUNT_B = "100000000000000002"
GUILD_1 = "200000000000000001"
GUILD_2 = "200000000000000002"
GUILD_3 = "200000000000000003"
FRIEND_1 = "325000000000000001"
FRIEND_2 = "325000000000000002"
CHANNEL_1 = "1100000000000000001"

# ---------------------------------------------------------------- LevelDB writers


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _masked_crc(data: bytes) -> int:
    c = crc32c(data)
    return (((c >> 15) | (c << 17)) + 0xA282EAD8) & 0xFFFFFFFF


def write_leveldb_log(path: pathlib.Path, records: list[tuple[bytes, bytes]], start_seq: int = 1) -> pathlib.Path:
    """Write ``records`` as one LevelDB write-ahead log; each record gets its own sequence number."""
    block_size, header = 32768, 7
    out = bytearray()
    seq = start_seq
    for key, value in records:
        payload = struct.pack("<QI", seq, 1) + b"\x01" + _varint(len(key)) + key + _varint(len(value)) + value
        seq += 1
        first = True
        pos = 0
        while True:
            room = block_size - (len(out) % block_size)
            if room < header:
                out += b"\x00" * room
                room = block_size
            chunk = payload[pos:pos + room - header]
            pos += len(chunk)
            last = pos >= len(payload)
            kind = 1 if first and last else 2 if first else 4 if last else 3
            first = False
            out += struct.pack("<IHB", _masked_crc(bytes([kind]) + chunk), len(chunk), kind) + chunk
            if last:
                break
    path.write_bytes(bytes(out))
    return path


def local_storage_record(key: str, value: str, origin: str = "https://discord.com") -> tuple[bytes, bytes]:
    return (b"_" + origin.encode() + b"\x00\x01" + key.encode("latin-1"), b"\x01" + value.encode("latin-1"))


def idb_like_record(n: int = 0) -> tuple[bytes, bytes]:
    return (b"\x00\x00\x00\x00" + bytes([n]), b"x")


# ---------------------------------------------------------------- protobuf for the settings cache


def _pb_field(number: int, wire: int, payload: bytes) -> bytes:
    return _varint((number << 3) | wire) + payload


def _pb_len(number: int, data: bytes) -> bytes:
    return _pb_field(number, 2, _varint(len(data)) + data)


def settings_proto_b64(folders: list[tuple[list[int], str | None]], settings_guilds: list[int]) -> str:
    folder_msgs = b""
    for ids, name in folders:
        body = b"".join(_pb_field(1, 1, struct.pack("<Q", i)) for i in ids)
        if name:
            body += _pb_len(3, _pb_len(1, name.encode()))
        folder_msgs += _pb_len(1, body)
    guild_settings = b"".join(_pb_len(1, _pb_field(1, 1, struct.pack("<Q", g)) + _pb_len(2, b"")) for g in settings_guilds)
    proto = _pb_len(14, folder_msgs) + _pb_len(3, guild_settings)
    return base64.b64encode(proto).decode()


def local_storage_dir(folder: pathlib.Path) -> pathlib.Path:
    """A Local Storage LevelDB with two accounts that signed in one after the other."""
    folder.mkdir(parents=True, exist_ok=True)
    proto_a = settings_proto_b64([([int(GUILD_1)], None), ([int(GUILD_2), int(GUILD_3)], "My folder")], [int(GUILD_1)])
    proto_b = settings_proto_b64([([int(GUILD_3)], None)], [])
    affinities = {"_state": {"userAffinities": [
        {"otherUserId": FRIEND_1, "isFriend": True, "dmRank": 1, "dmProbability": 0.9, "serverMessageRank": 3},
        {"otherUserId": FRIEND_2, "isFriend": False, "dmRank": 2},
    ], "lastFetched": 1778172342010}, "_version": 0}
    records = [
        local_storage_record("user_id_cache", json.dumps(ACCOUNT_A)),
        local_storage_record("token", json.dumps(FAKE_TOKEN)),
        local_storage_record("tokens", json.dumps({ACCOUNT_A: FAKE_TOKEN})),
        local_storage_record("MultiAccountStore", json.dumps({"_state": {"users": [
            {"id": ACCOUNT_A, "username": "main_account", "avatar": "abc"},
            {"id": ACCOUNT_B, "username": "alt_account", "avatar": "def"}]}, "_version": 1})),
        local_storage_record("UserSettingsProtoStore-Cache", json.dumps({"_state": {"1": {"proto": proto_a}}})),
        local_storage_record("UserAffinitiesStoreV2", json.dumps(affinities)),
        local_storage_record("SelectedGuildStore", json.dumps({"_state": {"selectedGuildTimestampMillis": {GUILD_1: 1778175801037}}})),
        local_storage_record("SelectedChannelStore", json.dumps({"selectedChannelIds": {GUILD_1: CHANNEL_1}})),
        local_storage_record("DraftStore", json.dumps({"_state": {ACCOUNT_A: {CHANNEL_1: {"0": {"draft": "hello draft", "timestamp": 1778175801037}}}}})),
        # the second account signs in later and Discord rewrites the keys
        local_storage_record("user_id_cache", json.dumps(ACCOUNT_B)),
        local_storage_record("UserSettingsProtoStore-Cache", json.dumps({"_state": {"1": {"proto": proto_b}}})),
        local_storage_record("UserAffinitiesStoreV2", json.dumps({"_state": {"userAffinities": [], "lastFetched": 0}})),
    ]
    write_leveldb_log(folder / "000003.log", records)
    return folder


# ---------------------------------------------------------------- Chromium simple cache


def _simple_entry(key: str, body: bytes, header_blob: bytes = b"") -> bytes:
    # Chromium pads these structs to 8 bytes, so both the header and the EOF records are 24 bytes
    magic_start = struct.pack("<QIIII", 0xFCFB6D1BA7725C30, 5, len(key), 0, 0)
    eof_magic = 0xF4FA6F45970D41D8
    eof1 = struct.pack("<QIIII", eof_magic, 0, 0, 0, 0)
    eof0 = struct.pack("<QIIII", eof_magic, 0, 0, len(header_blob), 0)
    return magic_start + key.encode("latin-1") + body + eof1 + header_blob + eof0


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 24


def simple_cache_dir(folder: pathlib.Path) -> pathlib.Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index-dir").mkdir(exist_ok=True)
    (folder / "index-dir" / "the-real-index").write_bytes(b"\x00" * 16)
    messages = [{
        "id": "1200000000000000002", "channel_id": CHANNEL_1, "timestamp": "2025-05-01T12:00:05.000000+00:00",
        "content": "second message", "author": {"id": FRIEND_1, "username": "friend_one", "global_name": "Friend One",
                                                 "avatar": "avh", "discriminator": "0"},
        "attachments": [{"id": "1300000000000000001", "filename": "cat.png", "size": 32, "content_type": "image/png"}],
        "mentions": [], "embeds": [], "type": 0,
    }, {
        "id": "1200000000000000001", "channel_id": CHANNEL_1, "timestamp": "2025-05-01T12:00:00.000000+00:00",
        "content": "=cmd() first message", "author": {"id": FRIEND_2, "username": "friend_two", "avatar": None, "discriminator": "0"},
        "attachments": [], "mentions": [], "embeds": [], "type": 0,
    }]
    entries = {
        f"1/0/https://cdn.discordapp.com/avatars/{FRIEND_1}/avh.webp?size=128": WEBP,
        f"1/0/https://cdn.discordapp.com/avatars/{FRIEND_1}/avh.webp?size=1024": WEBP + b"big",
        f"1/0/https://cdn.discordapp.com/icons/{GUILD_1}/iconhash.png?size=128": PNG,
        f"1/0/https://cdn.discordapp.com/attachments/{CHANNEL_1}/1300000000000000001/cat.png?ex=1&hm=abc": PNG,
        f"1/0/https://discord.com/api/v9/channels/{CHANNEL_1}/messages?limit=50": gzip.compress(json.dumps(messages).encode()),
        "1/0/https://discord.com/api/v9/invites/abCDef": json.dumps({
            "code": "abCDef", "guild": {"id": GUILD_2, "name": "Invited Guild"}, "channel": {"id": "5", "name": "general"},
            "inviter": {"id": FRIEND_1, "username": "friend_one", "avatar": None, "discriminator": "0"}}).encode(),
        "1/0/https://example.com/unrelated.png": PNG,
    }
    for i, (key, body) in enumerate(entries.items()):
        (folder / f"{i:016x}_0").write_bytes(_simple_entry(key, body))
    return folder


# ---------------------------------------------------------------- history and data package


def chromium_history(path: pathlib.Path) -> pathlib.Path:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER)")
    rows = [
        (f"https://discord.com/channels/{GUILD_1}/{CHANNEL_1}", "(2) Discord | #general | History Server", 4, 13300000000000000),
        (f"https://discord.com/channels/@me/{CHANNEL_1}", "Discord | @dm_person", 2, 13300000000000000),
        ("https://discord.gg/invitecode", "Discord", 1, 13300000000000000),
        ("https://example.com/", "nothing to see", 1, 13300000000000000),
    ]
    con.executemany("INSERT INTO urls (url, title, visit_count, last_visit_time) VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


def data_package(root: pathlib.Path) -> pathlib.Path:
    (root / "account").mkdir(parents=True)
    (root / "account" / "user.json").write_text(json.dumps({"id": ACCOUNT_A, "username": "main_account", "email": "me@example.com"}))
    (root / "servers").mkdir()
    (root / "servers" / "index.json").write_text(json.dumps({GUILD_3: "Package Server"}))
    chan = root / "messages" / f"c{CHANNEL_1}"
    chan.mkdir(parents=True)
    (root / "messages" / "index.json").write_text(json.dumps({CHANNEL_1: "Direct Message with someone"}))
    (chan / "channel.json").write_text(json.dumps({"id": CHANNEL_1, "type": 1}))
    (chan / "messages.csv").write_text('ID,Timestamp,Contents,Attachments\n1400000000000000001,2024-01-01 10:00:00,"hi, there",\n')
    return root
