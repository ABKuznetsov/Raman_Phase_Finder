"""First-run and optional component selection. Needs only the shipped Python and Tk."""
from pathlib import Path
import os
import re
import sys
from time import monotonic

from setup_runtime import PackageConflictError, PackageNetworkError, PackageSetupError, SharedPythonError, packaged_wheels
from vibrational_finder.apps.distribution import offline
from vibrational_finder.apps.frontend_startup import read_worker_limit
from vibrational_finder.metadata import HOST_VERSION

OPTIONS = ("qt", "scipy", "numpy", "formats", "ru")
REQUIRES = {"qt": {"scipy", "numpy"}, "scipy": {"numpy"}, "formats": {"scipy", "numpy"}}
QT_SETUP_NEEDED = "Qt libraries are missing or incompatible. Continue with Qt to install them, or select Tk to work without downloads."


def system_language() -> str:
    """Use the current user's display language each time the wizard opens."""
    if sys.platform == "win32":
        import ctypes

        try:
            get_language = ctypes.windll.kernel32.GetUserDefaultUILanguage
            get_language.argtypes = ()
            get_language.restype = ctypes.c_ushort
            # The low ten bits of LANGID identify the primary language.
            return "ru" if (get_language() & 0x03FF) == 0x19 else "en"
        except (AttributeError, OSError):
            return "en"
    if sys.platform == "darwin":
        import subprocess

        # Finder can pass an English POSIX locale on a Russian desktop.
        try:
            languages = subprocess.check_output(
                ["/usr/bin/defaults", "read", "-g", "AppleLanguages"],
                text=True, stderr=subprocess.DEVNULL, timeout=2,
            )
            first = re.search(r"[A-Za-z]+", languages)
            if first:
                return "ru" if first.group().lower() == "ru" else "en"
        except (OSError, subprocess.SubprocessError):
            pass
    import locale

    language = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or
                os.environ.get("LANG") or locale.getlocale()[0] or "")
    primary = language.split(".")[0].replace("-", "_").split("_")[0]
    return "ru" if primary.lower() == "ru" else "en"


def setup_messages(root: Path, sci: Path) -> dict[str, str]:
    if system_language() != "ru":
        return {}
    from vibrational_finder.interface_model.language import load_messages

    try:
        local = (root.parent / f"Raman-ru-{HOST_VERSION}.zip").is_file()
        return load_messages(root, sci, acquire=local)
    except (OSError, ValueError):
        return {}  # Keep the whole wizard usable in English if the translation is unavailable.


def _download_options() -> set[str]:
    """Probe the PyPI indexes used by pip without fetching packages."""
    from http.client import HTTPException
    from urllib.request import Request, urlopen

    def reachable(url):
        try:
            with urlopen(Request(url, method="HEAD"), timeout=3) as response:
                return response.status == 200 and response.geturl().startswith("https://")
        except (OSError, HTTPException, ValueError):
            return False

    if offline() or not reachable("https://pypi.org/simple/numpy/"):
        return set()
    available = {"numpy", "scipy"}
    # A partial PyPI outage for instrument readers must not block a basic Qt launch.
    if sys.platform != "darwin" or reachable("https://pypi.org/simple/h5py/"):
        available.add("formats")
    if reachable("https://pypi.org/simple/pyside6-essentials/") and reachable("https://pypi.org/simple/pyqtgraph/"):
        available.add("qt")
    return available


def selection(options: set[str], removed: str = "") -> set[str]:
    result = set(options).intersection(OPTIONS)
    result.discard(removed)
    for key, required in REQUIRES.items():
        if removed in required:
            result.discard(key)
        elif key in result:
            result.update(required)
    return result


def inventory(root: Path, sci: Path):
    """Show only Manager-selected packages and the canonical shared environment."""
    from runtime_candidates import environment_info, runtime_choices, runtime_profile
    from setup_runtime import _policy
    result, info = {}, {}
    for frontend in ("qt", "tkinter"):
        profile = runtime_profile(frontend, _policy(root, frontend))
        result[frontend] = []
        for python in runtime_choices(sci, profile):
            if python not in info:
                info[python] = environment_info(python)
            if info[python].get("python"):
                result[frontend].append(info[python])
    return result


