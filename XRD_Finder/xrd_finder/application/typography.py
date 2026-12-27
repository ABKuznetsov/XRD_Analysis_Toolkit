"""Chemical typography for the UI; never used as stored or calculation data."""
from __future__ import annotations

from functools import lru_cache
import re
import json
from importlib.resources import files

from xrd_finder.finder.composition_validation import CifCompositionError, formula_amounts


# IUPAC Red Book (2005), Table VI, electropositive constituents first.
# https://publications.iupac.org/books/rbook/Red_Book_2005.pdf
# No chemistry engine or optional pymatgen import is needed while painting.
_SEQUENCE = (
    'Rn Xe Kr Ar Ne He Fr Cs Rb K Na Li Ra Ba Sr Ca Mg Be '
    'Lr No Md Fm Es Cf Bk Cm Am Pu Np U Pa Th Ac Lu Yb Tm Er Ho Dy Tb Gd Eu Sm Pm Nd Pr Ce La Y Sc '
    'Hf Zr Ti Ta Nb V W Mo Cr Re Tc Mn Os Ru Fe Ir Rh Co Pt Pd Ni Au Ag Cu Hg Cd Zn '
    'Tl In Ga Al B Pb Sn Ge Si C Bi Sb As P N H Po Te Se S O At I Br Cl F'
).split()
_ORDER = {symbol: index for index, symbol in enumerate(_SEQUENCE)}
_TOKEN = re.compile(r'([A-Z][a-z]?)(\d+(?:\.\d+)?|\.\d+)?')
_SUBSCRIPT = re.compile(r'([A-Z][a-z]?|\)|\])(\d+(?:\.\d+)?|\.\d+)')
_SUBSCRIPT_TO_ASCII = str.maketrans('₀₁₂₃₄₅₆₇₈₉', '0123456789')


@lru_cache(maxsize=4096)
def _formula_parts(text: str):
    compact = re.sub(r'\s+', '', text.translate(_SUBSCRIPT_TO_ASCII))
    if not compact or len(compact) > 1024 or re.search(r"\d\s+\d", text):
        return None
    # Explicit substitution groups are display notation, not an occupancy model.
    validation = re.sub(r'\(([A-Z][a-z]?)(?:[,/][A-Z][a-z]?)+\)', r'\1', compact)
    try:
        amounts = formula_amounts(validation)
    except (CifCompositionError, ValueError, OverflowError):
        return None
    symbols = re.findall(r'[A-Z][a-z]?', compact)
    from cristma.chemistry.elements import ELEMENT_SYMBOLS

    if not symbols or not set(symbols) <= ELEMENT_SYMBOLS:
        return None
    tokens = list(_TOKEN.finditer(compact))
    flat = ''.join(match.group() for match in tokens) == compact
    return compact, amounts, tokens if flat else None


@lru_cache(maxsize=4096)
def canonical_display_formula(text: str) -> str:
    """Order flat sum formulae; retain explicit groups and molecular sequences.

    Counts and formula-unit multiplicity are retained. Repeated atom symbols
    (CH3COOH), parentheses, hydration and an explicit leading acid H are not
    flattened or inferred from an empirical composition.
    """
    parts = _formula_parts(text)
    if parts is None:
        return text
    compact, amounts, tokens = parts
    if (tokens is None or len(tokens) != len(amounts) or tokens[0][1] == 'H'
            or ('H' in amounts and not re.search(r'\s', text))):
        return compact
    if 'C' in amounts and 'H' in amounts and set(amounts) <= {'C', 'H', 'O', 'N', 'P', 'S', 'F', 'Cl', 'Br', 'I'}:
        order = lambda m: (0 if m[1] == 'C' else 1 if m[1] == 'H' else 2, m[1])
    elif all(symbol in _ORDER for symbol in amounts):
        order = lambda m: (_ORDER[m[1]],)
    else:
        return compact
    return ''.join(m[1] + (m[2] or '') for m in sorted(tokens, key=order))


_SUBSCRIPTS = str.maketrans('0123456789', '₀₁₂₃₄₅₆₇₈₉')


def _key(text):
    text = re.sub(r'([₀₁₂₃₄₅₆₇₈₉]+)', lambda m: '_' + m[0].translate(_SUBSCRIPT_TO_ASCII), text)
    text = re.sub(r'(\d)\u0305', r'-\1', text)
    return re.sub(r'\s+', '', text.replace('−', '-')).casefold()


@lru_cache(maxsize=1)
def _symbols():
    # Read only the packaged symbol strings. Building the full catalog would
    # instantiate every symmetry operation and Wyckoff map on the GUI thread.
    exact, loose = {}, {}
    try:
        path = files('cristma.reference_data').joinpath('resources/crystallography/space_groups.json')
        for record in json.loads(path.read_text(encoding='utf-8'))['records']:
            short = record['hm_short']
            for alias in (short, record['hm_full']):
                key = _key(alias)
                exact.setdefault(key, set()).add(short)
                loose.setdefault(key.replace('_', ''), set()).add(short)
    except (ImportError, OSError, ValueError, KeyError):
        return {}, {}
    # Ambiguous symbols are preserved rather than assigned a different group.
    return ({key: next(iter(values)) for key, values in exact.items() if len(values) == 1},
            {key: next(iter(values)) for key, values in loose.items() if len(values) == 1})


@lru_cache(maxsize=4096)
def space_group_display(text: str) -> str:
    raw = str(text or '')
    symbol, sep, setting = raw.strip().partition(':')
    if not symbol:
        return ''
    exact, loose = _symbols()
    key = _key(symbol)
    canonical = exact.get(key) or loose.get(key.replace('_', ''))
    if canonical is None:
        return raw
    formatted = re.sub(r'_(\d)', lambda m: m[1].translate(_SUBSCRIPTS), canonical)
    formatted = re.sub(r'\s+', '', formatted)
    formatted = re.sub(r'-(\d)', lambda m: m[1] + '\u0305', formatted)
    return formatted + sep + setting


@lru_cache(maxsize=4096)
def display_formula(text: str) -> str:
    """Portable subscripts. Preserve hydrate multipliers, ordinary names and unsupported formulae."""
    if not text:
        return ""
    if text.startswith("- ") and text.endswith(" -") and _formula_parts(text[2:-2]):
        text = text[2:-2]
    if _formula_parts(text) is None:
        return text
    canonical = canonical_display_formula(text)
    return _SUBSCRIPT.sub(lambda m: m[1] + m[2].translate(_SUBSCRIPTS), canonical)


# Unicode mathematical italics work in plain-text clients, including ttk.Treeview.
# The lowercase h is encoded in Letterlike Symbols instead of the math block.
_ITALIC = {ord(base) + i: start + i for base, start in (("A", 0x1D434), ("a", 0x1D44E))
           for i in range(26)}
_ITALIC[ord("h")] = ord("ℎ")


@lru_cache(maxsize=4096)
def typeset_space_group(text: str) -> str:
    symbol = space_group_display(text)
    if not symbol:
        return ""
    exact, loose = _symbols()
    key = _key(symbol.partition(":")[0])
    if key not in exact and key.replace("_", "") not in loose:
        return symbol
    return symbol.translate(_ITALIC)


@lru_cache(maxsize=4096)
def phase_name(text: str) -> str:
    """Suppress CIF null tokens and generated sum-formula placeholders in the name column."""
    name = (text or "").strip().strip(";'\"").strip()
    if not name.strip(" ?.;–—-\t\r\n") or name.casefold() in {"unknown", "n/a", "none"}:
        return ""
    if name.startswith("- ") and name.endswith(" -") and _formula_parts(name[2:-2]):
        return ""
    return name
