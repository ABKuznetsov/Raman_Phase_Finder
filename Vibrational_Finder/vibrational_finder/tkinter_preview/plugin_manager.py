"""Local plugin management. Read manifests through Finder without importing plugin code."""
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from tempfile import TemporaryDirectory
from vibrational_finder.plugins import github_catalog as github
from vibrational_finder.plugins import retention
import tkinter as tk
import subprocess
from tkinter import filedialog, messagebox, ttk
from zipfile import BadZipFile

from vibrational_finder.tkinter_preview.language import caption, heading, watch
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.interface_model.language import language_plugin, toggle_language, tr
from vibrational_finder.interface_model import plugin_center as center, plugin_author as author
from vibrational_finder.plugins.package_store import (
    BACKGROUND_WORKER_RUNTIME, NUMERICAL_WORKER_RUNTIMES, REFRESH_PRESENTATION, PluginStore,
    inspect_package, read_installed_manifest, read_installed_package,
)
from vibrational_finder.plugins.permissions import TRUSTED_PYTHON, PermissionStore

_ERRORS = (OSError, ValueError, KeyError, BadZipFile, RecursionError, RuntimeError)


def plugin_stores(root):
    return (PluginStore(root / "plugins"),
            PluginStore(root / "plugin-workers" / "background-v1", runtime=BACKGROUND_WORKER_RUNTIME))


def install_reviewed(stores, path, preview, *, expected_id=None, keep_previous=True):
    info = preview.manifest
    store = stores[1] if info.runtime in NUMERICAL_WORKER_RUNTIMES else stores[0]
    for other in stores:
        if other is not store and any(item.id == info.id for item in other.installed()):
            raise ValueError(tr("This ID belongs to another plugin runtime."))
    if expected_id is not None:
        current = next((item for item in store.installed() if item.id == expected_id), None)
        if current is None or info.id != expected_id or current.version == info.version:
            raise ValueError(tr("Choose another version of the selected plugin."))
    return store.install(path, expected_sha256=preview.sha256, keep_previous=keep_previous)


def checked_manifest(store, entry):
    if entry not in store.installed():
        raise ValueError(tr("The selected plugin has changed."))
    manifest, _ = read_installed_package(entry.path)
    if (manifest.id, manifest.version) != (entry.id, entry.version):
        raise ValueError(tr("The selected plugin has changed."))
    return manifest


def _permissions(parent, store, entry):
    info = checked_manifest(store, entry)
    policy = PermissionStore(store.root)
    scope, = info.permissions
    window = tk.Toplevel(parent)
    window.title(tr("Permissions"))
    window.transient(parent)
    frame = ttk.Frame(window, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=f"{info.name} {info.version} · {info.id}", style="Title.TLabel",
              wraplength=560).pack(anchor="w")
    ttk.Label(frame, text=f"ID: {info.identity.digest}", wraplength=560).pack(anchor="w", pady=4)
    if scope == TRUSTED_PYTHON:
        ttk.Label(frame, text=tr("Only trust code you have reviewed. Python plugins can access your files and network. These controls are not a sandbox."),
                  wraplength=555).pack(anchor="w", pady=6)
    trusted = tk.BooleanVar(window, policy.allowed(info.identity, scope))
    ttk.Checkbutton(frame, text=tr("Allow Python code for this build" if scope == TRUSTED_PYTHON
                                   else "Allow ranking Match candidates"), variable=trusted).pack(anchor="w", pady=4)
    decisions = {}
    from vibrational_finder.interface_model.plugin_permissions import permission_labels
    requests = permission_labels(info)
    if requests:
        ttk.Label(frame, text=tr("Additional permissions by method")).pack(anchor="w", pady=6)
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        canvas = tk.Canvas(body, width=555, height=min(230, len(requests)*34), highlightthickness=0,
                           background=ttk.Style(window).lookup(".", "background"))
        scrollbar = ttk.Scrollbar(body, command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(fill="both", expand=True)
        rows = ttk.Frame(canvas)
        canvas.create_window((0, 0), window=rows, anchor="nw")
        rows.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        allowed = policy.allowed_contributions(info.identity)
        for key in requests:
            flag = decisions[key] = tk.BooleanVar(window, key in allowed)
            row = ttk.Frame(rows)
            row.pack(anchor="w")
            ttk.Checkbutton(row, variable=flag).pack(side="left")
            ttk.Label(row, text=requests[key], wraplength=515).pack(side="left")

    def save():
        try:
            if checked_manifest(store, entry).identity != info.identity:
                raise ValueError(tr("The selected plugin has changed."))
            if not trusted.get():
                policy.set_allowed(info.identity, scope, False)
            policy.set_allowed_contributions(info.identity, {k: var.get() for k, var in decisions.items()})
            if trusted.get():
                policy.set_allowed(info.identity, scope, True)
        except _ERRORS as exc:
            messagebox.showerror(tr("Permissions"), str(exc), parent=window)
            return
        window.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(12, 0))
    ttk.Button(buttons, text=tr("Save"), command=save).pack(side="right")
    ttk.Button(buttons, text=tr("Cancel"), command=window.destroy).pack(side="right", padx=5)
    window.bind("<Escape>", lambda _: window.destroy())
    window.wait_visibility()
    window.grab_set()
    parent.wait_window(window)


