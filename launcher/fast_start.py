"""Check the installed runtime cheaply and launch the Finder window directly.

Exit 75 asks the platform launcher to display its first-install/repair UI.
Application errors use their own exit code and never cause an automatic repair.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread
import time
import uuid


NEEDS_SETUP = 75
WINDOWS_NOTIFICATION_DELAY = 3.0


def runtime_metadata_ready(root: Path) -> bool:
    if not (3, 11) <= sys.version_info[:2] < (3, 13):
        return False
    try:
        requirements = (root / 'requirements.txt').read_text(encoding='utf-8')
        for line in requirements.splitlines():
            line = line.split('#', 1)[0].strip()
            if not line:
                continue
            match = re.fullmatch(r'([A-Za-z0-9_-]+)([<>=!~][^\s;]+)?', line)
            if not match:
                return False  # A new constraint must be checked by the full setup path.
            name, constraint = match.groups()
            if sys.platform == 'darwin' and name.casefold() == 'pyside6':
                constraint = '==6.11.1'
            actual = importlib.metadata.version(name)
            if constraint:
                from packaging.specifiers import SpecifierSet
                if actual not in SpecifierSet(constraint):
                    return False
            if importlib.util.find_spec(name) is None:
                return False
        return True
    except (OSError, ValueError, ImportError, importlib.metadata.PackageNotFoundError):
        return False


@contextmanager
def _windows_startup_slot(data: Path):
    """Deduplicate blank shortcuts until the main window has painted."""
    import ctypes
    from ctypes import wintypes
    from hashlib import sha256

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel.CreateMutexW
    create_mutex.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    create_mutex.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    identity = os.path.normcase(os.path.abspath(data))
    name = "Local\\XRDPhaseFinderStartup-" + sha256(os.fsencode(identity)).hexdigest()
    ctypes.set_last_error(0)
    handle = create_mutex(None, False, name)
    already_exists = ctypes.get_last_error() == 183
    try:
        # Keep Finder launchable if Windows denies access to a mutex.
        yield not handle or not already_exists
    finally:
        if handle:
            close_handle(handle)


def _show_windows_startup_notification(root: Path, ready: Path):
    # Only slow starts need the tray icon. The launcher remains windowless.
    try:
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon

        if ready.exists():
            return None
        app = QApplication.instance() or QApplication([])
        if not QSystemTrayIcon.isSystemTrayAvailable() or ready.exists():
            return None
        app.setApplicationName("XRD Phase Finder")
        app.setQuitOnLastWindowClosed(False)
        icon = QIcon(str(root / "icon.ico"))
        tray = QSystemTrayIcon(icon)
        tray.setToolTip("XRD Phase Finder is starting…")
        tray.show()
        if QSystemTrayIcon.supportsMessages():
            tray.showMessage("XRD Phase Finder", "Opening the main window…", icon, 5000)
        return app, tray
    except (ImportError, OSError, RuntimeError):
        return None


def launch(root: Path, data: Path, logs: Path, arguments: list[str], *, environ=None, python=None) -> int:
    env = dict(os.environ if environ is None else environ)
    # An explicit data location belongs to the user/test runner. Otherwise the
    # platform launcher passes exactly the location used by its previous loader.
    data = Path(env.get('XRD_FINDER_DATA_DIR') or data).expanduser()
    logs = Path(env.get('XRD_FINDER_LOG_DIR') or logs).expanduser()
    startup_slot = _windows_startup_slot(data) if sys.platform == 'win32' and not arguments else nullcontext(True)
    with startup_slot as should_launch:
        if not should_launch:
            return 0
        return _launch_window(root, data, logs, arguments, env, python)


def _launch_window(root: Path, data: Path, logs: Path, arguments: list[str], env, python) -> int:
    logs.mkdir(parents=True, exist_ok=True)
    ready = logs / f'xrd-{uuid.uuid4().hex}.ready'
    try:
        info = json.loads((root / 'app.json').read_text(encoding='utf-8-sig'))
        entry = info.get('entry_module') or 'xrd_finder.apps.finder_gui'
    except (OSError, ValueError, AttributeError):
        entry = 'xrd_finder.apps.finder_gui'
    env.update(PYTHONDONTWRITEBYTECODE='1', XRD_FINDER_DATA_DIR=str(data),
               XRD_FINDER_LOG_DIR=str(logs), XRD_FINDER_READY_FILE=str(ready))
    env['PYTHONPATH'] = str(root) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env.setdefault('MPLCONFIGDIR', str(data.parent / 'matplotlib'))
    if sys.platform == 'darwin':
        env.setdefault('QT_MAC_WANTS_LAYER', '1')
    elif sys.platform == 'win32':
        for key, value in {'QT_OPENGL':'software', 'QT_QUICK_BACKEND':'software',
                           'QT_ANGLE_PLATFORM':'warp', 'QT_QPA_PLATFORM':'windows'}.items():
            env.setdefault(key, value)
    # No hidden-window preparation handshake on a normal launch.
    env.pop('XRD_FINDER_SHOW_SIGNAL_FILE', None)
    env.pop('XRD_FINDER_PREPARED_FILE', None)
    with (logs / 'xrd_finder_console.log').open('w', encoding='utf-8') as output:
        output.write(f'event=launcher.gui_spawn wall_time={time.time():.3f}\n')
        output.flush()
        process = subprocess.Popen([str(python or sys.executable), '-m', entry, *arguments],
                                   cwd=str(root), env=env, stdout=output,
                                   stderr=subprocess.STDOUT,
                                   start_new_session=sys.platform != 'win32',
                                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
    # Reap a child that outlives this function without holding the launcher open.
    Thread(target=process.wait, name='finder-process', daemon=True).start()
    notification = None
    waiting_since = time.monotonic()
    notify_at = (
        waiting_since + WINDOWS_NOTIFICATION_DELAY
        if sys.platform == 'win32' and env['QT_QPA_PLATFORM'] == 'windows'
        else None
    )
    try:
        deadline = waiting_since + 120.0
        while time.monotonic() < deadline:
            if ready.exists():
                return 0
            code = process.poll()
            if code is not None:
                return code
            if notify_at is not None and time.monotonic() >= notify_at:
                notify_at = None
                notification = _show_windows_startup_notification(root, ready)
            if notification is not None:
                notification[0].processEvents()
            time.sleep(0.025)
        # A user may still be deciding about the one-time library conversion.
        # Keep the application alive; never start a second copy or a repair.
        return 0
    finally:
        if notification is not None:
            app, tray = notification
            tray.hide()
            app.processEvents()
        ready.unlink(missing_ok=True)


def launch_in_process(root: Path, data: Path, logs: Path, arguments: list[str]) -> None:
    # LaunchServices delivers document events to the app's original PID.
    # exec keeps that identity instead of detaching the GUI into a child.
    env = dict(os.environ)
    data = Path(env.get('XRD_FINDER_DATA_DIR') or data).expanduser()
    logs = Path(env.get('XRD_FINDER_LOG_DIR') or logs).expanduser()
    logs.mkdir(parents=True, exist_ok=True)
    env.update(PYTHONDONTWRITEBYTECODE='1', XRD_FINDER_DATA_DIR=str(data),
               XRD_FINDER_LOG_DIR=str(logs))
    env['PYTHONPATH'] = str(root) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env.setdefault('MPLCONFIGDIR', str(data.parent / 'matplotlib'))
    env.setdefault('QT_MAC_WANTS_LAYER', '1')
    env.pop('XRD_FINDER_SHOW_SIGNAL_FILE', None)
    env.pop('XRD_FINDER_PREPARED_FILE', None)
    os.execvpe(sys.executable, [sys.executable, '-m', 'xrd_finder.apps.finder_gui', *arguments], env)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', action='store_true')
    parser.add_argument('--in-process', action='store_true')
    parser.add_argument('--develop', action='store_true')
    parser.add_argument('--data-root', type=Path)
    parser.add_argument('--logs-root', type=Path)
    args, arguments = parser.parse_known_args()
    root = Path(__file__).resolve().parents[1]
    if args.develop:
        import platform
        private = Path.home() / 'Library/Application Support/Sci/xrd-develop-libs' / platform.machine() / sys.implementation.cache_tag
        if (private / 'cristma').is_dir():
            sys.path.insert(0, str(private))
    if not runtime_metadata_ready(root):
        return NEEDS_SETUP
    if args.probe:
        return 0
    if args.data_root is None or args.logs_root is None:
        parser.error('--data-root and --logs-root are required for installed launch')
    if args.in_process:
        launch_in_process(root, args.data_root, args.logs_root, arguments)
        return 0
    code = launch(root, args.data_root, args.logs_root, arguments)
    if code:
        # Only failed starts need the expensive native-library/API probe.
        # A GUI bug with a healthy runtime must not trigger package repair.
        try:
            check = subprocess.run([sys.executable, '-m', 'xrd_finder.apps.runtime_check', '--mode', 'core'],
                                   cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=30)
        except subprocess.TimeoutExpired:
            return NEEDS_SETUP
        if check.returncode:
            return NEEDS_SETUP
    return code


if __name__ == '__main__':
    raise SystemExit(main())
