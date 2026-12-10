# Discord-Data-Recovery

Recover Discord friend IDs, servers, group DMs, images and cached messages from the files Discord leaves on your device.

Got locked out, got hacked, reinstalled Windows, or just uninstalled Discord? The app's own data folder often survives all of that. Discord (like every Electron app) keeps a browser-style cache, a Local Storage database and an IndexedDB database in there, and they hold far more than you would think. This tool reads them and turns them into a searchable report, CSV files and the images it finds.

It runs fully offline. It never uses, copies or writes your account token, and it never talks to Discord.

## Download

Grab the latest build from the [Releases page](../../releases):

| Platform | File |
| --- | --- |
| Windows | `Discord-Data-Recovery.exe` (window) and `Discord-Data-Recovery-CLI.exe` (terminal) |
| Linux | `discord-data-recovery-linux-x86_64.tar.gz` (one program, opens a window when started without arguments) |

The Windows files are not code signed, so SmartScreen will warn you. Choose "More info", then "Run anyway". If you would rather not trust a binary, run it from source (below), it is a small Python project.

## How to use it

**Before anything else:** do not open Discord again yet. Every time it runs it rewrites its cache and databases, and old records are thrown away for good. Reinstalling Discord does not bring data back, it can only overwrite what is left.

1. Fully quit Discord (also from the system tray). If you never want to start it again, great.
2. Open the program. It looks for Discord and Chromium based browsers in the usual places and lists what it found. If your data is somewhere else (a copied folder, a zip, an external drive), use "Add folder..." or "Add archive or files...".
3. Press **Back up raw files first** if you want a safe copy to experiment with later. The backup contains your login token in Local Storage, so keep it private.
4. Press **Recover**. When it finishes, `report.html` opens in your browser.

Same thing from a terminal:

```bash
discord-data-recovery scan                                  # what was found on this computer
discord-data-recovery backup -o ~/safe-place                # copy the raw files first
discord-data-recovery recover                               # use everything it found
discord-data-recovery recover ~/old-discord.zip ~/Downloads/package -o results
discord-data-recovery recover --exclude-account 123456789012345678   # skip one account's data
```

### Where Discord keeps its files

| System | Folder |
| --- | --- |
| Windows | `%APPDATA%\discord` (also `discordcanary`, `discordptb`, `vesktop`) |
| Linux | `~/.config/discord`, Flatpak: `~/.var/app/com.discordapp.Discord/config/discord`, Snap: `~/snap/discord/current/.config/discord` |
| macOS | `~/Library/Application Support/discord` (untested) |
| Browsers (web client) | Chrome, Edge, Brave, Chromium, Vivaldi, Opera profiles and Firefox profiles |

Uninstalling the app normally leaves this folder alone. You can also point the tool at a zip of it, or at loose `.ldb` / `.log` files and a cache folder; it works out what each piece is by looking inside it.

## What you get

The output folder contains:

- `report.html`: open this first. Searchable tables with server icons and avatars.
- `servers.csv`: server IDs, names where known, whether you were still in them, your server list order and folders, last visit time, links, invite codes.
- `group_dms.csv`, `people.csv`, `friend_ids.txt`: group DMs, and every user ID it found with a username, avatar and a Discord profile link where available. People are ranked by how much you talked to them when Discord last saved that.
- `messages/` and `messages.csv`: message history that happened to be in the cache, one transcript per channel.
- `invites.csv`: invite codes from the cache and from browser history (they may have expired).
- `drafts.csv`, `notification_log.csv`, `channel_summaries.csv`, `login_sessions.csv`, `search_history.csv`, `browser_history.csv`.
- `images/`: avatars (friends in their own folder), server icons, attachments, banners and optionally emojis, stickers and embeds. `images_manifest.csv` lists where each came from.
- `recovery.json`: everything in one file.

### Where the data comes from

