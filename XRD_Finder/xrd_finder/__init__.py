"""XRD Phase Finder package."""

__version__ = "1.8.0b1"

from pathlib import Path

# Checkouts and installed wheels have different roots. Never search the working directory.
_package = Path(__file__).resolve().parent
HOST_ROOT = _package.parent
HOST_VERSION = __version__
DESKTOP_PLUGINS = _package / "desktop_plugins"
if _package.parent.name == "XRD_Finder" and (_package.parent.parent / "pyproject.toml").is_file():
    DESKTOP_PLUGINS = _package.parent.parent / "desktop_plugins"

# Native packages place bundled desktop plugins alongside the runtime.
if (HOST_ROOT.parent / "toolkit/installer.ini").is_file() and HOST_ROOT.name == "app":
    DESKTOP_PLUGINS = HOST_ROOT.parent / "plugins/bundled"
