"""Immutable archives for installed copies. Trust and activation stay per user."""
import os
from pathlib import Path
import re
import subprocess
import sys
from xrd_finder import HOST_ROOT


def installation():
    base = HOST_ROOT.parent
    if HOST_ROOT.name == "app" and (base / "toolkit/installer.ini").is_file():
        return base
    return None


def shared_root():
    base = installation()
    if base and os.name == "nt":
        return base / "plugins"
    if base and sys.platform == "darwin":
        return Path("/Library/Application Support/XRD Phase Finder/plugins")
    return None


def _publish(base, digest, source):
    if sys.platform == "darwin":
        # macOS authorizes only a copy into the fixed system location, never plugin code.
        script = r"""
on run argv
    set archivePath to quoted form of (item 1 of argv)
    set expected to item 2 of argv
    set folder to quoted form of "/Library/Application Support/XRD Phase Finder/plugins/packages"
    set command to "set -eu; d=" & folder & "; src=" & archivePath & "; hash=" & expected & "; "
    set command to command & "test -d \"$d\" && test ! -L \"$d\" || exit 1; "
    set command to command & "tmp=$(/usr/bin/mktemp \"$d/.install.XXXXXXXX\"); "
    set command to command & "trap '/bin/rm -f \"$tmp\"' EXIT; /bin/cat \"$src\" > \"$tmp\"; "
    set command to command & "test \"$(/usr/bin/shasum -a 256 < \"$tmp\" | /usr/bin/cut -d ' ' -f1)\" = \"$hash\"; "
    set command to command & "/bin/chmod 644 \"$tmp\"; /bin/ln \"$tmp\" \"$d/$hash.zip\""
    do shell script command with administrator privileges
end run
"""
        cmd = ["/usr/bin/osascript", "-e", script, str(source), digest]
    else:
        cmd = [str(base / "FinderPluginInstall.exe"), digest, str(source)]
    result = subprocess.run(cmd, check=False)
    if result.returncode:
        raise OSError(f"Plugin installation failed ({result.returncode}).")


def archive(local, digest, *, source=None):
    """Use a content address for both desktop and third-party plugin ZIPs."""
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid archive digest")
    root = shared_root()
    if root is None:
        return local
    target = root / "packages" / (digest + ".zip")
    if target.resolve() != target:
        raise ValueError("Invalid shared plugin path")
    if source is not None and not target.exists():
        _publish(installation(), digest, Path(source).resolve())
    if source is None and not target.exists():
        return local  # Installed before the shared store was introduced.
    return target
