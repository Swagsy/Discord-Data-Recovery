import json
import pathlib

import pytest

import fixtures as fx
from discord_data_recovery import (browser_history, datapackage, extract_cache, extract_localstorage,
                                   extract_vencord, protolite, sources, util)


# ---------------------------------------------------------------- util

def test_snowflake_time():
    assert util.snowflake_iso("175928847299117063").startswith("2016-04-30")
    assert util.snowflake_iso("not a number") == ""


def test_scrub_and_redact_tokens():
    assert fx.FAKE_TOKEN not in util.scrub(f"here {fx.FAKE_TOKEN} there")
    out = util.redact({"rdb-auth": {"token": "x"}, "author": {"id": "1"}, "msg": fx.FAKE_TOKEN, "email": "a@b.c"})
    assert out["rdb-auth"] == util.REDACTED and out["email"] == util.REDACTED
    assert out["author"] == {"id": "1"}          # "author" must not be mistaken for "auth"
    assert fx.FAKE_TOKEN not in json.dumps(out)


def test_safe_name():
    assert "/" not in util.safe_name("a/b:c*d?")
    assert util.safe_name("...") == "unnamed"


# ---------------------------------------------------------------- protobuf and settings

def test_protolite_roundtrip():
    data = fx._pb_len(1, b"hello") + fx._pb_field(2, 0, fx._varint(300)) + fx._pb_field(3, 1, (7).to_bytes(8, "little"))
    assert protolite.parse(data) == [(1, 2, b"hello"), (2, 0, 300), (3, 1, 7)]
    with pytest.raises(ValueError):
        protolite.parse(b"\x0a\x10abc")


def test_settings_proto_folders():
    raw = json.dumps({"_state": {"1": {"proto": fx.settings_proto_b64([([int(fx.GUILD_1)], None), ([int(fx.GUILD_2), int(fx.GUILD_3)], "Mine")], [int(fx.GUILD_1)])}}})
    out = extract_localstorage.parse_settings_proto(raw)
    assert [f["guild_ids"] for f in out["folders"]] == [[fx.GUILD_1], [fx.GUILD_2, fx.GUILD_3]]
    assert out["folders"][1]["name"] == "Mine"
    assert out["settings_guild_ids"] == [fx.GUILD_1]


# ---------------------------------------------------------------- Local Storage

def test_local_storage_reads_without_tokens(tmp_path):
    folder = fx.local_storage_dir(tmp_path / "leveldb")
    versions = extract_localstorage.read_raw([folder])
    assert "token" not in versions and "tokens" not in versions          # never read
    assert all(fx.FAKE_TOKEN not in v for items in versions.values() for _s, v in items)
    parsed = extract_localstorage.parse_versions(versions)
    assert {a["username"] for a in parsed["accounts"]} == {"main_account", "alt_account"}
    assert parsed["last_account_id"] == fx.ACCOUNT_B
    assert parsed["drafts"][0]["text"] == "hello draft"


def test_local_storage_attributes_versions_to_accounts(tmp_path):
    parsed = extract_localstorage.parse_versions(extract_localstorage.read_raw([fx.local_storage_dir(tmp_path / "ls")]))
    a, b = parsed["per_account"][fx.ACCOUNT_A], parsed["per_account"][fx.ACCOUNT_B]
    assert [f["guild_ids"] for f in a["folders"]] == [[fx.GUILD_1], [fx.GUILD_2, fx.GUILD_3]]
    assert [f["guild_ids"] for f in b["folders"]] == [[fx.GUILD_3]]
    # the later empty affinity store must not erase what the earlier one held
    assert [x["user_id"] for x in b["affinities"]] == []
    assert [x["user_id"] for x in a["affinities"]] == [fx.FRIEND_1, fx.FRIEND_2]
    assert a["guild_last_channel"] == {fx.GUILD_1: fx.CHANNEL_1}


# ---------------------------------------------------------------- Vencord snapshots

def test_vencord_versions_flag_entries_missing_from_latest():
    older = {fx.GUILD_1: {"id": fx.GUILD_1, "name": "Old name"}, fx.GUILD_2: {"id": fx.GUILD_2, "name": "Gone"}}
    newer = {fx.GUILD_1: {"id": fx.GUILD_1, "name": "New name"}}
    parsed = extract_vencord.parse({
        f"relationship-notifier-guilds-{fx.ACCOUNT_A}": [(1, older), (2, newer)],
        f"relationship-notifier-friends-{fx.ACCOUNT_A}": [(1, {"friends": [fx.FRIEND_1, fx.FRIEND_2], "requests": []}),
                                                         (2, {"friends": [fx.FRIEND_1], "requests": [fx.FRIEND_2]})],
        "notification-log": [(1, [{"id": "a", "title": "t", "body": "b", "timestamp": 1}])],
    })
    guilds = parsed["guilds"][fx.ACCOUNT_A]
    assert guilds[fx.GUILD_1]["name"] == "New name" and guilds[fx.GUILD_1]["in_latest"]
    assert guilds[fx.GUILD_2]["in_latest"] is False
    friends = parsed["friends"][fx.ACCOUNT_A]
    assert friends["friends"] == {fx.FRIEND_1: True, fx.FRIEND_2: False}
    assert friends["requests"] == {fx.FRIEND_2: True}
    assert len(parsed["notifications"]) == 1


def test_vencord_text_helper_decodes_latin1():
    assert extract_vencord._text({b"k": [b"Unterst\xfctzung"]}) == {"k": ["Unterstützung"]}


# ---------------------------------------------------------------- cache

