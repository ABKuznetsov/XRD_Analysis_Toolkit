"""Shared card fields, independent of the catalog source and storage."""
import re


DERIVED_CACHE_VERSION = 12


def formula_elements(formula: str) -> set[str]:
    return set(re.findall(r"[A-Z][a-z]?", formula))
