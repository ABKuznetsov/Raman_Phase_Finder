"""Tk update window. No dependencies outside the standard library."""
import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.scrolledtext import ScrolledText

from vibrational_finder import component_updates as updates
from vibrational_finder.component_updates import text, title


class UpdateWindow:
    def __init__(self, root, plugins=None):
        self.plugins = plugins
        self.root = root
        self.window = None
        self.controller = updates.Controller(root.after, self.present)

    def present(self):
        c = self.controller
        if not self.window:
            win = self.window = tk.Toplevel(self.root)
            win.title(text("Raman updates", "Обновления Raman"))
            win.transient(self.root)
            win.protocol("WM_DELETE_WINDOW", self.close)
            win.bind("<Escape>", lambda _: self.close())
            body = ttk.Frame(win, padding=16)
            body.pack(fill="both", expand=True)
            self.tabs = ttk.Notebook(body)
            self.tabs.pack(fill="both", expand=True)
            self.views = {}
            for part in updates.PARTS:
                page = ttk.Frame(self.tabs, padding=12)
                self.tabs.add(page, text=title(part))
                version = ttk.Label(page, font="TkHeadingFont")
                version.pack(anchor="w", pady=(0, 10))
                notes = ScrolledText(page, font="TkDefaultFont", width=63, height=10,
                                     wrap="word", padx=8, pady=8, relief="flat")
                notes.pack(fill="both", expand=True)
                row = ttk.Frame(page)
                row.pack(fill="x", pady=(12, 0))
                buttons = []
                for action, label in (("install", text("Install", "Установить")),
                                      ("rollback", text("Roll back", "Откатить")),
                                      ("reset", text("Restore bundled", "Вернуть встроенную"))):
                    if part == "plugins":
                        if action != "install":
                            continue
                        label = text("Open catalog", "Открыть каталог")
                    button = ttk.Button(row, text=label, command=lambda p=part, a=action: self.activate(p, a))
                    button.pack(side="right" if action == "install" else "left", padx=2)
                    buttons.append(button)
                self.views[part] = version, notes, buttons
            self.status = ttk.Label(body, wraplength=500)
            self.status.pack(anchor="w", pady=(10, 4))
            self.bar = ttk.Progressbar(body, mode="indeterminate")
            self.bar.pack(fill="x")
            self.auto = tk.BooleanVar(win, updates.preferences().get("startup", True))
            ttk.Checkbutton(body, text=text("Check on startup once a day", "Проверять при запуске раз в сутки"),
                            variable=self.auto, command=self.toggle).pack(anchor="w", pady=10)
            bottom = ttk.Frame(body)
            bottom.pack(fill="x")
            self.retry = ttk.Button(bottom, text=text("Check again", "Проверить снова"), command=c.check)
            self.retry.pack(side="left")
            self.later = ttk.Button(bottom, command=self.close)
            self.later.pack(side="right")
        if c.offers and not c.busy and not c.status:
            self.tabs.select(list(self.views).index(next(iter(c.offers))))
        for part, (version, notes, buttons) in self.views.items():
            info, detail, install, previous, reset = c.view(part)
            version.configure(text=info)
            notes.configure(state="normal")
            notes.delete("1.0", "end")
            notes.insert("end", detail)
            notes.configure(state="disabled")
            if part == "plugins":
                buttons[0].state(["!disabled" if install else "disabled"])
                continue
            buttons[1].configure(text=text("Roll back", "Откатить") + (" " + previous if previous else ""))
            for button, enabled in zip(buttons, (install, previous, reset)):
                button.state(["!disabled" if enabled else "disabled"])
        self.status.configure(text=c.status or updates.hint(c))
        if c.pending or c.busy:
            self.bar.start()
        else:
            self.bar.stop()
        self.retry.state(["disabled" if c.pending or c.busy else "!disabled"])
        self.later.configure(text=text("Later", "Позже") if c.offers else text("Close", "Закрыть"))
        self.later.state(["disabled" if c.busy else "!disabled"])
        self.window.lift()

    def toggle(self):
        try:
            updates.save(startup=self.auto.get())
        except OSError as exc:
            self.auto.set(not self.auto.get())
            self.status.configure(text=str(exc))

    def activate(self, part, action):
        if part == "plugins":
            self.close()
            if self.plugins:
                self.plugins(browse=True)
            else:
                from .plugin_manager import open_manager
                open_manager(self.root).check_updates()
            return
        if action == "install" or messagebox.askokcancel(title(part), updates.confirmation(action), parent=self.window):
            keep = True
            if action == "install" and isinstance(self.controller.offers.get(part), updates.Release):
                if question := updates.retention_question(part):
                    keep = messagebox.askyesnocancel(title(part), question, parent=self.window)
                    if keep is None:
                        return
            self.controller.change(part, action, keep_previous=keep)

    def close(self):
        if not self.controller.busy:
            self.controller.cancel()
            self.window.destroy()
            self.window = None