| Source | What it gives |
| --- | --- |
| Vencord's `VencordData` IndexedDB (RelationshipNotifier plugin) | Server names and icons, group DM names, friend and request IDs. Older snapshots are read too, so servers or friends that were gone from the newest save still show up, marked as such. Only exists if you ran Vencord. |
| Local Storage | Your server list order and folders (IDs), most used servers, last visited server and channel, who you talk to most, unsent drafts, which accounts were signed in. Older copies of these values are read and attributed to the account that was signed in at the time. |
| HTTP cache | Avatars, server icons, attachments, and the JSON that Discord's API returned: message history, user profiles (real usernames), notes, invite details. |
| Browser history | Server and DM names from page titles like `Discord \| #general \| Server name`, visited invite links. |
| Discord data package | Server names, DM names and your own messages, if you have an official data export. |

## What it cannot do

Being honest about this matters more than a long feature list:

- **Block lists, and who blocked you**, are not stored locally. Nothing here can find them.
- **Message history is partial.** Only messages that were loaded while that cache was alive exist, and Chromium throws old entries away.
- **Friend usernames are mostly not recoverable offline.** Discord does not persist the friend list as names. You get IDs, avatars, a profile link per ID, and real usernames only for people who show up in cached messages or profiles.
- **Without Vencord you mostly get server IDs and icons, not names**, apart from what the cache, browser history or a data package add.
- Some cache entries have their data already freed and only the URL left. The tool tells you how many.
- Anything the Discord servers hold but your device never downloaded is out of reach. If you can still log in, requesting your data package in Privacy settings is the complete way.
- It was developed against real leftover data from a Windows Discord install. The Windows `.exe` is built and smoke tested by GitHub Actions, so if it breaks on your setup please open an issue. macOS paths and Firefox history have only been tested on synthetic data.

### If the folder is already gone

Look for older copies before giving up: Windows "Previous versions" / File History / System Restore on `%APPDATA%\discord`, the Recycle Bin, backups, or a file recovery tool run on the drive (stop writing to the disk first). Point this tool at whatever you recover.

## Privacy and safety

- No network access. Nothing is uploaded.
- Your original files are never modified. LevelDB files are copied to a temporary folder first (Discord locks them), and that copy is deleted afterwards. The cache is read in place.
- Account tokens are skipped when Local Storage is read and never copied into the results, and anything shaped like a token is scrubbed from every file the tool writes.
- Reports are plain files on your disk. Cached messages belong to other people too, so think before sharing the output folder.

## Run from source

```bash
git clone https://github.com/Swagsy/Discord-Data-Recovery
cd Discord-Data-Recovery
pip install .
discord-data-recovery          # opens the window
```

Python 3.10 or newer. The window needs Tkinter (Debian/Ubuntu: `sudo apt install python3-tk`). The terminal commands work without it.

## Development

```bash
pip install -e ".[test]"
pytest                          # synthetic fixtures only, no real data needed
python tests/make_sample.py sample_profile    # a fake Discord profile to try the tool on
pip install -e ".[build]"
pyinstaller packaging/discord-data-recovery.spec
```

The GitHub Actions workflows run the tests on Windows and Linux and build the executables. Pushing a tag like `v1.0.0` publishes them as a release.

How it works, briefly: Discord is an Electron app, so its data sits in Chromium's storage formats. LevelDB (Local Storage, IndexedDB) and the HTTP cache (block-file and simple-cache) are parsed with a bundled copy of CCL Forensics' open source readers, and the V8 serialised values Vencord writes are decoded with them. The user settings protobuf is read with a small wire-format reader written for this project.

## Credits and license

MIT, see [LICENSE](LICENSE). The LevelDB, IndexedDB, Local Storage and cache parsers in `discord_data_recovery/_vendor` are [ccl_chromium_reader](https://github.com/cclgroupltd/ccl_chromium_reader) and [ccl_simplesnappy](https://github.com/cclgroupltd/ccl_simplesnappy) by CCL Forensics (MIT), included unmodified apart from empty package `__init__` files. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This project is not affiliated with Discord or Vencord.

Btw fuck discord