def _paste_code(parent, review):
    from tkinter.scrolledtext import ScrolledText
    from vibrational_finder.plugin_host.plugin_source import source_package

    editor = tk.Toplevel(parent)
    editor.transient(parent)
    editor.title(tr("Plugin source"))
    hint = tk.StringVar(editor, tr(author.CODE_HINT))
    ttk.Label(editor, textvariable=hint, wraplength=650).pack(fill="x", padx=12, pady=10)
    source = ScrolledText(editor, width=82, height=18, wrap="none", undo=True)
    source.pack(fill="both", expand=True, padx=12)
    scroll = ttk.Scrollbar(editor, orient="horizontal", command=source.xview)
    scroll.pack(fill="x", padx=12)
    source.configure(xscrollcommand=scroll.set)
    buttons = ttk.Frame(editor, padding=10)
    buttons.pack(fill="x")

    def paste(event=None):
        try:
            if editor.tk.call("tk", "windowingsystem") == "aqua":
                # Tk's chunked clipboard reader can split multibyte UTF-8 characters.
                text = subprocess.check_output(["/usr/bin/pbpaste"], encoding="utf-8")
            else:
                text = editor.clipboard_get()
            if text:
                if source.tag_ranges("sel"):
                    source.delete("sel.first", "sel.last")
                source.insert("insert", text)
                source.focus_set()
            else:
                hint.set(tr("Clipboard has no text."))
        except (tk.TclError, OSError, UnicodeError, subprocess.SubprocessError):
            hint.set(tr("Clipboard has no text."))
        return "break"

    def build(install):
        try:
            with source_package(source.get("1.0", "end-1c")) as (path, info):
                if install:
                    if review(path):
                        parent.destroy()
                    return
                target = filedialog.asksaveasfilename(
                    parent=editor, title=tr(author.SAVE_ZIP), initialfile=f"{info.id}-{info.version}.zip",
                    defaultextension=".zip", filetypes=((tr("Plugin ZIP"), "*.zip"),))
                if target:
                    Path(target).write_bytes(path.read_bytes())
                    hint.set(tr("Saved ZIP: {path}").format(path=target))
        except _ERRORS as exc:
            hint.set(str(exc))

    source.bind("<<Paste>>", paste)
    ttk.Button(buttons, text=tr("Paste from clipboard"), command=paste).pack(side="left")
    ttk.Button(buttons, text=tr(author.REVIEW), command=lambda: build(True)).pack(side="right")
    ttk.Button(buttons, text=tr(author.SAVE_ZIP), command=lambda: build(False)).pack(side="right", padx=4)
    ttk.Button(buttons, text=tr("Cancel"), command=editor.destroy).pack(side="right")
    editor.bind("<Escape>", lambda _: editor.destroy())
    editor.wait_visibility()
    editor.grab_set()
    source.focus_set()
    editor.wait_window()
    if parent.winfo_exists():
        parent.grab_set()


