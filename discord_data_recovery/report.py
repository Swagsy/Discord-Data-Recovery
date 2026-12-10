"""Human readable reports: a searchable HTML page and a short markdown summary."""

from __future__ import annotations

import html
import pathlib

from .util import scrub

_CSS = """
body{font:14px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#1e1f22;color:#dbdee1}
header{padding:18px 28px;background:#2b2d31;border-bottom:1px solid #111}
h1{margin:0 0 4px;font-size:22px} h2{margin:34px 0 8px;font-size:17px}
main{padding:8px 28px 60px;max-width:1500px}
table{border-collapse:collapse;width:100%;background:#2b2d31;font-size:13px}
th,td{padding:5px 9px;text-align:left;border-bottom:1px solid #1e1f22;vertical-align:middle}
th{position:sticky;top:0;background:#313338;font-weight:600}
a{color:#8ab4ff;text-decoration:none} a:hover{text-decoration:underline}
img.t{width:32px;height:32px;border-radius:50%;object-fit:cover;background:#111}
input.f{margin:6px 0;padding:6px 10px;width:320px;background:#1e1f22;color:#dbdee1;border:1px solid #444;border-radius:4px}
.muted{color:#949ba4} .warn{background:#4a3b1c;padding:8px 12px;border-radius:4px;margin:4px 0}
.stats span{display:inline-block;background:#313338;padding:4px 10px;margin:3px 6px 3px 0;border-radius:4px}
.pill{font-size:11px;padding:1px 6px;border-radius:9px;background:#3b3d44}
"""

_JS = """
document.querySelectorAll('input.f').forEach(function(box){
  box.addEventListener('input', function(){
    var q = box.value.toLowerCase();
    box.nextElementSibling.querySelectorAll('tbody tr').forEach(function(tr){
      tr.style.display = tr.textContent.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
    });
  });
});
"""


def _e(value) -> str:
    return html.escape(scrub(str(value))) if value not in (None, "") else ""


def _link(url: str, text: str) -> str:
    if url and not url.startswith(("https://", "http://", "messages/", "images/")):
        return _e(text)
    return f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{_e(text)}</a>' if url else ""


def _img(path: str) -> str:
    return f'<a href="{html.escape(path, quote=True)}"><img class="t" loading="lazy" src="{html.escape(path, quote=True)}"></a>' if path else ""


