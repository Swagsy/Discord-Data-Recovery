import csv
import json
import pathlib
import sys

import pytest

import fixtures as fx
from discord_data_recovery import backup, cli, pipeline


def build_inputs(tmp_path):
    root = tmp_path / "profile"
    fx.local_storage_dir(root / "Local Storage" / "leveldb")
    fx.simple_cache_dir(root / "Cache" / "Cache_Data")
    fx.chromium_history(root / "History")
    fx.data_package(tmp_path / "package")
    return [root, tmp_path / "package"]


def rows(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def test_full_run_outputs(tmp_path):
    out = tmp_path / "out"
    summary = pipeline.run(build_inputs(tmp_path), out, pipeline.Options(), lambda m: None)
    assert not summary.nothing_found
    assert (out / "report.html").exists() and (out / "summary.md").exists()

    servers = {r["guild_id"]: r for r in rows(out / "servers.csv")}
    assert servers[fx.GUILD_1]["name"] == "History Server"             # named from browser history
    assert servers[fx.GUILD_1]["status"] == "current"
    assert servers[fx.GUILD_2]["invite_links"] == "https://discord.gg/abCDef"
    assert servers[fx.GUILD_3]["name"] == "Package Server"
    assert servers[fx.GUILD_1]["icon_file"].startswith("images/guild_icons/")

    people = {r["user_id"]: r for r in rows(out / "people.csv")}
    assert people[fx.FRIEND_1]["username"] == "friend_one"
    assert people[fx.FRIEND_1]["avatar_file"].endswith(".webp")
    assert (out / people[fx.FRIEND_1]["avatar_file"]).read_bytes().endswith(b"big")   # biggest size variant kept
    assert (out / "friend_ids.txt").read_text().split() == [fx.FRIEND_1]

    transcript = next((out / "messages").glob("*.txt")).read_text(encoding="utf-8")
    assert "first message" in transcript and transcript.index("first message") < transcript.index("second message")
    messages = rows(out / "messages.csv")
    assert any(m["content"].startswith("'=cmd") for m in messages)      # spreadsheet formulas are neutralised
    assert (out / "images" / "attachments" / fx.CHANNEL_1).is_dir()
    assert any(r["code"] == "invitecode" for r in rows(out / "invites.csv"))


def test_no_token_ever_reaches_the_output(tmp_path):
    out = tmp_path / "out"
    pipeline.run(build_inputs(tmp_path), out, pipeline.Options(), lambda m: None)
    for path in out.rglob("*"):
        if path.is_file() and path.suffix in {".csv", ".json", ".txt", ".md", ".html"}:
            assert fx.FAKE_TOKEN not in path.read_text(encoding="utf-8", errors="ignore"), path


def test_excluded_account_data_is_skipped(tmp_path):
    out = tmp_path / "out"
    pipeline.run(build_inputs(tmp_path), out, pipeline.Options(exclude_accounts={fx.ACCOUNT_B}), lambda m: None)
    data = json.loads((out / "recovery.json").read_text(encoding="utf-8"))
    assert [a["included"] for a in data["accounts"] if a["id"] == fx.ACCOUNT_B] == [False]
    assert all("alt_account" not in s["accounts"] for s in data["servers"])


def test_options_can_skip_images_and_messages(tmp_path):
    out = tmp_path / "out"
    pipeline.run(build_inputs(tmp_path), out, pipeline.Options(images=False, messages=False), lambda m: None)
    assert not (out / "images").exists() and not (out / "messages").exists()


def test_nothing_found(tmp_path):
    (tmp_path / "empty").mkdir()
    summary = pipeline.run([tmp_path / "empty"], tmp_path / "out", pipeline.Options(), lambda m: None)
    assert summary.nothing_found and summary.warnings


def test_originals_are_untouched(tmp_path):
    inputs = build_inputs(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    pipeline.run(inputs, tmp_path / "out", pipeline.Options(), lambda m: None)
    for path, content in before.items():
        assert path.read_bytes() == content


def test_backup_copies_raw_files_and_skips_lock(tmp_path):
    inputs = build_inputs(tmp_path)
    (inputs[0] / "Local Storage" / "leveldb" / "LOCK").write_bytes(b"")
    result, skipped = backup.backup([inputs[0]], tmp_path / "bk", make_zip=True)
    import zipfile
    names = zipfile.ZipFile(result).namelist()
    assert any(n.endswith("000003.log") for n in names)
    assert not any(n.endswith("LOCK") for n in names)
    assert skipped == []


def test_cli_recover_and_exit_codes(tmp_path, capsys):
    out = tmp_path / "o"
    code = cli.main(["recover", *map(str, build_inputs(tmp_path)), "-o", str(out), "--no-images"])
    assert code == 0 and (out / "report.html").exists()
    assert "friends" in capsys.readouterr().out
    (tmp_path / "nothing").mkdir()
    assert cli.main(["recover", str(tmp_path / "nothing"), "-o", str(tmp_path / "o2")]) == 1


def test_gui_smoke(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.destroy()
    import time
    import webbrowser
    from tkinter import filedialog, messagebox, ttk

    from discord_data_recovery import gui

    import pathlib

    # Keep the test away from the real machine: no auto-detected Discord or browser
    # folders, and the default output lands in tmp_path on every OS (Windows uses
    # USERPROFILE, not HOME, for Path.home()).
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(pathlib.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(gui.sources, "discover", lambda *a, **k: [])
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: True)
    inputs = build_inputs(tmp_path)
    monkeypatch.setattr(filedialog, "askdirectory", lambda **k: str(inputs[0]))
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: None)

    def find(widget, cls, text):
        for child in widget.winfo_children():
            if isinstance(child, cls) and str(child.cget("text")) == text:
                return child
            hit = find(child, cls, text)
            if hit:
                return hit

    result = {}

    def scripted(self):
        self.update()
        find(self, ttk.Button, "Add folder...").invoke()
        find(self, ttk.Button, "Recover").invoke()
        deadline = time.time() + 60
        while time.time() < deadline:
            self.update()
            time.sleep(0.05)
            if str(find(self, ttk.Button, "Open report").cget("state")) == "normal":
                result["ok"] = True
                break
        self.destroy()

    monkeypatch.setattr(tk.Tk, "mainloop", scripted)
    assert gui.main() == 0
    assert result.get("ok")
    assert list(tmp_path.glob("**/report.html"))
