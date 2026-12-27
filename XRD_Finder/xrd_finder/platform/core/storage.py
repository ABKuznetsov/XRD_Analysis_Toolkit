"""Inventory and explicit snapshot cleanup in one application profile."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
from time import time


def size_text(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:g} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024


def _safe(st):
    return not (stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _regular_tree(path):
    return all(_safe(item.lstat()) for item in (path, *path.parents))


def _files(folder, errors):
    try:
        with os.scandir(folder) as listing:
            for entry in listing:
                try:
                    info = entry.stat(follow_symlinks=False)
                    if not _safe(info):
                        errors.append(entry.path)
                    elif stat.S_ISDIR(info.st_mode):
                        yield from _files(Path(entry.path), errors)
                    elif stat.S_ISREG(info.st_mode):
                        yield Path(entry.path), info
                except OSError:
                    errors.append(entry.path)
    except OSError:
        errors.append(str(folder))


def _category(parts):
    if parts[0] == "cache" and len(parts) > 1 and parts[1].startswith(("draft-", "working-")):
        return "recovery"
    return parts[0] if parts[0] in {"settings", "logs", "components", "plugins", "data", "cache", "tmp"} else "other"


LABELS = {
    "font-cache": "Display cache",
    "calculation-cache": "Calculation cache",
    "old-logs": "Logs older than 7 days",
    "installers": "Downloaded installers",
    "old-versions": "Unused versions",
    "old-plugins": "Unused plugin archives",
}
UPGRADE_CATEGORIES = {"installers", "old-versions", "old-plugins"}
_DIGEST = re.compile(r"[a-f0-9]{64}")
_INSTALLER = re.compile(r"xrd[_-]phase[_-]finder[_-](?:macos|windows|linux)[_-][\d.]+(?:[_-](?:full|light))?\.(?:pkg|exe|deb)")


def _disposable(parts, info):
    if parts[:-1] in (("cache", "matplotlib"), ("matplotlib",), ("data", "cache", "matplotlib")):
        if re.fullmatch(r"fontlist-v[0-9]+\.json", parts[-1]):
            return "font-cache"
    if parts[:2] == ("cache", "numba") or parts[:3] == ("data", "cache", "numba"):
        if parts[-1].endswith((".nbc", ".nbi")):
            return "calculation-cache"
    if parts[:-1] == ("logs",) and re.fullmatch(r"[\w.-]+\.log(?:\.\d+)?", parts[-1]):
        if info.st_mtime < time() - 7 * 86400:
            return "old-logs"
    if parts[:-1] == ("components", "downloads") and _INSTALLER.fullmatch(parts[-1]):
        return "installers"
    if len(parts) == 3 and parts[0] == "updates" and re.fullmatch(r"finder-update-[a-z0-9_-]+", parts[1]):
        if _INSTALLER.fullmatch(parts[2]) or parts[2] in ("xrd-macos.pkg", "xrd-windows.exe"):
            return "installers"
    return None


def _unreferenced(index, digest):
    """Missing or unreadable activation records are not proof that a release is unused."""
    import json
    try:
        if not _regular_tree(index) or index.stat().st_size > 4 << 20:
            return False
        state = json.loads(index.read_bytes())
        return isinstance(state, dict) and digest not in json.dumps(state)
    except (OSError, ValueError, RecursionError):
        return False


def _old_qt_files(root, name):
    """Recognize pip-owned files only. A copy for another ABI of this release is retained."""
    import csv
    from xrd_finder import HOST_VERSION, __version__
    from ..component_version import VERSION, version_key
    match = re.fullmatch(rf"qt-runtime-({VERSION.pattern})-cpython-\d+", name, re.ASCII)
    if not match or version_key(match[1]) >= min(map(version_key, (HOST_VERSION, __version__))):
        return set()
    folder = root / "components" / name
    index = folder.parent / "active.json"
    if index.exists() and not _unreferenced(index, match[1]):
        return set()
    files = set()
    try:
        for record in folder.glob("*.dist-info/RECORD"):
            if not _regular_tree(record) or record.stat().st_size > 16 << 20:
                return set()
            with record.open(encoding="utf-8", newline="") as stream:
                for row in csv.reader(stream):
                    if len(row) == 3 and ".." not in Path(row[0]).parts:
                        files.add(row[0].casefold())
    except (OSError, ValueError, csv.Error):
        return set()
    return files


def _obsolete(root, parts, checked):
    from .scientific_core_runtime import BUNDLED_SHA256
    from xrd_finder import HOST_ROOT
    if len(parts) == 2 and parts[0] == "plugins" and re.fullmatch("[0-9a-f]{64}\\.zip", parts[-1]):
        if _unreferenced(root / "plugins/installed.json", parts[-1][:-4]):
            return "old-plugins"
    if len(parts) == 5 and parts[:2] == ("components", "github") and parts[3] in ("xrd.qt", "xrd.ru"):
        if re.fullmatch("[0-9a-f]{64}\\.zip", parts[-1]) and _unreferenced(
                root.joinpath(*parts[:-1], "active.json"), parts[-1][:-4]):
            return "old-plugins"
    if len(parts) >= 3 and parts[0] == "components" and parts[1].startswith("qt-runtime-"):
        if parts[1] not in checked:
            checked[parts[1]] = _old_qt_files(root, parts[1])
        if "/".join(parts[2:]) in checked[parts[1]]:
            return "old-versions"
    if len(parts) < 3 or parts[0] != "components" or not _DIGEST.fullmatch(parts[1]):
        return None
    digest = parts[1]
    if digest == BUNDLED_SHA256 or digest in str(HOST_ROOT) or digest in os.environ.get("SCI_PLATFORM_CORE_PIN", ""):
        return None
    if digest not in checked:
        checked[digest] = set()
        folder = root / "components" / digest
        if _unreferenced(folder.parent / "active.json", digest):
            checked[digest] = _verified_files(folder)
    if "/".join(parts[2:]) in checked[digest]:
        return "old-versions"


def _verified_files(folder):
    """Only original wheel members, never unrelated files in a component directory."""
    from hashlib import file_digest
    from zipfile import ZipFile, BadZipFile
    try:
        wheel, = folder.glob("*.whl")
        if not re.fullmatch(r"(?:xrd_phase_finder|scientific_core)-[0-9a-z.]+-py3-none-any\.whl", wheel.name):
            return set()
        if not _regular_tree(wheel) or wheel.stat().st_size > 24 << 20:
            return set()
        with wheel.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != folder.name:
                return set()
        with ZipFile(wheel) as archive:
            return {wheel.name} | {"source/" + n.casefold() for n in archive.namelist() if n.startswith("xrd_finder/")}
    except (ValueError, OSError, BadZipFile):
        return set()


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class Candidate:
    path: Path
    category: str
    stamp: tuple

    @property
    def size(self):
        return self.stamp[2]


@dataclass(frozen=True)
class Report:
    profile: Path
    totals: dict[str, int]
    files: tuple[Candidate, ...]
    skipped: int

    def options(self):
        totals = Counter()
        for item in self.files:
            totals[item.category] += item.size
        return sorted(totals.items())

    def plan(self, selected):
        return tuple(item for item in self.files if item.category in selected)


def inventory(profile, *, upgrades_only=False):
    root = profile.root
    files, errors, totals = [], [], Counter()
    checked = {}
    try:
        if not _regular_tree(root):
            raise ValueError("Invalid profile path.")
        folders = (root,) if not upgrades_only else (root / "updates", root / "plugins", root / "components")
        for path, info in (pair for folder in folders if folder.exists() and _regular_tree(folder)
                           for pair in _files(folder, errors)):
            parts = tuple(s.casefold() for s in path.relative_to(root).parts)
            totals[_category(parts)] += info.st_size
            category = _disposable(parts, info)
            if not category and parts[0] in ("components", "plugins"):
                category = _obsolete(root, parts, checked)
            if category and info.st_nlink == 1:
                files.append(Candidate(path, category, _stamp(info)))
    except FileNotFoundError:
        pass
    return Report(root, dict(totals), tuple(files), len(errors))


def clean(profile, report, selected):
    """Remove only selected, unchanged candidates from this application's profile."""
    root = profile.root
    if report.profile != root:
        raise ValueError("The storage location has changed.")
    from contextlib import ExitStack
    from ..component_store import file_lock
    candidates = report.plan(selected)
    with ExitStack() as locks:
        if {"old-versions", "old-plugins"} & set(selected):
            for folder in ("components", "plugins"):
                if (root / folder).exists() and _regular_tree(root / folder):
                    locks.enter_context(file_lock(root / folder / "change.lock"))
        for path in sorted({i.path.parent for i in candidates if i.category == "old-plugins"
                            and i.path.parent != root / "plugins"}):
            if root in path.parents and _regular_tree(path):
                locks.enter_context(file_lock(path / "change.lock"))
        return _remove(root, candidates)


def _remove(root, candidates):
    count = removed = skipped = 0
    checked = {}
    parents = set()
    for item in candidates:
        path = item.path
        try:
            parts = tuple(s.casefold() for s in path.relative_to(root).parts)
            if ".." in parts or not _regular_tree(path):
                raise ValueError
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _stamp(info) != item.stamp
                    or (_disposable(parts, info) or _obsolete(root, parts, checked)) != item.category):
                raise ValueError
            if not _regular_tree(path) or _stamp(path.lstat()) != item.stamp:
                raise ValueError
            path.unlink()
            if item.category in ("installers", "old-versions"):
                parents.update(p for p in path.parents if p.parent != root and root in p.parents)
            removed += item.size
            count += 1
        except (ValueError, OSError):
            skipped += 1
    for folder in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        try:
            if _regular_tree(folder):
                folder.rmdir()
        except OSError:
            pass
    return dict(count=count, bytes=removed, skipped=skipped)