def _table(title: str, headers: list[str], rows: list[list[str]], note: str = "") -> str:
    if not rows:
        return ""
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    note_html = f'<div class="muted">{_e(note)}</div>' if note else ""
    return (f"<h2>{_e(title)} <span class='muted'>({len(rows)})</span></h2>{note_html}"
            f'<input class="f" placeholder="filter ...">'
            f"<div style='overflow-x:auto'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def write_html(path: pathlib.Path, model: dict, counts: dict) -> None:
    parts = ["<!doctype html><html><head><meta charset='utf-8'><title>Discord Data Recovery report</title>"
             f"<style>{_CSS}</style></head><body>"]
    parts.append("<header><h1>Discord Data Recovery</h1><div class='muted'>Everything below was read from "
                 "files already on this device. Nothing was sent anywhere.</div></header><main>")
    parts.append("<div class='stats'>" + "".join(f"<span><b>{v}</b> {_e(k)}</span>" for k, v in counts.items() if v) + "</div>")
    for w in model["warnings"]:
        parts.append(f"<div class='warn'>{_e(w)}</div>")
    if model["accounts"]:
        parts.append(_table("Accounts found", ["ID", "Username", "Included", "Last signed in"], [
            [_e(a["id"]), _e(a["username"]), "yes" if a["included"] else "no (excluded)",
             "yes" if a["last_signed_in"] else ""] for a in model["accounts"]]))

    parts.append(_table("Servers", ["", "Name", "Status", "Accounts", "#", "Folder", "Last visited", "Open", "Invite codes"], [[
        _img(g.get("icon_file", "")), _e(g["name"] or "(name not recovered)") + f"<br><span class='muted'>{_e(g['guild_id'])}</span>",
        f"<span class='pill'>{_e(g['status'])}</span>", _e(", ".join(sorted(g["accounts"]))),
        _e(g["list_position"]), _e(g["folder"]), _e(g["last_visited"]),
        _link(f"https://discord.com/channels/{g['guild_id']}", "open") +
        (" " + _link(f"https://discord.com/channels/{g['guild_id']}/{g['last_channel_id']}", "last channel") if g["last_channel_id"] else ""),
        " ".join(_link(f"https://discord.gg/{c}", c) for c in g["invite_codes"]),
    ] for g in model["guilds"]], "Open links only work for servers you are still in. Invite codes come from the cache and may have expired."))

    parts.append(_table("Group DMs", ["", "Name", "Status", "Accounts", "Open"], [[
        _img(g.get("icon_file", "")), _e(g["name"] or "(no name)") + f"<br><span class='muted'>{_e(g['channel_id'])}</span>",
        f"<span class='pill'>{_e(g['status'])}</span>", _e(", ".join(sorted(g["accounts"]))),
        _link(f"https://discord.com/channels/@me/{g['channel_id']}", "open"),
    ] for g in model["groups"]]))

    parts.append(_table("People", ["", "Username", "Name", "Relation", "DM rank", "Note / bio", "Profile", "ID"], [[
        _img(p.get("avatar_file", "")), _e(p["username"]), _e(p["display_name"]), _e(p["relation"]),
        _e(p["dm_rank"] if p["dm_rank"] is not None else ""), _e((p["note"] or p["bio"])[:120]),
        _link(p["profile_url"], "profile"), _e(p["user_id"]),
    ] for p in model["people"]], "DM rank 1 is the person you messaged most when Discord last saved it. "
        "Profile links open in your own Discord login."))

    parts.append(_table("Invite codes found in the cache", ["Server", "Code", "Channel", "Members", "Expires"], [[
        _e(i.get("guild_name")), _link(f"https://discord.gg/{i['code']}", i["code"]), _e(i.get("channel_name")),
        _e(i.get("members")), _e(i.get("expires_at")),
    ] for i in model["invites"]]))

    by_channel: dict[str, int] = {}
    for m in model["messages"]:
        by_channel[m["channel_id"]] = by_channel.get(m["channel_id"], 0) + 1
    from .pipeline import _channel_label  # local import avoids a cycle at module load
    from .util import safe_name
    def transcript(cid: str) -> str:
        rel = f"messages/{safe_name(_channel_label(model, cid), 50)}__{cid}.txt"
        # With --no-messages no transcripts are written, so there is nothing to link to.
        return _link(rel, "transcript") if (path.parent / rel).is_file() else ""

    parts.append(_table("Cached message history", ["Channel", "Messages", "File"], [[
        _e(_channel_label(model, cid)), _e(n), transcript(cid)]
        for cid, n in sorted(by_channel.items(), key=lambda kv: -kv[1])]))

    parts.append(_table("Browser history", ["Last visit", "Server", "Channel / DM", "Visits", "Link"], [[
        _e(h["last_visit"]), _e(h["server_name"]), _e(h["channel_name"]), _e(h["visits"]), _link(h["url"], "open")]
        for h in model["history_pages"] if h["server_name"] or h["channel_name"]],
        "Names come from page titles in your browser history."))
    parts.append(_table("Unsent drafts", ["Account", "Channel", "Time", "Text"], [[
        _e(d["account"]), _e(d["channel_id"]), _e(d["time"]), _e(d["text"])] for d in model["drafts"]]))
    parts.append(_table("Notification log", ["Time", "Title", "Body"], [[
        _e(n["time"]), _e(n["title"]), _e(n["body"])] for n in model["notifications"]]))
    parts.append(_table("Channel summaries", ["Channel", "Topic", "Summary", "From", "To"], [[
        _e(s["channel_id"]), _e(s["topic"]), _e(s["summary"]), _e(s["from"]), _e(s["to"])] for s in model["summaries"]]))
    parts.append(f"</main><script>{_JS}</script></body></html>")
    path.write_text("".join(parts), encoding="utf-8")


def write_summary(path: pathlib.Path, model: dict, counts: dict, names: dict) -> None:
    lines = ["# Discord Data Recovery results", ""]
    for key, value in counts.items():
        lines.append(f"- {key}: {value}")
    lines += ["", "## Files", "",
              "- `report.html`: open this first. Searchable tables with icons and avatars.",
              "- `servers.csv`, `group_dms.csv`, `people.csv`, `friend_ids.txt`: the lists themselves.",
              "- `messages/` and `messages.csv`: message history that was cached (only what Discord happened to load).",
              "- `invites.csv`: invite codes found in the cache (they may have expired).",
              "- `drafts.csv`, `notification_log.csv`, `channel_summaries.csv`, `login_sessions.csv`, `search_history.csv`.",
              "- `images/`: avatars, server icons, attachments and more. `images_manifest.csv` says where each came from.",
              "- `recovery.json`: everything in one file. Tokens and other secrets are never included.", ""]
    if model["excluded"]:
        lines += ["## Excluded accounts", "",
                  "Excluded: " + ", ".join(f"{names.get(a) or a} ({a})" for a in model["excluded"]),
                  "Per-account data for them was skipped. The HTTP cache cannot be split by account, "
                  "so cached images and messages may still include their activity.", ""]
    if model["warnings"]:
        lines += ["## Notes", ""] + [f"- {scrub(w)}" for w in model["warnings"]] + [""]
    lines += ["## What this cannot recover", "",
              "Block lists and who blocked you, full message history, and anything Discord only keeps on its servers.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
