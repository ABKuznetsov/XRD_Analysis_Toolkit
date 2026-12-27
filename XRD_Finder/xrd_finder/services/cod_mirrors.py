"""COD mirror preferences and a cached list from Finder's update manifest."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from time import time, time_ns
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request

from xrd_finder.services.cache_paths import default_data_root
from xrd_finder.services.network import open_url


COD_BASE_URLS = (
    "https://qiserver.ugr.es/cod/cod",
    "https://cod.psdi.ac.uk",
    "https://www.crystallography.net/cod",
    "https://cod.ibt.lt/cod",
)

_UPDATE_FILE = "launcher/updates/xrd_finder.json"
_UPDATE_URLS = (
    f"https://api.github.com/repos/ABKuznetsov/XRD_Analysis_Toolkit/contents/{_UPDATE_FILE}?ref=main",
    f"https://raw.githubusercontent.com/ABKuznetsov/XRD_Analysis_Toolkit/main/{_UPDATE_FILE}",
)
_MAX_MANIFEST_BYTES = 64 * 1024
_MAX_MIRRORS = 8
_REFRESH_INTERVAL = 24 * 60 * 60


def normalize_cod_mirror(address: str) -> str:
    address = address.strip()
    if not address:
        return ""
    if "://" not in address:
        address = "https://" + address
    if len(address) > 512 or any(char.isspace() or char in '\\<>"' for char in address):
        raise ValueError("Enter the base address of a COD server.")
    parts = urlsplit(address)
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or parts.port == 0):
        raise ValueError("Enter a COD base address without credentials, a query or a fragment.")
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), "", ""))


def preferred_cod_mirror() -> str:
    try:
        path = _settings_path("cod_preferred_mirror.txt")
        return normalize_cod_mirror(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""


def set_preferred_cod_mirror(address: str) -> None:
    address = normalize_cod_mirror(address)
    _write_settings(_settings_path("cod_preferred_mirror.txt"), address)


def cod_mirror_bases() -> tuple[str, ...]:
    preferred = preferred_cod_mirror()
    cached = _cached_mirrors(_settings_path("cod_mirrors.json"))
    return tuple(dict.fromkeys(filter(None, (preferred, *cached, *COD_BASE_URLS))))


def refresh_cod_mirrors(*, force: bool = False) -> tuple[str, ...]:
    path = _settings_path("cod_mirrors.json")
    cached = _cached_mirrors(path)
    if cached and not force:
        try:
            if time() - path.stat().st_mtime < _REFRESH_INTERVAL:
                return cached
        except OSError:
            pass

    last_error = None
    check = time_ns()
    for url in _UPDATE_URLS:
        separator = "&" if "?" in url else "?"
        request = Request(f"{url}{separator}check={check}", headers={
            "User-Agent": "XRD-Phase-Finder",
            "Accept": "application/vnd.github.raw+json",
            "Cache-Control": "no-cache",
        })
        try:
            with open_url(request, timeout=4.) as response:
                payload = response.read(_MAX_MANIFEST_BYTES + 1)
            if len(payload) > _MAX_MANIFEST_BYTES:
                raise ValueError("COD mirror list is too large.")
            manifest = json.loads(payload)
            if not isinstance(manifest, dict):
                raise ValueError("Invalid Finder update manifest.")
            if "cod_mirrors" not in manifest:
                continue
            mirrors = _parse_mirrors(manifest["cod_mirrors"])
        except (OSError, ValueError) as error:
            last_error = error
            continue
        _write_settings(path, json.dumps(mirrors, indent=2))
        return mirrors
    if last_error is not None:
        raise last_error
    return ()


def _parse_mirrors(data) -> tuple[str, ...]:
    if not isinstance(data, list) or not 1 <= len(data) <= _MAX_MIRRORS:
        raise ValueError("Invalid COD mirror list.")
    if not all(isinstance(item, str) and item.startswith("https://") for item in data):
        raise ValueError("Published COD mirrors must use HTTPS.")
    return tuple(dict.fromkeys(normalize_cod_mirror(item) for item in data))


def _settings_path(name: str) -> Path:
    return default_data_root() / "settings" / name


def _cached_mirrors(path: Path) -> tuple[str, ...]:
    try:
        return _parse_mirrors(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return ()


def _write_settings(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".part", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
