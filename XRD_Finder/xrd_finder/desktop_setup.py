"""First desktop launch. The optional setup process exits before Qt or Tk starts."""
import json
import os
import subprocess
import sys
import threading
from queue import SimpleQueue
import re
from time import monotonic

from .platform.component_store import atomic
from .platform.settings import Settings
from .services.security_mode import offline_mode_enabled


def offline():
    return offline_mode_enabled() or os.getenv("SCI_PLATFORM_OFFLINE", "").lower() in {"1", "true", "yes", "on"}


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


def marker(profile):
    try:
        data = json.loads((profile.directory("settings") / "desktop-setup.json").read_bytes())
        return data if isinstance(data, dict) and data.get("schema") == 1 else {}
    except (OSError, ValueError):
        return {}


def worker_limit(profile):
    limit = marker(profile).get("max_workers")
    return limit if type(limit) is int and 0 < limit <= (os.cpu_count() or 1) else 0


def save(profile, meta, workers=0):
    data = dict(flavor=meta["flavor"], schema=1, max_workers=workers)
    atomic(profile.directory("settings") / "desktop-setup.json", json.dumps(data).encode())


def requested_step(profile, meta, qt_ready):
    if marker(profile).get("flavor") != meta["flavor"]:
        return "shell"
    if not qt_ready and Settings(profile, "en").read().frontend == "qt":
        return "shell"
    return None


def downloads_available():
    from http.client import HTTPException
    from urllib.request import Request, urlopen
    from .services.network import create_ssl_context
    if offline():
        return False
    try:
        ctx = create_ssl_context()
        for package in ("pyside6-essentials", "pyqtgraph", "matplotlib"):
            request = Request(f"https://pypi.org/simple/{package}/", method="HEAD")
            with urlopen(request, timeout=3, context=ctx) as response:
                if response.status != 200 or not response.geturl().startswith("https://"):
                    return False
        return True
    except (OSError, HTTPException, ValueError):
        return False


def install(launcher, profile, stop):
    """Request missing Qt dependencies in the shared Sci environment."""
    import signal
    log = profile.directory("logs", create=True) / "qt-install.log"
    with log.open("wb") as stream:
        with subprocess.Popen([sys.executable, "-IB", str(launcher), "--install-qt"],
                              start_new_session=os.name == "posix",
                              stdout=stream, stderr=subprocess.STDOUT) as proc:
            while proc.poll() is None:
                if stop.wait(.2):
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGTERM)
                    else:
                        proc.terminate()
                    return
            if proc.returncode:
                raise RuntimeError(str(log))


