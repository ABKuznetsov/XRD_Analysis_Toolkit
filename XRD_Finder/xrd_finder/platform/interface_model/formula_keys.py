"""Text shortcuts for scientific labels. Store portable Unicode in the project."""
import sys

_SUB = dict(zip("0123456789+-aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ", strict=True))
_SUP = dict(zip("0123456789+-abcdefghijklmnopqrstuvwxyz", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖ𐞥ʳˢᵗᵘᵛʷˣʸᶻ", strict=True))
_SHIFTED = dict(zip(")!@#$%^&*(", "0123456789"))
_MAC = dict(zip((29,18,19,20,21,23,22,26,28,25,24,27), "0123456789+-"))
_NAMES = dict(zip("parenright exclam at numbersign dollar percent asciicircum ampersand asterisk parenleft".split(),
                  "0123456789"))
_NAMES.update(plus="+", equal="+", minus="-", underscore="-", KP_Add="+", KP_Subtract="-",
              **{"=":"+", "_":"-", "−":"-"})


def index_character(key, *, shift=False, command=False, mac_code=None, prefs=None):
    key = _MAC.get(mac_code, key)
    key = _NAMES.get(key, _SHIFTED.get(key, key)).removeprefix("KP_").lower()
    # Leave Cmd+A/C/V/X/Z and other application shortcuts to the text editor.
    if command and key.isalpha():
        return None
    modifier = "Alt+Shift" if shift else "Alt"
    if modifier == getattr(prefs, "subscript", "Alt"):
        return _SUB.get(key)
    if modifier == getattr(prefs, "superscript", "Alt+Shift"):
        return _SUP.get(key)
    return None


def modifier_name(key):
    return key.replace("Alt", "⌘ / ⌥") if sys.platform == "darwin" else key


def index_hint(prefs=None):
    lower = getattr(prefs, "subscript", "Alt")
    upper = getattr(prefs, "superscript", "Alt+Shift")
    hints = [f"{modifier_name(k)}+2 → {v}" for k,v in ((lower, "₂"), (upper, "²")) if k]
    return "      ".join([*hints, "Fe³⁺   SO₄²⁻"]) if hints else ""