def _author_dialog(parent, review):
    selection = author.SDKSelection()
    dialog = tk.Toplevel(parent)
    dialog.title(tr(author.TITLE))
    dialog.transient(parent)
    body = ttk.Frame(dialog, padding=16)
    body.pack(fill="both", expand=True)
    mode = tk.IntVar(dialog, 0)
    instructions = ttk.Label(body, wraplength=585, justify="left")
    controls = ttk.Frame(body)
    controls.pack(fill="x")
    instructions.pack(fill="x", pady=(8, 12))

    def show_mode():
        instructions.configure(text=tr(author.INSTRUCTIONS[mode.get()]))
        if mode.get():
            copy_button.grid_remove()
        else:
            copy_button.grid()

    for i, label in enumerate(author.MODES):
        ttk.Radiobutton(controls, text=tr(label), value=i, variable=mode, command=show_mode).pack(side="left", padx=6)
    group = ttk.LabelFrame(body, text=tr("SDK sections"), padding=10)
    group.pack(fill="x")
    group.columnconfigure((0, 1), weight=1)
    flags = {}

    def toggle(key):
        selection.toggle(key, flags[key].get())
        for name in selection.keys:
            flags[name].set(name in selection.selected)
        flags["full"].set(selection.all_selected)
        count.configure(text=selection.count)
        for button in (copy_button, save):
            button.state(["!disabled" if selection.selected else "disabled"])
        copy_button.configure(text=tr("Copy prompt and SDK"))

    for i, (key, label) in enumerate(zip((*selection.keys, "full"), (*selection.labels, tr("10. All sections")))):
        flags[key] = tk.BooleanVar(dialog, False)
        ttk.Checkbutton(group, text=label, variable=flags[key], command=lambda k=key: toggle(k)).grid(
            row=i % 5, column=i // 5, padx=6, pady=3, sticky="w")
    options = ttk.Frame(body)
    options.pack(fill="x", pady=12)
    count = ttk.Label(options)
    count.pack(side="left")
    languages = ttk.Combobox(options, state="readonly", width=13, values=selection.language_names)
    languages.current(author.LANGUAGES.index(selection.language))
    languages.pack(side="right")
    ttk.Label(options, text=tr("Documentation language")).pack(side="right", padx=6)
    actions = ttk.Frame(body)
    actions.pack(fill="x")
    actions.columnconfigure(1, weight=1)
    answer = None

    def change_language(_event):
        selection.language = author.LANGUAGES[languages.current()]
        copy_button.configure(text=tr("Copy prompt and SDK"))

    def copy_sdk():
        try:
            text = selection.prompt()
            parent.clipboard_clear()
            parent.clipboard_append(text)
        except (OSError, ValueError, tk.TclError) as exc:
            messagebox.showerror(dialog.title(), tr("Could not copy SDK: {error}").format(error=exc), parent=dialog)
        else:
            copy_button.configure(text=tr("Prompt and SDK copied"))

    def accept():
        nonlocal answer
        answer = selection
        dialog.destroy()

    languages.bind("<<ComboboxSelected>>", change_language)
    copy_button = ttk.Button(actions, command=copy_sdk)
    copy_button.grid(row=0, column=0)
    ttk.Button(actions, text=tr("Close"), command=dialog.destroy).grid(row=0, column=2, padx=6)
    save = ttk.Button(actions, text=tr("Save SDK…"), command=accept)
    save.grid(row=0, column=3)
    def open_zip():
        path = filedialog.askopenfilename(parent=dialog, filetypes=((tr("Plugin ZIP"), "*.zip"),))
        if path and review(Path(path)):
            dialog.destroy()

    ready = ttk.LabelFrame(body, text=tr("Plugin ready"), padding=8)
    ready.pack(fill="x", pady=(12, 0))
    ttk.Button(ready, text=tr(author.ZIP_BUTTON), command=open_zip).pack(side="left", expand=True, fill="x")
    ttk.Button(ready, text=tr(author.CODE_BUTTON), command=lambda: _paste_code(dialog, review)).pack(
        side="left", expand=True, fill="x")
    toggle("full")
    show_mode()
    dialog.bind("<Escape>", lambda _: dialog.destroy())
    dialog.bind("<Return>", lambda _: save.invoke())
    dialog.update_idletasks()
    dialog.minsize(dialog.winfo_reqwidth(), dialog.winfo_reqheight())
    dialog.wait_visibility()
    dialog.grab_set()
    dialog.wait_window()
    return answer


def open_manager(parent, *, libraries=None):
    window = tk.Toplevel(parent)
    watch(window, "title", lambda w: w.title(tr("Plugin center") + " · Raman"))
    window.minsize(760, 380)
    window.transient(parent)
    stores = plugin_stores(app_data_root())
    pane = ttk.Frame(window, padding=14)
    pane.pack(fill="both", expand=True)
    top = ttk.Frame(pane)
    top.pack(fill="x", pady=(0, 10))
    lang = ttk.Combobox(top, state="readonly", values=("English", "Русский"), width=13)
    lang.pack(side="right")
    caption(ttk.Label(top), "Language").pack(side="right", padx=8)
    if libraries:
        line = ttk.Frame(pane)
        line.pack(fill="x", pady=(0, 8))
        caption(ttk.Button(line, command=libraries), "Additional Raman databases").pack(side="left")
        ttk.Label(line, text="WURM · Oulu CRD · OpenSpecy").pack(side="left", padx=8)
    entries = {}
    listing = ttk.Frame(pane)
    listing.pack(fill="both", expand=True)
    columns = center.COLUMNS
    table = ttk.Treeview(listing, columns=columns, show="headings", selectmode="browse", height=11)
    for name, width in zip(columns, (300, 85, 130, 155, 158)):
        heading(table, name, name)
        table.column(name, width=width, stretch=name == "Plugin", anchor="w" if name == "Plugin" else "center")
    bar = ttk.Scrollbar(listing, command=table.yview)
    table.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    table.pack(fill="both", expand=True)
    detail = tk.StringVar(window)
    ttk.Label(pane, textvariable=detail, wraplength=675, style="Muted.TLabel").pack(fill="x", pady=8)
    status = tk.StringVar(window)
    ttk.Label(pane, textvariable=status, wraplength=720).pack(fill="x", pady=(0, 5))
    controls = ttk.Frame(pane)
    controls.pack(fill="x")
    buttons = {}

    language_busy = False
    latest = None
    catalog = None

    def language_selected():
        return table.selection() == ("language",)

    def progress(busy):
        nonlocal language_busy
        language_busy = busy
        lang.state(["disabled" if busy else "!disabled"])
        show()

    def selected():
        ids = table.selection()
        return entries.get(ids[0]) if ids else None

    def show(_event=None):
        row = selected()
        for key in ("update", "toggle", "rollback", "permissions", "remove"):
            buttons[key].state(["!disabled" if row else "disabled"])
        if language_selected() or table.selection() == ("qt",):
            if center.can_restore("ru" if language_selected() else "qt"):
                buttons["rollback"].state(["!disabled"])
        if table.selection() == ("qt",):
            buttons["toggle"].state(["!disabled"])
            buttons["toggle"].configure(text=tr("Disable" if center.qt_enabled() else "Enable"))
            detail.set(tr("Qt and Russian are included. Qt may require additional Python libraries.") +
                       " " + tr("The desktop interface changes on the next launch."))
            return
        if language_selected():
            pack = language_plugin()
            buttons["toggle"].state(["disabled" if language_busy else "!disabled"])
            buttons["toggle"].configure(text=pack.action)
            detail.set(tr("Preparing Russian translation…") if language_busy else pack.description)
            return
        if not row:
            detail.set(tr("Select a plugin or install a ZIP archive."))
            return
        store, entry, info = row
        buttons["toggle"].configure(text=tr("Disable" if entry.enabled else "Enable"))
        if not entry.previous:
            buttons["rollback"].state(["disabled"])
        if not info:
            buttons["permissions"].state(["disabled"])
            detail.set(entry.id + " · " + tr("Cannot verify plugin metadata."))
        else:
            detail.set(f"{entry.id} · {info.author} · API {info.api_version} · {info.runtime}\n"
                       + ", ".join(f"{slot}: {key}" for slot, key in info.contributions)[:450])

    def refresh(focus=None):
        builtin = table.selection()[0] if table.selection() and not selected() and focus is None else None
        table.delete(*table.get_children())
        entries.clear()
        for store in stores:
            try:
                plugins = store.installed()
            except _ERRORS as exc:
                messagebox.showerror(tr("Plugins"), str(exc), parent=window)
                continue
            policy = PermissionStore(store.root)
            for entry in plugins:
                info = None
                try:
                    manifest = read_installed_manifest(entry.path)
                    if (manifest.id, manifest.version) == (entry.id, entry.version):
                        info = manifest
                except _ERRORS:
                    pass
                iid = table.insert("", "end", values=(info.name if info else entry.id,
                                    "☑" if entry.enabled else "☐", center.permissions_text(info, policy),
                                    entry.version, center.available_version(latest, entry.id, entry.version)))
                entries[iid] = (store, entry, info)
                if entry.id == focus:
                    table.selection_set(iid)
                    table.see(iid)
        pack = language_plugin()
        lang.current(int(pack.enabled))
        table.insert("", "end", iid="language", values=(pack.name, "☑" if pack.enabled else "☐",
                     tr("Built in") if pack.installed else "—", pack.version if pack.installed else "—",
                     center.available_version(latest, pack.id, pack.version)))
        version = center.qt_version()
        table.insert("", "end", iid="qt", values=("Raman · Qt", "☑" if center.qt_enabled() else "☐",
                     tr("Built in") if version != "—" else "—", version, center.available_version(latest, "raman.qt", version)))
        if not table.selection():
            table.selection_set(builtin or next(iter(entries), "language"))
        show()

    def install(expected_id):
        file = filedialog.askopenfilename(parent=window, filetypes=((tr("Plugin ZIP"), "*.zip"),))
        if not file:
            return None
        return review(Path(file), expected_id)

    def ask_keep(prompt):
        return messagebox.askyesnocancel(tr("Plugins"), prompt, parent=window, default="yes")

    def finish_zip(release, path):
        retention.finish_download(release, path, lambda prompt:
                                  messagebox.askyesno(tr("Plugins"), prompt, parent=window, default="no"))

    def review(path, expected_id, source=""):
        preview = inspect_package(path)
        info = preview.manifest
        if expected_id and info.id != expected_id:
            raise ValueError(tr("Choose another version of the selected plugin."))
        old = next((p for store in stores for p in store.installed() if p.id == info.id), None)
        version = f"{old.version} → {info.version}" if old else info.version
        prompt = (f"{info.name} · {version}\n{info.id} · {info.author}\n{info.runtime}\n"
                  + ", ".join(info.permissions) + "\n\n" + tr("Install this build without granting new permissions?"))
        if source:
            prompt += "\n" + source
        if stores[0].shared_root:
            prompt += "\n" + tr("The files will be installed for all users. Each user manages permissions separately.")
        if not messagebox.askyesno(tr("Plugins"), prompt, parent=window, default="no"):
            return None
        store = stores[1] if info.runtime in NUMERICAL_WORKER_RUNTIMES else stores[0]
        keep = retention.previous_build(store, old, info.version, ask_keep)
        if keep is None:
            return None
        entry = install_reviewed(stores, path, preview, expected_id=expected_id, keep_previous=keep)
        if info.activation == REFRESH_PRESENTATION:
            status.set(tr("Approved plugin panels and commands appear automatically."))
        elif source:
            status.set(tr("Restart Raman to apply the plugin change."))
        return entry.id

    def action(key):
        row = selected()
        if (key == "language" or key == "toggle" and language_selected()) and not language_busy:
            toggle_language(window.after, lambda error: messagebox.showerror(tr("Plugins"), error, parent=window),
                            progress)
            lang.current(int(language_plugin().enabled))
            return
        focus = row[1].id if row else None
        try:
            if key == "rollback" and not row:
                builtin = "ru" if language_selected() else "qt"
                if center.can_restore(builtin) and messagebox.askyesno(
                        tr("Plugin center"), retention.desktop_question(builtin), parent=window):
                    github.restore(builtin)
                    status.set(tr("Restart Raman to apply the plugin change."))
            elif key == "toggle" and table.selection() == ("qt",):
                notice = center.toggle_qt()
                if notice:
                    messagebox.showinfo(tr("Shell"), notice, parent=window)
            elif key == "install" or (key == "update" and row):
                focus = install(focus if key == "update" else None) or focus
            elif row:
                store, entry, info = row
                if entry not in store.installed():
                    raise ValueError(tr("The selected plugin has changed."))
                if key == "permissions":
                    _permissions(window, store, entry)
                elif key == "toggle":
                    store.set_enabled(entry.id, not entry.enabled)
                elif key in ("rollback", "remove"):
                    question = (tr("Remove plugin? Data and settings will be kept.") if key == "remove"
                                else tr("Restore version") + f" {entry.previous}?")
                    if key == "remove" and store.shared_root:
                        question = tr("Remove from this profile? Shared files will remain installed.")
                    if messagebox.askyesno(tr("Plugins"), f"{entry.id}\n{question}", parent=window, default="no"):
                        if entry not in store.installed():
                            raise ValueError(tr("The selected plugin has changed."))
                        if key == "rollback":
                            store.rollback(entry.id)
                        else:
                            store.uninstall(entry.id)
        except _ERRORS as exc:
            messagebox.showerror(tr("Plugins"), str(exc), parent=window)
        refresh(focus)

    def online_task(message, task, complete):
        results = SimpleQueue()

        def run():
            try:
                results.put((task(), ""))
            except Exception as exc:
                results.put((None, str(exc) or type(exc).__name__))

        def poll():
            try:
                result, error = results.get_nowait()
            except Empty:
                window.after(75, poll)
                return
            online.state(["!disabled"])
            status.set(error)
            if not error:
                try:
                    complete(result)
                except _ERRORS as exc:
                    status.set(str(exc))

        online.state(["disabled"])
        status.set(message)
        Thread(target=run, daemon=True, name="Raman plugin catalog").start()
        window.after(75, poll)

    def show_versions(versions):
        nonlocal latest
        latest = versions
        ids = {iid: entry.id for iid, (_, entry, _) in entries.items()}
        ids.update(language="raman.ru", qt="raman.qt")
        for iid, ident in ids.items():
            current = table.set(iid, columns[3])
            table.set(iid, columns[4], center.available_version(versions, ident, current))
        status.set("\n".join(versions.errors))

    def browse(versions):
        show_versions(versions)
        installed = center.installed_versions(entry for _, entry, _ in entries.values())
        choices = center.offers(versions.latest, installed)
        if not choices:
            status.set(center.catalog_status(versions))
            return
        picker = tk.Toplevel(window)
        picker.title(tr("Plugin center"))
        picker.transient(window)
        picker.grab_set()
        ttk.Label(picker, text=tr("Choose a plugin to download")).pack(anchor="w", padx=12, pady=8)
        box = ttk.Combobox(picker, state="readonly", width=56,
                           values=[center.catalog_label(item, installed) for item in choices])
        box.pack(padx=12)
        box.current(0)

        def choose():
            release = choices[box.current()]
            picker.destroy()

            def download():
                with TemporaryDirectory() as folder:
                    return catalog.download(release, Path(folder) / "plugin.zip").read_bytes()

            def stage(data):
                with TemporaryDirectory() as folder:
                    path = Path(folder) / "plugin.zip"
                    path.write_bytes(data)
                    if release.id in github.DESKTOP:
                        if messagebox.askyesno(tr("Plugin center"), center.catalog_label(release, installed)
                                + "\n" + tr("Apply this plugin after restart?"), parent=window, default="no"):
                            if not github.activate(release, path, ask=ask_keep):
                                return
                            finish_zip(release, path)
                            status.set(tr("Restart Raman to apply the plugin change."))
                            refresh()
                    else:
                        current = center.installed_versions(p for store in stores for p in store.installed())
                        if not center.offers({release.id: release}, current):
                            raise ValueError(tr("No updates"))
                        focus = review(path, release.id if release.id in current else None, release.url)
                        if focus:
                            github.remember(release)
                            finish_zip(release, path)
                            refresh(focus)

            online_task(tr("Downloading plugin…"), download, stage)

        ttk.Button(picker, text=tr("Download plugin"), command=choose).pack(side="right", padx=12, pady=12)
        ttk.Button(picker, text=tr("Cancel"), command=picker.destroy).pack(side="right")

    def repositories():
        if online.instate(["disabled"]):
            return
        from vibrational_finder.plugins.online_catalog import OnlineCatalog
        try:
            if not isinstance(OnlineCatalog.from_environment(), github.GitHubCatalog):
                status.set(tr("Downloads unavailable."))
                return
            urls = github.source_text()
        except _ERRORS as exc:
            status.set(str(exc))
            return
        editor = tk.Toplevel(window)
        editor.title(tr("Repositories…"))
        editor.transient(window)
        editor.grab_set()
        ttk.Label(editor, text=tr(center.SOURCE_HINT), wraplength=500).pack(padx=12, pady=10)
        field = tk.Text(editor, height=8, width=65, wrap="none")
        field.pack(fill="both", expand=True, padx=12)
        field.insert("1.0", urls)
        field.focus_set()

        def save():
            try:
                github.save_sources(field.get("1.0", "end"))
            except _ERRORS as exc:
                messagebox.showerror(tr("Repositories…"), str(exc), parent=editor)
                return
            editor.destroy()
            check_updates()

        ttk.Button(editor, text=tr("Save"), command=save).pack(side="right", padx=12, pady=10)
        ttk.Button(editor, text=tr("Cancel"), command=editor.destroy).pack(side="right")

    def check_updates(*, automatic=False):
        nonlocal catalog
        from vibrational_finder.plugins.online_catalog import OnlineCatalog
        if online.instate(["disabled"]):
            return
        try:
            catalog = catalog or OnlineCatalog.from_environment()
        except ValueError as exc:
            show_versions(center.CatalogVersions({}, {}, (str(exc),)))
            return
        if catalog is None:
            error = tr("Online catalog unavailable: no trusted catalog configured, or offline mode is active.")
            show_versions(center.CatalogVersions({}, {}, (error,)))
            return
        online_task(tr("Checking plugin catalog…"), partial(center.display_versions, catalog, automatic=automatic),
                    show_versions if automatic else browse)

    window.check_updates = check_updates

    def export_sdk():
        from vibrational_finder.plugin_host.author_sdk import render_plugin_author_sdk, sdk_filename

        def review_local(path):
            try:
                focus = review(path, None)
                if focus:
                    refresh(focus)
                return focus
            except _ERRORS as exc:
                messagebox.showerror(tr("Plugins"), str(exc), parent=window)
                return None

        selection = _author_dialog(window, review_local)
        if selection is None:
            return
        filename = sdk_filename(selection.selected)
        path = filedialog.asksaveasfilename(parent=window, title=tr("Save Raman plugin SDK"),
                                            initialfile=filename, defaultextension=".txt",
                                            filetypes=((tr("Text files"), "*.txt"),))
        if not path:
            return
        try:
            Path(path).write_text(render_plugin_author_sdk(selection.selected, language=selection.language), encoding="utf-8")
        except (OSError, ValueError) as exc:
            status.set(tr("Could not save plugin SDK: {error}").format(error=exc))
        else:
            status.set(tr("Saved plugin SDK to {path}").format(path=path))

    for key, label in (("install", "Install from file…"), ("update", "Update from file…"), ("permissions", "Permissions…"),
                       ("toggle", "Enable"), ("rollback", "Roll back"), ("remove", "Remove…")):
        target = top if key in ("install", "update") else controls
        buttons[key] = ttk.Button(target, command=lambda k=key: action(k))
        if key == "install":
            buttons[key].state(["selected"])
        if key != "toggle":
            caption(buttons[key], label)
        buttons[key].pack(side="left", padx=(0, 4))
    online = caption(ttk.Button(top, command=check_updates), "Check for updates…")
    online.pack(side="left")
    caption(ttk.Button(top, command=repositories), "Repositories…").pack(side="left")
    sdk = caption(ttk.Button(controls, command=export_sdk), "Create your own plugin")
    sdk.pack(side="left")
    caption(ttk.Button(controls, command=window.destroy), "Close").pack(side="right")

    def cell(event):
        item = table.identify_row(event.y)
        column = table.identify_column(event.x)
        if item and column in ("#2", "#3"):
            table.selection_set(item)
            table.focus(item)
            if column == "#2":
                action("toggle")
            elif selected() and selected()[2]:
                action("permissions")
            return "break"

    table.bind("<Button-1>", cell)
    table.bind("<space>", lambda _: action("toggle"))
    lang.bind("<<ComboboxSelected>>", lambda _: action("language")
              if lang.current() != int(language_plugin().enabled) else None)
    table.bind("<<TreeviewSelect>>", show)
    window.bind("<Escape>", lambda _: window.destroy())
    watch(window, "rows", lambda _: refresh())
    if center.automatic_checks():
        window.after_idle(lambda: check_updates(automatic=True))
    return window
