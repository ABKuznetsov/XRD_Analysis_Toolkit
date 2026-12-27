"""Resolve an approved Finder release before selecting the desktop or CLI."""
import json
import os
import sys
from zipfile import BadZipFile

from xrd_finder import HOST_ROOT, HOST_VERSION
from .component_store import ComponentStore
from .core.app_paths import adopt_finder_profile


def select_release(args):
    store = ComponentStore(adopt_finder_profile())
    if not store.path.is_file():
        return
    try:
        root, env = store.launch()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile) as exc:
        print(f"Using bundled XRD Phase Finder. {exc}", file=sys.stderr)
        return
    if root == str(HOST_ROOT) and not env.get("SCI_PLATFORM_CORE_PIN"):
        return
    code = """import json,sys
from pathlib import Path
paths,host,version = json.loads(sys.argv.pop(1))
sys.path[:0] = paths
import xrd_finder
xrd_finder.HOST_ROOT = Path(host)
xrd_finder.HOST_VERSION = version
from xrd_finder.application.launcher import main
raise SystemExit(main(selected=True))
"""
    info = json.dumps([[root, *sys.path], str(HOST_ROOT), HOST_VERSION])
    os.execve(sys.executable, [sys.executable, "-IB", "-c", code, info, *args], env)


def main():
    from ..application.launcher import main as start
    return start()