def test_cache_images_json_and_variants(tmp_path):
    folder = fx.simple_cache_dir(tmp_path / "Cache_Data")
    index = extract_cache.build_index([folder], tmp_path)
    cats = {i.category for i in index.items}
    assert {"avatars", "guild_icons", "attachments", "api"} <= cats
    assert not any("example.com" in i.url for i in index.items)

    selected = extract_cache.select_images(index, all_images=False)
    avatar = selected["avatars"][0]
    body, err = extract_cache.fetch(avatar.info["_variants"][0])     # largest size variant first
    assert err is None and body.endswith(b"big")

    harvest = extract_cache.harvest_api(index)
    assert {m["id"] for m in harvest.messages.values()} == {"1200000000000000001", "1200000000000000002"}
    assert harvest.users[fx.FRIEND_1]["global_name"] == "Friend One"
    assert harvest.invites["abCDef"]["guild_name"] == "Invited Guild"


def test_sniff_ext():
    assert extract_cache.sniff_ext(fx.PNG) == "png"
    assert extract_cache.sniff_ext(fx.WEBP) == "webp"
    assert extract_cache.sniff_ext(b"??", "xyz") == "xyz"


# ---------------------------------------------------------------- history and data package

def test_browser_history(tmp_path):
    path = fx.chromium_history(tmp_path / "History")
    out = browser_history.read([path])
    named = {(p["server_name"], p["channel_name"], p["dm"]) for p in out["pages"]}
    assert ("History Server", "#general", False) in named
    assert ("", "@dm_person", True) in named
    assert [i["code"] for i in out["invites"]] == ["invitecode"]
    assert all("example.com" not in p["url"] for p in out["pages"])


def test_data_package_reads_only_what_it_needs(tmp_path):
    root = fx.data_package(tmp_path / "package")
    out = datapackage.read([root])
    assert out["guilds"] == {fx.GUILD_3: "Package Server"}
    assert out["account"]["username"] == "main_account"
    assert out["messages"][0]["content"] == "hi, there"
    assert "me@example.com" not in json.dumps(out)


# ---------------------------------------------------------------- source analysis

def test_loose_leveldb_files_are_sorted_by_content(tmp_path):
    loose = tmp_path / "loose"
    loose.mkdir()
    fx.write_leveldb_log(loose / "000010.log", [fx.local_storage_record("a", "1")])
    fx.write_leveldb_log(loose / "000011.log", [fx.idb_like_record(1), fx.idb_like_record(2)])
    (loose / "MANIFEST-000001").write_bytes(b"junk")
    (loose / "LOCK").write_bytes(b"")
    layout = sources.analyze(loose, tmp_path / "work")
    assert len(layout.ls) == 1 and len(layout.idb) == 1
    assert [p.name for p in layout.ls[0].iterdir()] == ["000010.log"]


def test_archive_is_unpacked_and_unsafe_paths_skipped(tmp_path):
    import zipfile
    zpath = tmp_path / "evil.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Local Storage/leveldb/000003.log", pathlib.Path(fx.write_leveldb_log(tmp_path / "x.log", [fx.local_storage_record("a", "1")])).read_bytes())
        zf.writestr("../escape.txt", "no")
    layout = sources.prepare_inputs([zpath], tmp_path / "work")
    assert len(layout.ls) == 1
    assert not (tmp_path / "escape.txt").exists()


def test_discover_finds_fake_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(sources.sys, "platform", "linux")
    (tmp_path / ".config" / "discord" / "Local Storage").mkdir(parents=True)
    (tmp_path / ".config" / "discord" / "Local Storage" / "x").write_text("x")
    (tmp_path / ".var/app/com.discordapp.Discord/config/discord/Cache").mkdir(parents=True)
    (tmp_path / ".var/app/com.discordapp.Discord/config/discord/Cache/y").write_text("y")
    found = {c.label for c in sources.discover(home=tmp_path, env={})}
    assert {"Discord", "Discord (Flatpak)"} <= found


def test_firefox_history(tmp_path):
    import sqlite3
    path = tmp_path / "places.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_date INTEGER)")
    con.execute("INSERT INTO moz_places (url, title, visit_count, last_visit_date) VALUES (?,?,?,?)",
                (f"https://discord.com/channels/{fx.GUILD_2}/{fx.CHANNEL_1}", "Discord | #rules | Firefox Server", 3, 1700000000000000))
    con.commit()
    con.close()
    out = browser_history.read([path])
    assert out["pages"][0]["server_name"] == "Firefox Server"
    assert out["pages"][0]["last_visit"].startswith("2023-11")


def test_seven_zip_archive(tmp_path):
    py7zr = pytest.importorskip("py7zr")
    src = tmp_path / "src"
    fx.local_storage_dir(src / "Local Storage" / "leveldb")
    archive = tmp_path / "profile.7z"
    with py7zr.SevenZipFile(archive, "w") as zf:
        zf.writeall(src, "profile")
    layout = sources.prepare_inputs([archive], tmp_path / "work")
    assert len(layout.ls) == 1


def test_safe_name_keeps_extension_when_shortened():
    name = util.safe_name("a" * 200 + ".png", 40)
    assert len(name) == 40 and name.endswith(".png")


def test_single_file_inputs(tmp_path):
    ldb = fx.write_leveldb_log(tmp_path / "000007.log", [fx.local_storage_record("user_id_cache", json.dumps(fx.ACCOUNT_A))])
    layout = sources.prepare_inputs([ldb, fx.chromium_history(tmp_path / "History")], tmp_path / "work")
    assert len(layout.ls) == 1 and len(layout.history) == 1


def test_report_only_links_to_web_urls():
    from discord_data_recovery import report
    assert "href" not in report._link("javascript:alert(1)//discord.com/channels/", "x")
    assert 'href="https://discord.com/x"' in report._link("https://discord.com/x", "x")