def show(profile, meta, qt_ready, launcher, *, shared=""):
    import tkinter as tk
    from tkinter import ttk
    from .platform.ui.tk_appearance import style, system_dark
    settings = Settings(profile, "en")
    prefs = settings.read()
    ru = system_language() == "ru"
    def t(en, russian):
        return russian if ru else en

    win = tk.Tk()
    win.withdraw()
    dark = system_dark(win) if prefs.theme == "system" else prefs.theme == "dark"
    style(win, prefs, dark)
    win.title("XRD Phase Finder")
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
    label("XRD Phase Finder  ·  " + meta["version"] + "  ·  " + meta["flavor"], font=heading)
    environment = label("")
    events = SimpleQueue()
    stop = threading.Event()
    checks = []
    result = 10
    busy = checking = False
    started = 0.0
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
    workers.current(min(worker_limit(profile), maximum))
    shell = dropdown(t("Shell", "Оболочка"), ("XRD · Tk", "XRD · Qt"))
    shell.current(0 if marker(profile) and prefs.frontend == "tk" else 1)
    language = dropdown(t("Application language", "Язык программы"),
                        ("Английский", "Русский") if ru else ("English", "Russian"))
    language.current(int(prefs.language == "ru"))
    ttk.Separator(frame).grid(sticky="ew", pady=8)
    label(t("Components", "Компоненты"), font=heading)
    details = label("")
    qt_note = label("Qt  ·  PySide6, pyqtgraph")
    for title, en, russian in (
        ("SciPy", "Pattern processing  ·  NumPy, pybaselines, certifi", "Обработка дифрактограмм  ·  NumPy, pybaselines, certifi"),
        ("NumPy", "Calculations and array operations", "Расчёты и работа с массивами"),
        ("CrIStMa", "CIF structures and diffraction patterns", "Структуры CIF и расчёт дифрактограмм"),
    ):
        component = ttk.Checkbutton(frame, text=title, takefocus=False)
        component.state(["selected", "disabled"])
        component.grid(sticky="w", pady=(4, 0))
        label(t(en, russian), indent=26)

    def refresh(event=None):
        environment.configure(text=shared if shared and shell.current() else
                              f"Python {sys.version.split()[0]}  ·  Tk {win.tk.call('info', 'patchlevel')}")
        if shell.current():
            qt_note.grid()
            details.configure(text=t("Using the shared Sci environment. No download is needed.",
                                     "Используется общее окружение Sci. Загрузка не нужна.") if shared else
                              t("Qt is installed. No download is needed.", "Qt установлена. Загрузка не нужна.")
                              if qt_ready else t("Missing Qt packages will be installed from PyPI.",
                                                 "Недостающие библиотеки Qt будут установлены с PyPI."))
            start.configure(text=t("Continue with Qt", "Продолжить с Qt"))
        else:
            qt_note.grid_remove()
            details.configure(text=t("Tk and Russian work offline.", "Tk и русский язык работают без интернета."))
            start.configure(text=t("Start Tk", "Запустить Tk"))
        controls()
        fit()

    def controls():
        for widget in checks:
            widget.state(["disabled" if busy else "!disabled"])
        start.state(["disabled" if busy or (shell.current() and not qt_ready and offline()) else "!disabled"])
        if not qt_ready and checking:
            retry.state(["disabled"])

    def probe():
        nonlocal checking
        checking = True
        network.set(t("Checking download availability…", "Проверяем доступ к PyPI…"))
        controls()
        threading.Thread(target=lambda: events.put(("network", downloads_available())), daemon=True).start()

    def finish():
        nonlocal result
        settings.update(frontend="qt" if shell.current() else "tk", language="ru" if language.current() else "en")
        save(profile, meta, workers.current())
        result = 0
        win.destroy()

    def prepare():
        try:
            install(launcher, profile, stop)
        except Exception as exc:
            events.put(("error", str(exc)))
        else:
            events.put(("done", None))

    def accept():
        nonlocal busy, started
        if busy or start.instate(["disabled"]):
            return
        if not shell.current() or qt_ready:
            finish()
            return
        busy = True
        controls()
        error_label.grid_remove()
        started = monotonic()
        bar.grid()
        bar.start()
        fit()
        threading.Thread(target=prepare).start()

    def cancel():
        if not busy:
            win.destroy()
            return
        stop.set()
        abort.state(["disabled"])
        status.set(t("Cancelling…", "Отмена…"))

    def poll():
        nonlocal checking, busy
        while not events.empty():
            kind, value = events.get()
            if kind == "network":
                checking = False
                network.set(t("Downloads available.", "Загрузки доступны.") if value else
                            t("Could not reach PyPI. Check again or start Tk without downloads.",
                              "Не удалось связаться с PyPI. Повторите проверку или запустите Tk без загрузок."))
                refresh()
            elif stop.is_set():
                win.destroy()
                return
            elif kind == "done":
                finish()
                return
            else:
                busy = False
                bar.stop()
                bar.grid_remove()
                status.set("")
                failure.set(t("Could not install Qt. Retry or select Tk.", "Не удалось установить Qt. Повторите попытку или выберите Tk.") + " " + value[:200])
                error_label.grid()
                refresh()
        if busy and not stop.is_set():
            seconds = int(monotonic()-started)
            status.set(f"{seconds//60:02}:{seconds%60:02}   " + t("Preparing Qt interface…", "Подготовка интерфейса Qt…"))
        win.after(60, poll)

    shell.bind("<<ComboboxSelected>>", refresh)
    network = tk.StringVar(win)
    if not qt_ready:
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
    start = ttk.Button(bottom, command=accept, default="active", style="Action.TButton")
    start.pack(side="right")
    bar.grid_remove()
    abort = ttk.Button(bottom, text=t("Cancel", "Отмена"), command=cancel)
    abort.pack(side="right", padx=7)
    win.protocol("WM_DELETE_WINDOW", cancel)
    win.after(60, poll)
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
    if not qt_ready:
        if offline():
            network.set(t("Offline. Select Tk to start without downloads.",
                          "Автономный режим. Для запуска без загрузок выберите Tk."))
        else:
            probe()
    win.after(80, fit)
    win.deiconify()
    win.lift()
    win.mainloop()
    return result
