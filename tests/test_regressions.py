"""Regression tests for problems found after the first release."""
import csv
import json

import fixtures as fx
from discord_data_recovery import backup, datapackage, extract_localstorage, pipeline, sources
from discord_data_recovery.util import safe_name

GUILD_X = "200000000000000011"
GUILD_Y = "200000000000000012"


def _single_account_ls(folder, account, guild):
    """A Local Storage LevelDB holding one account whose server list has one server."""
    folder.mkdir(parents=True)
    proto = fx.settings_proto_b64([([int(guild)], None)], [])
    fx.write_leveldb_log(folder / "000003.log", [
        fx.local_storage_record("user_id_cache", json.dumps(account)),
        fx.local_storage_record("UserSettingsProtoStore-Cache", json.dumps({"_state": {"1": {"proto": proto}}})),
    ])
    return folder


def _guild_ids(out):
    with open(out / "servers.csv", encoding="utf-8-sig", newline="") as fh:
        return {r["guild_id"] for r in csv.DictReader(fh)}


def test_two_inputs_with_same_file_names_are_both_read(tmp_path):
    # Discord and Discord Canary both have Local Storage/leveldb/000003.log
    a = tmp_path / "discord"
    b = tmp_path / "discordcanary"
    _single_account_ls(a / "Local Storage" / "leveldb", fx.ACCOUNT_A, GUILD_X)
    _single_account_ls(b / "Local Storage" / "leveldb", fx.ACCOUNT_B, GUILD_Y)
    out = tmp_path / "out"
    pipeline.run([a, b], out, pipeline.Options(images=False), lambda m: None)
    assert {GUILD_X, GUILD_Y} <= _guild_ids(out)


def test_sequence_numbers_are_not_compared_across_databases(tmp_path):
    # Database a: account A signs in at seq 1, its settings are written at seq 100.
    a = tmp_path / "a"
    a.mkdir()
    fx.write_leveldb_log(a / "000003.log", [fx.local_storage_record("user_id_cache", json.dumps(fx.ACCOUNT_A))], 1)
    proto_a = fx.settings_proto_b64([([int(GUILD_X)], None)], [])
    fx.write_leveldb_log(a / "000005.log", [fx.local_storage_record(
        "UserSettingsProtoStore-Cache", json.dumps({"_state": {"1": {"proto": proto_a}}}))], 100)
    # Database b: account B signs in at seq 50, which says nothing about database a.
    b = tmp_path / "b"
    b.mkdir()
    proto_b = fx.settings_proto_b64([([int(GUILD_Y)], None)], [])
    fx.write_leveldb_log(b / "000003.log", [
        fx.local_storage_record("user_id_cache", json.dumps(fx.ACCOUNT_B)),
        fx.local_storage_record("UserSettingsProtoStore-Cache", json.dumps({"_state": {"1": {"proto": proto_b}}})),
    ], 50)

    parsed = extract_localstorage.read_and_parse([a, b])
    ids = {acct: [g for f in data["folders"] for g in f["guild_ids"]] for acct, data in parsed["per_account"].items()}
    assert ids[fx.ACCOUNT_A] == [GUILD_X]
    assert ids[fx.ACCOUNT_B] == [GUILD_Y]


def test_rerun_into_same_folder_does_not_mix_runs(tmp_path):
    inputs = [tmp_path / "profile"]
    fx.local_storage_dir(inputs[0] / "Local Storage" / "leveldb")
    out = tmp_path / "out"
    first = pipeline.run(inputs, out, pipeline.Options(images=False), lambda m: None)
    second = pipeline.run(inputs, out, pipeline.Options(images=False), lambda m: None)
    assert first.outdir == out
    assert second.outdir == tmp_path / "out (2)"
    assert (second.outdir / "report.html").is_file()


def test_no_transcript_links_without_messages(tmp_path):
    profile = tmp_path / "profile"
    fx.simple_cache_dir(profile / "Cache" / "Cache_Data")
    out = tmp_path / "out"
    pipeline.run([profile], out, pipeline.Options(messages=False), lambda m: None)
    assert not (out / "messages").exists()
    assert 'href="messages/' not in (out / "report.html").read_text(encoding="utf-8")


def test_long_non_latin_names_fit_in_a_file_name():
    name = safe_name("サーバー" * 40 + ".png", 240)
    assert len(name.encode("utf-8")) <= 150
    assert name.endswith(".png")
    assert len(safe_name("名" * 200).encode("utf-8")) <= 150


def test_backup_reports_when_nothing_was_copied(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "readme.txt").write_text("nothing here")
    result, _skipped = backup.backup([empty], tmp_path / "bk")
    assert result is None
    assert not any((tmp_path / "bk").glob("*")) if (tmp_path / "bk").exists() else True


def test_data_export_with_capitalised_folders(tmp_path):
    root = fx.data_package(tmp_path / "package")
    for low, cap in (("account", "Account"), ("servers", "Servers"), ("messages", "Messages")):
        (root / low).rename(root / f"{cap}_tmp")       # two steps so it also works on Windows
        (root / f"{cap}_tmp").rename(root / cap)
    assert datapackage.is_package_root([], ["Account", "Messages", "Servers"])
    layout = sources.analyze(root, tmp_path / "work")
    assert layout.packages == [root]
    data = datapackage.read([root])
    assert data["guilds"] == {fx.GUILD_3: "Package Server"}
    assert data["account"]["username"] == "main_account"
    assert len(data["messages"]) == 1
