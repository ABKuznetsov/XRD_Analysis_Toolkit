"""Tk and shared assets live here. Discover the optional Qt client without importing it."""
from xrd_finder import DESKTOP_PLUGINS

_qt = DESKTOP_PLUGINS / "qt" / "ui"
if _qt.is_dir():
    __path__.append(str(_qt))
