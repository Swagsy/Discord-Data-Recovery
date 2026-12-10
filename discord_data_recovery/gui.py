"""A small Tkinter window around the same pipeline the command line uses."""

from __future__ import annotations

import os
import pathlib
import queue
import subprocess
import sys
import threading
import time
import webbrowser

from . import __version__, backup as backup_mod, pipeline, sources


def _open_folder(path: pathlib.Path) -> None:
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(path)])  # noqa: S603,S607
    except OSError:
        webbrowser.open(path.as_uri())


def default_output_root() -> pathlib.Path:
    home = pathlib.Path.home()
    for name in ("Documents", "Desktop"):
        if (home / name).is_dir():
            return home / name
    return home


def main() -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError:
        print("The window needs Tkinter, which is missing here.\n"
              "Linux: install it (Debian/Ubuntu: sudo apt install python3-tk).\n"
              "Or use the command line: discord-data-recovery recover --help", file=sys.stderr)
        return 1

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Could not open a window ({exc}). Use the command line instead: discord-data-recovery recover --help",
              file=sys.stderr)
        return 1

    root.title(f"Discord Data Recovery {__version__}")
    root.geometry("860x700")
    root.minsize(720, 560)
    pad = {"padx": 10, "pady": 4}

    messages: "queue.Queue[tuple[str, object]]" = queue.Queue()
    state = {"busy": False, "last_out": None}
    found = sources.discover()
    entries: list[tuple[str, list[pathlib.Path]]] = [(c.display, c.roots) for c in found]

    ttk.Label(root, text="1. Where is the Discord data?", font=("TkDefaultFont", 11, "bold")).pack(anchor="w", **pad)
    ttk.Label(root, text="Pick what to scan. Folders, zip/7z archives and loose files all work. "
                         "Close Discord first if it is running.", wraplength=800).pack(anchor="w", padx=10)

    frame = ttk.Frame(root)
    frame.pack(fill="x", **pad)
    listbox = tk.Listbox(frame, selectmode="extended", height=7, exportselection=False)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=listbox.yview)
    listbox.configure(yscrollcommand=scroll.set)
    listbox.pack(side="left", fill="x", expand=True)
    scroll.pack(side="left", fill="y")

    def refresh_list() -> None:
        listbox.delete(0, "end")
        for text, _roots in entries:
            listbox.insert("end", text)
        clients = [i for i, (text, _roots) in enumerate(entries) if "(browser)" not in text]
        for i in clients or range(len(entries)):
            listbox.select_set(i)

    refresh_list()

    buttons = ttk.Frame(root)
    buttons.pack(fill="x", **pad)

    def add_folder() -> None:
        chosen = filedialog.askdirectory(title="Choose a Discord or browser folder")
        if chosen:
            entries.append((chosen, [pathlib.Path(chosen)]))
            refresh_list()

    def add_files() -> None:
        chosen = filedialog.askopenfilenames(title="Choose zip/7z archives or LevelDB/cache files")
        for path in chosen:
            entries.append((path, [pathlib.Path(path)]))
        if chosen:
            refresh_list()

    def remove_selected() -> None:
        for i in reversed(listbox.curselection()):
            del entries[i]
        refresh_list()

    ttk.Button(buttons, text="Add folder...", command=add_folder).pack(side="left")
    ttk.Button(buttons, text="Add archive or files...", command=add_files).pack(side="left", padx=6)
    ttk.Button(buttons, text="Remove selected", command=remove_selected).pack(side="left")

    ttk.Label(root, text="2. Where should the results go?", font=("TkDefaultFont", 11, "bold")).pack(anchor="w", **pad)
    out_row = ttk.Frame(root)
    out_row.pack(fill="x", **pad)
    out_var = tk.StringVar(value=str(default_output_root() / f"Discord Recovery {time.strftime('%Y-%m-%d')}"))
    ttk.Entry(out_row, textvariable=out_var).pack(side="left", fill="x", expand=True)

    def browse_out() -> None:
        chosen = filedialog.askdirectory(title="Choose where to save the results")
        if chosen:
            out_var.set(str(pathlib.Path(chosen) / f"Discord Recovery {time.strftime('%Y-%m-%d')}"))

    ttk.Button(out_row, text="Browse...", command=browse_out).pack(side="left", padx=6)

    opts = ttk.Frame(root)
    opts.pack(fill="x", **pad)
    images_var = tk.BooleanVar(value=True)
    extra_var = tk.BooleanVar(value=False)
    msgs_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(opts, text="Save images", variable=images_var).pack(side="left")
    ttk.Checkbutton(opts, text="Also emojis, stickers, embeds", variable=extra_var).pack(side="left", padx=12)
    ttk.Checkbutton(opts, text="Cached messages", variable=msgs_var).pack(side="left")
    excl_row = ttk.Frame(root)
    excl_row.pack(fill="x", **pad)
    ttk.Label(excl_row, text="Skip account ID(s), comma separated (optional):").pack(side="left")
    excl_var = tk.StringVar()
    ttk.Entry(excl_row, textvariable=excl_var, width=40).pack(side="left", padx=6)

    ttk.Label(root, text="3. Run", font=("TkDefaultFont", 11, "bold")).pack(anchor="w", **pad)
    act = ttk.Frame(root)
    act.pack(fill="x", **pad)
    backup_btn = ttk.Button(act, text="Back up raw files first")
    run_btn = ttk.Button(act, text="Recover")
    open_btn = ttk.Button(act, text="Open report", state="disabled")
    backup_btn.pack(side="left")
    run_btn.pack(side="left", padx=8)
    open_btn.pack(side="left")
    progress = ttk.Progressbar(act, mode="indeterminate", length=160)
    progress.pack(side="right")

    log = tk.Text(root, height=14, state="disabled", wrap="word")
    log.pack(fill="both", expand=True, **pad)

    def write(msg: str) -> None:
        log.configure(state="normal")
        log.insert("end", msg + "\n")
        log.see("end")
        log.configure(state="disabled")

    def selected_inputs() -> list[pathlib.Path]:
        picked = listbox.curselection()
        out: list[pathlib.Path] = []
        for i in picked:
            out.extend(entries[i][1])
        return out

    def set_busy(busy: bool) -> None:
        state["busy"] = busy
        for btn in (backup_btn, run_btn):
            btn.configure(state="disabled" if busy else "normal")
        (progress.start if busy else progress.stop)()

    def worker(kind: str, inputs: list[pathlib.Path], out: pathlib.Path, options: pipeline.Options) -> None:
        say = lambda m: messages.put(("log", m))  # noqa: E731
        try:
            if kind == "backup":
                result, skipped = backup_mod.backup(inputs, out.parent, make_zip=True, say=say)
                for item in skipped:
                    say(f"could not copy: {item}")
                if result is None:
                    messages.put(("error", "Nothing was copied: no Discord data was found in the selected "
                                           "folders. If Discord is running, close it completely and try again."))
                    return
                say(f"Backup saved: {result}")
                say("It contains your login token. Keep it private.")
                messages.put(("done_backup", result))
            else:
                summary = pipeline.run(inputs, out, options, say)
                messages.put(("done", summary))
        except Exception as exc:  # noqa: BLE001
            messages.put(("error", f"{type(exc).__name__}: {exc}"))

    def start(kind: str) -> None:
        inputs = selected_inputs()
        if not inputs:
            messagebox.showinfo("Nothing selected", "Pick at least one folder or archive in the list first.")
            return
        out = pathlib.Path(out_var.get()).expanduser()
        excluded = {x.strip() for x in excl_var.get().split(",") if x.strip()}
        options = pipeline.Options(images=images_var.get(), all_images=extra_var.get(),
                                   messages=msgs_var.get(), exclude_accounts=excluded)
        write(f"--- {'Backup' if kind == 'backup' else 'Recovery'} started ---")
        set_busy(True)
        threading.Thread(target=worker, args=(kind, inputs, out, options), daemon=True).start()

    def open_report() -> None:
        out = state["last_out"]
        if out:
            report = pathlib.Path(out) / "report.html"
            if report.exists():
                webbrowser.open(report.as_uri())
            else:
                _open_folder(pathlib.Path(out))

    def poll() -> None:
        try:
            while True:
                kind, payload = messages.get_nowait()
                if kind == "log":
                    write(str(payload))
                elif kind == "error":
                    set_busy(False)
                    write(f"Something went wrong: {payload}")
                    messagebox.showerror("Error", str(payload))
                elif kind == "done_backup":
                    set_busy(False)
                    messagebox.showinfo("Backup done", f"Saved to:\n{payload}\n\nIt contains your login token, keep it private.")
                elif kind == "done":
                    set_busy(False)
                    summary = payload  # type: ignore[assignment]
                    state["last_out"] = summary.outdir
                    for w in summary.warnings:
                        write(f"note: {w}")
                    if summary.nothing_found:
                        messagebox.showwarning("Nothing found", "\n".join(summary.warnings) or "No Discord data found.")
                    else:
                        for key, value in summary.counts.items():
                            write(f"{key}: {value}")
                        open_btn.configure(state="normal")
                        open_report()
        except queue.Empty:
            pass
        root.after(150, poll)

    backup_btn.configure(command=lambda: None if state["busy"] else start("backup"))
    run_btn.configure(command=lambda: None if state["busy"] else start("recover"))
    open_btn.configure(command=open_report)

    if not entries:
        write("No Discord folders were found in the usual places.\n"
              "Use \"Add folder...\" or \"Add archive or files...\" to point at your data.")
    else:
        write(f"Found {len(entries)} place(s) with Discord data. Press Recover to start.")
    write("Tip: copy your Discord folder somewhere safe (or use \"Back up raw files first\") before reopening Discord.")

    poll()
    root.mainloop()
    return 0
