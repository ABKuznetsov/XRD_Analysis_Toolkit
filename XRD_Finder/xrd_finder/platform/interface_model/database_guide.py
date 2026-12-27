"""One startup policy and command path for the two reference guides."""
import json
import sqlite3

from ..component_store import atomic
from xrd_finder.desktop_setup import offline

DELAY_MS = 400
TITLE = "Databases and search"
HEADING = "Download reference structures"
SOURCE = "COD · 77,812 inorganic structures"
INTRO = "Download and index original CIF files for offline search. This can take hours. Cancelling keeps prepared cards."
NO_NETWORK = "Downloads are disabled in offline mode. Import a local library or a CIF folder in Manage databases."
SEARCH = (
    ("Find a reference", "On the Elements tab, enter a name or formula such as SiO2 and click Search database. Double-click a candidate to add a phase."),
    ("Identify a sample", "Import a pattern and click Identify phases. Compare candidate markers with the measured peaks."),
)
HIDE = "Do not show again"
LATER = "Not now"
MANAGE = "Manage databases…"
GET = "Download"
COMMAND = "xrd.download_cod"


def hidden(host):
    try:
        return json.loads((host.settings.root / "database-guide.json").read_bytes()).get("hidden") is True
    except (OSError, ValueError, AttributeError):
        return False


def should_offer(window):
    if not window.workbench or hidden(window.controller.host):
        return False
    from xrd_finder.application.library import cache
    try:
        db = cache()
        return not (db.cached_count() or db.peak_indexed_count())
    except (ValueError, sqlite3.Error, OSError):
        return True


def finish(window, hide, action):
    desktop = window.controller
    if hide != hidden(desktop.host):
        try:
            atomic(desktop.host.settings.root / "database-guide.json", json.dumps({"hidden": hide}).encode())
        except OSError as exc:
            window.status(str(exc))
    if action not in ("manage", "download"):
        return
    window.catalog.open_group(window.txt("Libraries"))
    if action == "download" and not offline() and not desktop.job:
        command = next(a for a in desktop.spec.actions if a.id == COMMAND)
        desktop.start(command, {"confirm": "download"})