def version_summary(environments, selected):
    fields = []
    versions = sorted({info["python"] for info in environments if info.get("python")})
    if versions and versions != [sys.version.split()[0]]:
        fields.append("Python " + ", ".join(versions))
    for option, name, title in (("qt", "pyside6-essentials", "PySide6"), ("numpy", "numpy", "NumPy"),
                                ("scipy", "scipy", "SciPy"), ("formats", "pyarrow", "PyArrow")):
        if option not in selected:
            continue
        versions = {info[name] for info in environments if info.get(name)}
        if versions:
            ordered = sorted(versions, key=lambda v: tuple(map(int, re.findall(r"[0-9]+", v))))
            span = ordered[0] if len(ordered) == 1 else f"{ordered[0]}–{ordered[-1]}"
            fields.append(f"{title} {span}")
    return "  ·  ".join(fields)


def setup_error_text(error, messages):
    if isinstance(error, PackageSetupError):
        if not messages:
            return str(error)
        reason = (f"Не найден совместимый пакет {error.package}." if error.package
                  else "Не удалось установить необходимые библиотеки.")
        return f"{reason} Подробности в {error.log_path}"
    if isinstance(error, PackageNetworkError):
        return ("Не удалось загрузить библиотеки. Проверьте подключение и повторите попытку."
                if messages else str(error))
    if isinstance(error, PackageConflictError):
        return ("Не удалось подобрать совместимые библиотеки. Установленные версии сохранены."
                if messages else "No compatible combination found. Installed versions have been preserved.")
    if not isinstance(error, SharedPythonError):
        return messages.get(str(error), str(error))
    if not messages:
        return str(error)
    if error.incompatible:
        reason = f"В Sci/env установлен Python {error.version}. Для выбранных компонентов нужен Python {error.required}."
    elif error.version:
        reason = f"Python {error.version} в Sci/env не прошёл проверку запуска."
    else:
        reason = "Не удалось проверить Python в Sci/env."
    return f"{reason} Общая среда осталась без изменений. Подробности в {error.log_path}"


def has_packages(root, frontend, selected, environments):
    from setup_runtime import _policy
    from vibrational_finder.runtime_compat import satisfies

    rules = _policy(root, frontend, selected)
    requirements = [("python", rules.python)]
    for package in rules.packages:
        name = re.split(r"[<=>!~ ]", package)[0]
        requirements.append((name.lower(), package[len(name):]))
    return any(all(info.get(name) and (not spec or satisfies(info[name], spec))
                   for name, spec in requirements) for info in environments)


def power_profile_label(*, ru: bool) -> str:
    from vibrational_finder.core.power_profile import system_profile

    mode = system_profile()
    labels = {
        "eco": ("Best power efficiency", "Энергосбережение"),
        "balanced": ("Balanced", "Сбалансированный"),
        "performance": ("Best performance", "Максимальная производительность"),
    }
    return ("Режим Windows  ·  " if ru else "Windows power mode  ·  ") + labels[mode][int(ru)]


