"""Explicit repair of the bundled SDK from two mirrors of the same pinned wheel."""
from hashlib import sha256
from http.client import HTTPException
import json
import subprocess
import sys
from urllib.parse import urlsplit

from . import scientific_core_runtime as runtime
from ..component_store import atomic
from ..plugins.online_catalog import _open_https, _require_online
from xrd_finder.services.network import ensure_online_allowed


def _read(url, limit):
    try:
        with _open_https(url) as response:
            return response.read(limit + 1)
    except (OSError, HTTPException):
        if sys.platform != "darwin":
            raise
        # Some managed Macs trust their network's CA only in the system keychain.
        result = subprocess.run(["/usr/bin/curl", "--disable", "--proto", "=https",
                                 "--proto-redir", "=https", "--fail", "--silent", "--location",
                                 "--show-error", "--retry", "1", "--retry-all-errors", "--max-time", "15", "--max-filesize", str(limit), url],
                                capture_output=True)
        if result.returncode:
            raise OSError(f"HTTPS download failed (curl {result.returncode})")
        return result.stdout


def download():
    _require_online()
    ensure_online_allowed("Scientific Core")
    name = runtime._WHEEL_NAME
    version = runtime.BUNDLED_VERSION
    github = f"https://github.com/ABKuznetsov/Scientific-Core/releases/download/v{version}/{name}"
    errors = []
    for source in ("PyPI", "GitHub"):
        try:
            url = github
            if source == "PyPI":
                rows = json.loads(_read(f"https://pypi.org/pypi/scientific-core/{version}/json", 1 << 20))["urls"]
                url, = [r["url"] for r in rows if r["filename"] == name]
                if urlsplit(url).netloc != "files.pythonhosted.org":
                    raise ValueError("Unexpected wheel host")
            payload = _read(url, 8 << 20)
            if sha256(payload).hexdigest() != runtime.BUNDLED_SHA256:
                raise ValueError("SHA-256 mismatch")
            return payload, source
        except (OSError, HTTPException, TypeError, KeyError, ValueError) as exc:
            errors.append(f"{source}: {exc}")
    raise OSError(" / ".join(errors))


def repair():
    payload, source = download()
    atomic(runtime.repair_path(), payload)
    return source
