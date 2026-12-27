"""Filter the live interface by stable ID, translated title, help and parameter names."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Match:
    id: str
    label: str
    pinned: bool
    shortcut: str = ""


def _normal(text):
    return text.casefold().replace("ё", "е").replace(".", " ").replace(":", " ")


def find_commands(spec, view, query="", *, pins=()):
    if view.job or view.preview:
        return ()
    terms = _normal(query).split()
    disabled = dict(view.unavailable)
    ranked = []
    order = {key: i for i, key in enumerate(pins)}
    for index, item in enumerate((*spec.commands, *spec.actions)):
        key = ("action:" if hasattr(item, "parameters") else "") + item.id
        if key in disabled:
            continue
        label = _normal(item.label)
        haystack = " ".join((key.casefold(), _normal(key), label, _normal(getattr(item, "description", "")),
                             *(_normal(p.label) for p in getattr(item, "parameters", ()))))
        if all(term in haystack for term in terms):
            rank = (order.get(key, len(pins)), not label.startswith(_normal(query)), index)
            ranked.append((rank, Match(key, item.label, key in order, getattr(item, "shortcut", ""))))
    return tuple(m for _, m in sorted(ranked))
