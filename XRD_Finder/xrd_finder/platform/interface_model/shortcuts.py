"""Portable, single-stroke shortcuts for commands in the active desktop contract."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sys

from ..component_store import atomic


_MODIFIERS = ("Ctrl", "Alt", "Shift")
_KEYS = {"Return", "Space", "Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown", "Insert"}
_RESERVED = {"Ctrl+,", "Ctrl+K", "F1", "F2", "Ctrl+C", "Ctrl+0", "Alt+F4", "Ctrl+Alt+Delete", "F11", "Ctrl+Q", "Ctrl+Alt+F"}


@dataclass(frozen=True)
class Shortcut:
    command: str
    label: str
    default: str


def stroke(key, *, ctrl=False, alt=False, shift=False):
    key = {"Enter": "Return", "Prior": "PageUp", "Next": "PageDown", "PgUp": "PageUp",
           "PgDown": "PageDown", "space": "Space", "comma": ",", "KP_Enter": "Return"}.get(key, key)
    if len(key) == 1:
        key = key.upper()
    if key not in _KEYS and not re.fullmatch(r"[A-Z0-9,]|F(?:[1-9]|1[0-2])", key):
        return None
    return "+".join([name for name, flag in zip(_MODIFIERS, (ctrl, alt, shift)) if flag] + [key])


def display(sequence):
    return sequence.replace("Ctrl+", "Cmd+") if sys.platform == "darwin" else sequence


def protect_text_entry(value):
    return bool(value) and ("+" not in value or value.startswith("Shift+") or value in
                            ("Ctrl+Z", "Ctrl+Shift+Z", "Ctrl+Y", "Ctrl+C", "Ctrl+V", "Ctrl+A", "Ctrl+X"))


def validate(items, values):
    if set(values) != {item.command for item in items}:
        raise ValueError("Unexpected shortcut keys.")
    used = {}
    for item in items:
        seq = values[item.command]
        if seq == "":
            continue
        if not isinstance(seq, str):
            raise ValueError("Недопустимое сочетание")
        *mods, key = seq.split("+")
        if (seq in _RESERVED or stroke(key, ctrl="Ctrl" in mods, alt="Alt" in mods,
                                       shift="Shift" in mods) != seq):
            raise ValueError("Недопустимое сочетание" + " · " + seq)
        seq = platform_stroke(item.command, seq)
        if seq in used:
            raise ValueError("Конфликт клавиш" + f" · {display(seq)}\n{used[seq]}\n{item.label}")
        used[seq] = item.label


def read(path, items):
    defaults = {item.command: item.default for item in items}
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            values = {key: stored.get(key, fallback) for key, fallback in defaults.items()}
            validate(items, values)
            return values
    except (OSError, ValueError, RecursionError):
        pass
    return defaults


def save(path, items, values):
    validate(items, values)
    atomic(path, json.dumps({item.command: values[item.command] for item in items}).encode())


def platform_stroke(command, sequence, platform=None):
    """Portable Ctrl means the platform's primary modifier, as in QKeySequence."""
    platform = platform or sys.platform
    if command == "redo" and platform == "win32" and sequence == "Ctrl+Shift+Z":
        return "Ctrl+Y"
    if command == "delete" and platform == "darwin" and sequence == "Delete":
        return "Ctrl+Backspace"
    return sequence


def tk_stroke(sequence, platform=None):
    modifiers = {"Ctrl": "Command" if (platform or sys.platform) == "darwin" else "Control"}
    *mods, key = sequence.split("+")
    if len(key) == 1 and "Shift" not in mods:
        key = key.lower()
    key = {"Space": "space", ",": "comma", "PageUp": "Prior", "PageDown": "Next",
           "Backspace": "BackSpace"}.get(key, key)
    return "<" + "-".join([*(modifiers.get(m, m) for m in mods), key]) + ">"