def choose(root: Path, sci: Path, current: set[str], error: str, prepare, *, first_run=False):
    from queue import SimpleQueue, Empty
    from threading import Event, Thread
    import tkinter as tk
    from tkinter import ttk
    messages = setup_messages(root, sci)
    ru = bool(messages)
    if first_run and ru:
        current = current | {"ru"}

    def t(key):
        return messages.get(key, key)

    try:
        win = tk.Tk()
    except tk.TclError as exc:
        raise ValueError(f"No desktop available. Use --frontend tkinter, --frontend qt or --core-only. {exc}") from exc
    win.withdraw()
    win.title("Raman Phase Finder")
    timers = {}

    def schedule(delay, callback):
        timers[callback] = win.after(delay, callback)

    def close():
        # A second Tk window can reuse Tcl's event queue after this one exits.
        for timer in timers.values():
            win.after_cancel(timer)
        win.destroy()

    win.columnconfigure(0, weight=1)
    win.rowconfigure(0, weight=1)
    canvas = tk.Canvas(win, highlightthickness=0, borderwidth=0, width=1, height=1,
                       background=ttk.Style(win).lookup(".", "background"))
    canvas.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(win, command=canvas.yview)
    scroll.grid(row=0, column=1, sticky="ns")
    def update_scroll(first, last):
        scroll.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            scroll.grid_remove()
        else:
            scroll.grid()

    canvas.configure(yscrollcommand=update_scroll)
    frame = ttk.Frame(canvas, padding=(18, 12))
    frame.columnconfigure(0, weight=1)
    content = canvas.create_window(0, 0, window=frame, anchor="nw")
    labels = []

    def label(text, indent=0, **kw):
        widget = ttk.Label(frame, text=text, wraplength=565-indent, justify="left", **kw)
        widget.grid(sticky="w", padx=(indent, 0), pady=3)
        labels.append((widget, indent))
        return widget

    def resize(event):
        canvas.itemconfigure(content, width=event.width)
        for widget, indent in labels:
            widget.configure(wraplength=max(100, event.width - 44 - indent))

    def reveal(event):
        top = canvas.canvasy(0)
        y = event.widget.winfo_y()
        height = canvas.winfo_height()
        end = y + event.widget.winfo_height()
        if y < top or end > top + height:
            target = y - 6 if y < top else end - height + 6
            canvas.yview_moveto(target / max(1, frame.winfo_height()))

    def wheel(event):
        if event.num in (4, 5):
            units = -1 if event.num == 4 else 1
        elif event.delta:
            units = max(1, abs(event.delta) // 120) * (-1 if event.delta > 0 else 1)
        else:
            return
        canvas.yview_scroll(units, "units")

    frame.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox(content)))
    canvas.bind("<Configure>", resize)
    win.bind("<MouseWheel>", wheel)
    if win.tk.call("tk", "windowingsystem") == "x11":
        win.bind("<Button-4>", wheel)
        win.bind("<Button-5>", wheel)
    win.bind("<Home>", lambda _: canvas.yview_moveto(0))
    win.bind("<End>", lambda _: canvas.yview_moveto(1))
    win.bind("<Prior>", lambda _: canvas.yview_scroll(-1, "pages"))
    win.bind("<Next>", lambda _: canvas.yview_scroll(1, "pages"))
    heading = ("TkDefaultFont", 14, "bold")
    label("Raman работает через Sci" if ru else "Raman runs through Sci", font=heading)
    base = ("Мастер" if ru else "Setup") + f"  ·  Python {sys.version.split()[0]}  ·  Tk {win.tk.call('info', 'patchlevel')}"
    summary = label(base)
    events = SimpleQueue()
    stop = Event()
    busy = False
    checks = []
    mac_package = sys.platform == "darwin" and (root / "toolkit/python-target.txt").is_file()
    bundled = packaged_wheels(root, sys.version.split()[0]) is not None
    check_downloads = not bundled and (mac_package or (sys.platform == "win32" and (first_run or error == QT_SETUP_NEEDED)))
    available = {"qt", "numpy", "scipy", "formats"} if bundled else set()
    network = tk.StringVar(win)
    checking = False
    environments = None

    def inspect():
        try:
            events.put(("inventory", inventory(root, sci)))
        except (OSError, ValueError):
            events.put(("inventory", {}))

    Thread(target=inspect, daemon=True).start()
    ttk.Separator(frame).grid(sticky="ew", pady=8)
    maximum = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    limits = ("Автоматически" if ru else "Automatic", *map(str, range(1, maximum + 1)))

    def dropdown(title, choices):
        line = ttk.Frame(frame)
        line.grid(sticky="ew", pady=2)
        ttk.Label(line, text=title, width=23).pack(side="left")
        box = ttk.Combobox(line, values=choices, state="readonly", width=19)
        box.pack(side="left")
        checks.append(box)
        return box

    workers = dropdown("Параллельные расчёты" if ru else "Parallel calculations", limits)
    workers.current(min(read_worker_limit(), maximum))
    if sys.platform == "win32":
        from vibrational_finder.core.display import WindowRefreshRate

        refresh_rate = WindowRefreshRate(win.winfo_id)
        profile = tk.StringVar(win)
        label("", textvariable=profile)

        def display_profile():
            text = power_profile_label(ru=ru)
            hz = refresh_rate()
            if hz:
                text += f"  ·  {hz:g} " + ("Гц" if ru else "Hz")
            if text != profile.get():
                profile.set(text)
            schedule(1000, display_profile)

        display_profile()
    if mac_package and error:
        current = current & {"ru"}
    setup_notice = None
    if (error and (not bundled or error != QT_SETUP_NEEDED)) or (offline() and not check_downloads and not bundled):
        setup_notice = label(setup_error_text(error, messages)[:250] if error else t("Offline: only local files can be used."),
                             foreground="#bf3450")
    auto_qt = first_run and not error
    if auto_qt and bundled:
        current = current | available
    elif auto_qt and not offline():
        current = current | {"qt"}
    local_qt = local_formats = False
    flags = {k: tk.BooleanVar(win, k in current) for k in OPTIONS}
    desktop_choices = {}
    answer = None
    def picked():
        return {key for key, value in flags.items() if value.get()}

    def describe(values):
        frontend = "qt" if "qt" in values else "tkinter"
        if setup_notice is not None and error == QT_SETUP_NEEDED:
            if frontend == "qt":
                setup_notice.grid()
            else:
                setup_notice.grid_remove()
        candidates = (environments or {}).get(frontend, [])
        versions = version_summary(candidates, values)
        if environments is not None and not candidates and (sci / "env").is_dir():
            versions = "Не удалось проверить Python" if ru else "Could not check Python"
        summary.configure(text=base + ("\n" + ("В Sci  ·  " if ru else "In Sci  ·  ") + versions if versions else ""))
        if "qt" in values:
            qt_note.grid()
        else:
            qt_note.grid_remove()
        if not values - {"ru"}:
            note = "Tk и русский язык работают без интернета." if ru else "Tk and Russian work offline."
        elif environments is None:
            note = "Проверяем библиотеки в Sci…" if ru else "Checking packages in Sci…"
        else:
            try:
                found = has_packages(root, frontend, values, candidates)
            except (OSError, ValueError):
                found = False
            if found:
                note = "Библиотеки найдены в Sci. Проверим их при запуске." if ru else "Packages found in Sci. Raman will verify them at startup."
            elif bundled and sys.platform == "win32" and not offline():
                note = ("Сначала используем комплект Full. Если версии не подойдут, проверим PyPI."
                        if ru else "Raman will use Full first and check PyPI if the versions do not match.")
            else:
                note = ("Недостающие библиотеки установятся в общую среду Sci."
                        if ru else "Missing packages will be installed in the shared Sci environment.")
        details.configure(text=note)
        fit()

    def refresh(key=""):
        nonlocal auto_qt
        values = picked()
        if auto_qt and key == "qt" and "qt" not in values:
            values.discard("formats")
        if key == "qt" and "qt" not in values and "formats" not in values:
            values -= REQUIRES["qt"]
        if key and key != "ru":
            auto_qt = False
        values = selection(values, key if key and not flags[key].get() else "")
        for name, flag in flags.items():
            flag.set(name in values)
        for name, box in desktop_choices.items():
            box.current(int(name in values))
        describe(values)
        if "qt" in values:
            start.configure(text=t("Continue with Qt"))
        else:
            start.configure(text=t("Start Tk"))
        if check_downloads:
            controls(not busy)

    steps = {
        "ru": t("Preparing Russian translation…"),
        "qt": t("Preparing Qt interface…"),
        "check": t("Checking environments…"),
        "pip": "Подключаемся к PyPI…" if ru else "Connecting to PyPI…",
        "manager": "Sci Manager готовит окружение…" if ru else "Sci Manager is preparing the environment…",
        "resolve": "Проверяем зависимости" if ru else "Resolving dependencies",
        "download": "Скачиваем" if ru else "Downloading",
        "cached": "Берём из кэша" if ru else "Using cached package",
        "build": "Готовим сборку" if ru else "Preparing build",
        "install": "Устанавливаем библиотеки…" if ru else "Installing libraries…",
        "verify": t("Checking installed packages…"),
        "deferred": "Запуск без части форматов" if ru else "Starting with some formats unavailable",
    }

    started = 0.0
    phase = ""
    partial = False

    def update_status():
        seconds = int(monotonic() - started)
        text = f"{seconds // 60:02d}:{seconds % 60:02d}   {phase}"
        if status.get() != text:
            status.set(text)

    def report(step):
        if stop.is_set():
            raise InterruptedError("Setup cancelled")
        events.put(("step", step))

    def run(values):
        try:
            result = prepare(values, report, stop)
        except Exception as exc:
            events.put(("failure", setup_error_text(exc, messages)))
        else:
            events.put(("done", result))

    def waiting_for_qt():
        return check_downloads and auto_qt and not local_qt and (
            checking or ("qt" not in available and environments is None)
        )

    def update_default():
        if auto_qt and not busy and not waiting_for_qt():
            use_qt = local_qt or "qt" in available
            for key in ("qt", "numpy", "scipy"):
                flags[key].set(use_qt)
            # A clean Mac uses the bundled Python. Never propose changing a shared
            # pandas 3 installation to satisfy an optional instrument reader.
            fresh_mac = mac_package and not (sci / "env").exists() and not local_qt
            flags["formats"].set(use_qt and (local_formats or (fresh_mac and "formats" in available)))
            refresh()
        else:
            controls(not busy)

    def controls(enabled):
        for widget in (*checks, start):
            widget.state(["!disabled" if enabled else "disabled"])
        if check_downloads:
            # A short network probe suggests a default, never restricts a manual
            # selection. Setup can still find local packages or retry PyPI.
            if checking:
                retry.state(["disabled"])

    def probe():
        nonlocal checking
        checking = True
        network.set("Проверяем доступ к PyPI…" if ru else "Checking download availability…")
        controls(not busy)
        Thread(target=lambda: events.put(("network", _download_options())), daemon=True).start()

    def accept():
        nonlocal busy, auto_qt, started, phase, partial
        if busy:
            return
        auto_qt = False
        busy = True
        partial = False
        controls(False)
        failure.set("")
        error_label.grid_remove()
        started = monotonic()
        phase = steps["check"]
        update_status()
        bar.grid()
        bar.start()
        Thread(target=run, args=(picked(),), daemon=True).start()

    def cancel():
        if not busy:
            close()
            return
        stop.set()
        abort.state(["disabled"])
        status.set(t("Cancelling…"))

    def poll():
        nonlocal answer, busy, available, checking, environments, local_qt, local_formats, phase, partial
        while True:
            try:
                kind, value = events.get_nowait()
            except Empty:
                break
            if kind == "network":
                checking = False
                available = value
                if offline():
                    network.set(t("Offline: only local files can be used."))
                elif not available:
                    network.set("Сначала проверим локальные библиотеки." if ru else "Checking local packages first.")
                elif "qt" not in available:
                    network.set("Совместимость Qt проверим при запуске." if ru else "Qt will be checked at startup.")
                else:
                    network.set("Загрузки доступны." if ru else "Downloads available.")
                update_default()
                fit()
            elif kind == "inventory":
                environments = value
                if check_downloads:
                    try:
                        local_qt = has_packages(root, "qt", selection({"qt"}), environments.get("qt", []))
                        local_formats = local_qt and has_packages(
                            root, "qt", selection({"qt", "formats"}), environments.get("qt", [])
                        )
                    except (OSError, ValueError):
                        local_qt = local_formats = False
                    update_default()
                describe(picked())
            elif kind == "step":
                if not stop.is_set():
                    if isinstance(value, tuple):
                        action, package = value
                        partial = action == "deferred"
                        phase = f"{steps[action]}  ·  {package}"
                    else:
                        phase = steps[value]
            elif stop.is_set() or kind == "done":
                bar.stop()
                if not stop.is_set():
                    answer = value, workers.current()
                    if partial:
                        bar.grid_remove()
                        status.set(phase)
                        abort.state(["disabled"])
                        schedule(1500, close)
                        return
                close()
                return
            else:
                bar.stop()
                bar.grid_remove()
                status.set("")
                if mac_package or (check_downloads and flags["qt"].get()):
                    value = ("Можно запустить Tk без загрузок. " if ru else "You can start Tk without downloads. ") + value
                if mac_package and flags["formats"].get():
                    hint = ("Для повтора без приборных форматов снимите галочку «Дополнительные форматы». "
                            if ru else "To retry without instrument readers, uncheck Additional import formats. ")
                    value = hint + value
                failure.set(value[:320])
                error_label.grid()
                fit()
                win.update_idletasks()
                canvas.yview_moveto(1)
                busy = False
                controls(True)
        if busy and not stop.is_set():
            update_status()
        schedule(60, poll)

    languages = ("Английский", "Русский") if ru else ("English", "Russian")
    for key, title, choices in (("qt", "Shell", ("Raman · Tk", "Raman · Qt")),
                                ("ru", "Application language", languages)):
        box = desktop_choices[key] = dropdown(t(title), choices)
        def selected(event, name=key):
            flags[name].set(event.widget.current() == 1)
            refresh(name)
        box.bind("<<ComboboxSelected>>", selected)
    ttk.Separator(frame).grid(sticky="ew", pady=8)
    if bundled:
        label("Компоненты из установщика" if ru else "Included components", font=heading)
        label("Для Qt, Tk и дополнительных форматов интернет не нужен." if ru else
              "Qt, Tk and additional file formats work offline.")
    else:
        label(t("Optional downloads"), font=heading)
    details = label("")
    qt_note = label("Qt  ·  PySide6, pyqtgraph, NumPy, SciPy, pybaselines")
    titles = {"scipy": "SciPy", "numpy": "NumPy", "formats": "Additional import formats"}
    notes = {
        "scipy": ("Обработка спектров  ·  NumPy, pybaselines, certifi" if ru else
                  "Spectrum processing  ·  NumPy, pybaselines, certifi"),
        "numpy": "Расчёты и работа с массивами" if ru else "Calculations and array operations",
        "formats": ("Приборные файлы, Oulu CRD и OpenSpecy. Подключим доступные форматы."
                    if ru else "Instrument files, Oulu CRD and OpenSpecy. Available formats will be enabled."),
    }
    for key, note in notes.items():
        check = ttk.Checkbutton(frame, text=t(titles[key]), variable=flags[key], command=lambda k=key: refresh(k))
        check.grid(sticky="w", pady=(4, 0))
        check.bind("<FocusIn>", reveal)
        checks.append(check)
        label(note, indent=26)
    if check_downloads:
        line = ttk.Frame(frame)
        line.grid(sticky="ew", pady=(6, 0))
        retry = ttk.Button(line, text="Проверить снова" if ru else "Check again", command=probe)
        retry.pack(side="right")
        ttk.Label(line, textvariable=network, wraplength=295).pack(side="left", fill="x", expand=True)
        checks.append(retry)
    failure = tk.StringVar(win)
    error_label = label("", textvariable=failure, foreground="#bf3450")
    error_label.grid_remove()
    # Keep actions visible when the content scrolls.
    footer = ttk.Frame(win, padding=(14, 4, 14, 12))
    footer.grid(row=1, column=0, columnspan=2, sticky="ew")
    footer.columnconfigure(0, weight=1)
    status = tk.StringVar(win)
    message = ttk.Label(footer, textvariable=status, wraplength=470, font="TkHeadingFont")
    message.grid(sticky="w")
    footer.bind("<Configure>", lambda e: message.configure(wraplength=max(100, e.width - 36)))
    bar = ttk.Progressbar(footer, mode="indeterminate")
    bar.grid(sticky="ew")
    bottom = ttk.Frame(footer)
    bottom.grid(sticky="ew", pady=(12, 0))
    start = ttk.Button(bottom, command=accept, default="active")
    start.pack(side="right")
    bar.grid_remove()
    abort = ttk.Button(bottom, text=t("Cancel"), command=cancel)
    abort.pack(side="right", padx=7)
    win.protocol("WM_DELETE_WINDOW", cancel)
    schedule(60, poll)
    win.bind("<Return>", lambda _: accept())
    win.bind("<Escape>", lambda _: cancel())
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    width = min(520, sw - 40)
    auto_height = None

    def fit():
        nonlocal auto_height
        win.update_idletasks()
        if auto_height is not None and abs(win.winfo_height() - auto_height) > 2:
            return  # Keep a size chosen by the user.
        auto_height = min(frame.winfo_reqheight() + footer.winfo_reqheight() + 8, sh - 110)
        if win.winfo_ismapped():
            win.geometry(f"{win.winfo_width()}x{auto_height}")
        else:
            win.geometry(f"{width}x{auto_height}+{(sw-width)//2}+{(sh-auto_height)//2}")

    win.minsize(min(width, 420), 260)
    refresh()
    if check_downloads:
        probe()
    schedule(80, fit)
    win.deiconify()
    win.lift()
    win.mainloop()
    return answer
